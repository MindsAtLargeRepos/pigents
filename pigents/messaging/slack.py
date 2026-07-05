"""Slack gateway process for Pigents (P9-04).

Multi-bot gateway: one AsyncApp + AsyncSocketModeHandler per agent in the collective.
Credentials are loaded from the ``agent_bot_identities`` table (P9-01/P9-02); the
K8s secret only carries ``PIGENTS_MASTER_KEY``.

Inbound: each agent's Socket Mode connection handles its own DMs. The receiving bot
already identifies the target agent, so ``route_human_message`` is called with
``target_agent_id`` directly — no @Name / "Name:" prefix parsing.

Outbound: a single ``pigents_outbound_slack`` NOTIFY listener delivers queued agent
responses through the client that matches ``Message.from_agent_id`` (P9-05 refines this).

Mirror: ``pigents_mirror`` NOTIFY posts agent-to-agent messages to ``#pigents-internal``
using the from-agent's client, falling back to any available client (P9-06 refines this).

Run via the unified gateway entrypoint (R8):
    pigents gateway --platform slack

Optional env vars:
  SLACK_MIRROR_CHANNEL — channel ID for agent-to-agent message mirror.
                         If unset, mirroring is disabled.

Slack app requirements (per bot):
  - Socket Mode enabled (Settings → Socket Mode)
  - App-Level Token with connections:write scope (xapp-... token)
  - Bot Token Scopes: chat:write, im:history, im:read
  - Subscribe to bot events: message.im
"""
from __future__ import annotations

import asyncio
import logging
import os
import uuid
from typing import Any

import asyncpg_listen
from slack_bolt.adapter.socket_mode.aiohttp import AsyncSocketModeHandler
from slack_bolt.async_app import AsyncApp
from sqlalchemy import select, text

from pigents.db.models import Agent, Message
from pigents.db.session import build_engine, build_session_factory
from pigents.messaging.identities import IDENTITY_POLL_SECONDS, wait_for_identities
from pigents.messaging.router import fetch_pending_outbound, mark_delivered, route_human_message
from pigents.signals import install_signal_handlers

logger = logging.getLogger(__name__)

_NOTIFY_KEEPALIVE = 5.0        # asyncpg-listen poll interval when idle (seconds)
_DELIVERY_POLL_TIMEOUT = 30.0  # fallback wake interval for outbound listener


class SlackGateway:
    """Multi-bot Slack gateway.

    Holds one AsyncApp + AsyncSocketModeHandler per agent in the collective.
    Inbound DMs are routed to the bound agent_id without prefix parsing (P9-04).
    Outbound messages are delivered through the matching agent's client (P9-05).
    Mirror posts use the from-agent's client (P9-06).
    """

    PLATFORM = "slack"

    def __init__(
        self,
        db_dsn: str,
        collective_id: uuid.UUID,
        mirror_channel: str | None = None,
    ) -> None:
        self._db_dsn = db_dsn
        self._collective_id = collective_id
        self._mirror_channel = mirror_channel
        self._engine = build_engine(db_dsn)
        self._session_factory = build_session_factory(self._engine)
        # Populated in run() after loading identities from DB.
        self._apps: dict[uuid.UUID, AsyncApp] = {}
        self._handlers: list[AsyncSocketModeHandler] = []
        self._shutdown = asyncio.Event()

    # ------------------------------------------------------------------
    # Startup / shutdown
    # ------------------------------------------------------------------

    async def run(self) -> None:
        """Load identities, connect all bots, and block until SIGINT/SIGTERM.

        With no usable identities (none enabled, or all missing app_token) the
        gateway warns and re-polls the DB every 60 s (R8) — tokens added via
        `pigents identity set` or the dashboard are picked up without a restart.
        """
        install_signal_handlers(self._shutdown)

        while not self._shutdown.is_set():
            identities = await wait_for_identities(
                self._session_factory, self._collective_id, self.PLATFORM, self._shutdown
            )
            if not identities:  # shutdown fired while polling
                break

            for agent_id, (bot_token, app_token, display_name) in identities.items():
                if not app_token:
                    logger.warning("Agent %s has no Slack app_token — skipping", agent_id)
                    continue
                app = AsyncApp(token=bot_token)
                app.event("message")(self._make_inbound_handler(agent_id))
                self._apps[agent_id] = app

                handler = AsyncSocketModeHandler(app, app_token)
                await handler.connect_async()  # type: ignore[no-untyped-call]
                self._handlers.append(handler)
                logger.info(
                    "Connected Slack bot for agent %s (%s)",
                    agent_id,
                    display_name or "unnamed",
                )

            if self._apps:
                break
            logger.warning(
                "No Slack bots connected (all identities missing app_token) — "
                "re-polling in %.0fs",
                IDENTITY_POLL_SECONDS,
            )
            try:
                await asyncio.wait_for(self._shutdown.wait(), timeout=IDENTITY_POLL_SECONDS)
            except TimeoutError:
                continue

        if not self._apps:  # shutdown fired before any bot connected
            await self._engine.dispose()
            return

        logger.info(
            "Slack gateway started: %d bot(s) for collective %s (mirror=%s)",
            len(self._apps),
            self._collective_id,
            self._mirror_channel or "disabled",
        )

        # Deliver any messages that arrived while the gateway was offline.
        await self._deliver_pending()

        tasks = [
            asyncio.create_task(self._outbound_listener(), name="slack-outbound-listener"),
        ]
        if self._mirror_channel:
            tasks.append(
                asyncio.create_task(self._mirror_listener(), name="slack-mirror-listener")
            )

        await self._shutdown.wait()

        for t in tasks:
            t.cancel()
        for t in tasks:
            try:
                await t
            except asyncio.CancelledError:
                pass

        for handler in self._handlers:
            await handler.close_async()  # type: ignore[no-untyped-call]
        await self._engine.dispose()
        logger.info("Slack gateway stopped")

    # ------------------------------------------------------------------
    # Inbound handling (P9-04)
    # ------------------------------------------------------------------

    def _make_inbound_handler(self, agent_id: uuid.UUID) -> Any:
        """Return a message handler closure bound to *agent_id*."""

        async def _handle(body: dict[str, Any]) -> None:
            event = body.get("event", {})
            channel = event.get("channel", "")
            subtype = event.get("subtype")
            bot_id = event.get("bot_id")
            logger.info(
                "Received message event: agent=%s channel=%s subtype=%s bot_id=%s",
                agent_id, channel, subtype, bot_id,
            )

            # Ignore bot messages and system subtypes (edits, deletes, joins, etc.)
            if bot_id or subtype:
                return

            message_text = event.get("text", "")
            # Only preserve thread_ts if the message is already inside a thread.
            # For top-level messages, thread_ts is None so replies go to the main
            # conversation rather than creating an invisible thread on the original msg.
            thread_ts = event.get("thread_ts")

            if not message_text or not channel:
                return

            try:
                async with self._session_factory() as session:
                    await route_human_message(
                        message_text=message_text,
                        platform=self.PLATFORM,
                        platform_chat_id=channel,
                        collective_id=self._collective_id,
                        session=session,
                        platform_thread_id=thread_ts,
                        target_agent_id=agent_id,
                    )
                    await session.commit()
                logger.info("Routed inbound DM from channel %s to agent %s", channel, agent_id)
            except Exception:
                logger.exception(
                    "Failed to route inbound DM from channel %s to agent %s", channel, agent_id
                )

        return _handle

    # ------------------------------------------------------------------
    # Client helpers
    # ------------------------------------------------------------------

    def _client_for(self, agent_id: uuid.UUID | None) -> Any:
        """Return the AsyncApp.client for *agent_id*, or any available client."""
        if agent_id is not None:
            app = self._apps.get(agent_id)
            if app:
                return app.client
        return self._any_client()

    def _any_client(self) -> Any:
        """Return any available client, or None if no bots are connected."""
        if not self._apps:
            return None
        return next(iter(self._apps.values())).client

    # ------------------------------------------------------------------
    # Outbound delivery
    # ------------------------------------------------------------------

    async def _deliver_pending(self) -> None:
        """Fetch and deliver all undelivered outbound messages for this platform."""
        async with self._session_factory() as session:
            messages = await fetch_pending_outbound(
                platform=self.PLATFORM,
                collective_id=self._collective_id,
                session=session,
            )
            for msg in messages:
                await self._send_and_mark(msg, session)
            if messages:
                await session.commit()

    async def _send_and_mark(self, msg: Any, session: Any) -> None:
        """Send one outbound message to Slack through the from-agent's client."""
        channel = msg.platform_chat_id
        if not channel:
            logger.warning("Outbound message %s has no platform_chat_id — skipping", msg.id)
            return

        content = msg.content
        msg_text = (
            content.get("text") or str(content)
            if isinstance(content, dict)
            else str(content)
        )

        client = self._client_for(msg.from_agent_id)
        if not client:
            logger.warning("No Slack client available to deliver msg %s — skipping", msg.id)
            return

        try:
            kwargs: dict[str, Any] = {"channel": channel, "text": msg_text}
            if msg.platform_thread_id:
                kwargs["thread_ts"] = msg.platform_thread_id
            await client.chat_postMessage(**kwargs)
            await mark_delivered(msg.id, session)
            logger.debug("Delivered outbound msg %s to Slack channel %s", msg.id, channel)
        except Exception:
            logger.exception("Failed to deliver msg %s to Slack channel %s", msg.id, channel)

    async def _outbound_listener(self) -> None:
        """Listen on pigents_outbound_slack; deliver on each NOTIFY wake."""
        raw_dsn = self._db_dsn.replace("postgresql+asyncpg://", "postgresql://", 1)
        notify_channel = f"pigents_outbound_{self.PLATFORM}"
        wake = asyncio.Event()

        async def _on_notify(notification: asyncpg_listen.NotificationOrTimeout) -> None:
            if isinstance(notification, asyncpg_listen.Notification):
                logger.debug("NOTIFY on %s", notify_channel)
                wake.set()

        listener = asyncpg_listen.NotificationListener(
            asyncpg_listen.connect_func(dsn=raw_dsn)
        )
        listener_task = asyncio.create_task(
            listener.run({notify_channel: _on_notify}, notification_timeout=_NOTIFY_KEEPALIVE)
        )

        try:
            while not self._shutdown.is_set():
                try:
                    await asyncio.wait_for(wake.wait(), timeout=_DELIVERY_POLL_TIMEOUT)
                except TimeoutError:
                    pass
                wake.clear()
                if not self._shutdown.is_set():
                    await self._deliver_pending()
        finally:
            listener_task.cancel()
            try:
                await listener_task
            except (asyncio.CancelledError, Exception):
                pass

    # ------------------------------------------------------------------
    # Mirror listener
    # ------------------------------------------------------------------

    async def _mirror_listener(self) -> None:
        """Listen on pigents_mirror; post agent-to-agent messages to the mirror channel."""
        assert self._mirror_channel, "mirror_channel must be set to start mirror listener"
        raw_dsn = self._db_dsn.replace("postgresql+asyncpg://", "postgresql://", 1)
        pending: asyncio.Queue[str] = asyncio.Queue()

        async def _on_notify(notification: asyncpg_listen.NotificationOrTimeout) -> None:
            if isinstance(notification, asyncpg_listen.Notification) and notification.payload:
                pending.put_nowait(notification.payload)

        listener = asyncpg_listen.NotificationListener(
            asyncpg_listen.connect_func(dsn=raw_dsn)
        )
        listener_task = asyncio.create_task(
            listener.run({"pigents_mirror": _on_notify}, notification_timeout=_NOTIFY_KEEPALIVE)
        )
        listener_task.add_done_callback(
            lambda t: logger.error("Mirror NOTIFY listener exited unexpectedly: %s", t.exception())
            if not t.cancelled() and t.exception() else None
        )
        logger.info("Mirror listener started (channel=%s)", self._mirror_channel)

        try:
            while not self._shutdown.is_set():
                try:
                    message_id_str = await asyncio.wait_for(
                        pending.get(), timeout=_NOTIFY_KEEPALIVE
                    )
                except TimeoutError:
                    continue
                await self._post_mirror(message_id_str)
        finally:
            listener_task.cancel()
            try:
                await listener_task
            except (asyncio.CancelledError, Exception):
                pass

    async def _post_mirror(self, message_id_str: str) -> None:
        """Fetch message + agent names; post to the mirror channel via the from-agent's client."""
        try:
            msg_id = uuid.UUID(message_id_str)
        except ValueError:
            logger.warning("pigents_mirror NOTIFY had non-UUID payload: %r", message_id_str)
            return

        from_alias = Agent.__table__.alias("from_agent")
        to_alias = Agent.__table__.alias("to_agent")

        try:
            async with self._session_factory() as session:
                result = await session.execute(
                    select(
                        Message.content,
                        Message.platform,
                        Message.from_agent_id,
                        from_alias.c.name.label("from_name"),
                        to_alias.c.name.label("to_name"),
                    )
                    .join(from_alias, Message.from_agent_id == from_alias.c.id, isouter=True)
                    .join(to_alias, Message.to_agent_id == to_alias.c.id, isouter=True)
                    .where(Message.id == msg_id)
                )
                row = result.mappings().one_or_none()

            if row is None:
                logger.warning("Mirror: message %s not found", msg_id)
                return

            # Dashboard-originated messages are internal operator interactions — never mirror them.
            if row["platform"] == "dashboard":
                logger.debug("Mirror: skipping dashboard message %s", msg_id)
                return

            content = row["content"]
            text_body = (
                content.get("text") or str(content)
                if isinstance(content, dict)
                else str(content)
            )
            from_name = row["from_name"] or "unknown"
            to_name = row["to_name"] or "all"
            from_agent_id = row["from_agent_id"]

            client = self._client_for(from_agent_id)
            if not client:
                logger.warning("Mirror: no Slack client available for msg %s — skipping", msg_id)
                return

            slack_text = f"*{from_name}* → *{to_name}*\n{text_body}"
            await client.chat_postMessage(channel=self._mirror_channel, text=slack_text)
            logger.info("Mirror posted msg %s (%s → %s)", msg_id, from_name, to_name)
        except Exception:
            logger.exception("Mirror: failed to post message %s", message_id_str)


# ------------------------------------------------------------------
# Entrypoint (invoked by pigents.messaging.__main__ — R8)
# ------------------------------------------------------------------

async def _resolve_collective_id(db_dsn: str) -> uuid.UUID:
    """Return the oldest collective's id (the gateway serves one collective)."""
    engine = build_engine(db_dsn)
    factory = build_session_factory(engine)
    async with factory() as session:
        result = await session.execute(
            text("SELECT id FROM collectives ORDER BY created_at LIMIT 1")
        )
        row = result.one_or_none()
    await engine.dispose()
    if row is None:
        raise RuntimeError(
            "No collective exists yet — run `pigents seed` (or start an agent) first."
        )
    return uuid.UUID(str(row[0]))


async def amain(settings: Any) -> None:
    """Run the Slack gateway until shutdown (settings: BaseAppSettings)."""
    mirror_channel = os.environ.get("SLACK_MIRROR_CHANNEL") or None

    collective_id = await _resolve_collective_id(settings.database_url)

    gateway = SlackGateway(
        db_dsn=settings.database_url,
        collective_id=collective_id,
        mirror_channel=mirror_channel,
    )
    await gateway.run()
