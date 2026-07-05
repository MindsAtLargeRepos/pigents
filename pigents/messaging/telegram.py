"""Telegram gateway process for Pigents (P9-07).

Multi-bot gateway: one Application per agent in the collective.
Credentials are loaded from the ``agent_bot_identities`` table (P9-01/P9-02);
the K8s secret only carries ``PIGENTS_MASTER_KEY``.

Inbound: each agent's Application handles its own DMs. The receiving bot already
identifies the target agent, so ``route_human_message`` is called with
``target_agent_id`` directly — no @Name / "Name:" prefix parsing.

Outbound: a single ``pigents_outbound_telegram`` NOTIFY listener delivers queued
agent responses through the Application.bot matching ``Message.from_agent_id``,
falling back to any available bot if the sender has no identity.

Run via the unified gateway entrypoint (R8):
    pigents gateway --platform telegram

Telegram bot requirements (per agent, via BotFather):
  - One bot token per agent
  - No special scopes beyond default bot capabilities
"""
from __future__ import annotations

import asyncio
import logging
import uuid
from typing import Any

import asyncpg_listen
from sqlalchemy import text
from telegram import Update
from telegram.ext import Application, ContextTypes, MessageHandler, filters

from pigents.db.session import build_engine, build_session_factory
from pigents.messaging.identities import wait_for_identities
from pigents.messaging.router import fetch_pending_outbound, mark_delivered, route_human_message
from pigents.signals import install_signal_handlers

logger = logging.getLogger(__name__)

_NOTIFY_KEEPALIVE = 5.0        # asyncpg-listen poll interval when idle (seconds)
_DELIVERY_POLL_TIMEOUT = 30.0  # fallback wake interval for outbound listener


class TelegramGateway:
    """Multi-bot Telegram gateway.

    Holds one Application per agent in the collective.
    Inbound DMs are routed to the bound agent_id without prefix parsing (P9-07).
    Outbound messages are delivered through the matching agent's bot (P9-07).
    """

    PLATFORM = "telegram"

    def __init__(
        self,
        db_dsn: str,
        collective_id: uuid.UUID,
    ) -> None:
        self._db_dsn = db_dsn
        self._collective_id = collective_id
        self._engine = build_engine(db_dsn)
        self._session_factory = build_session_factory(self._engine)
        # Populated in run() after loading identities from DB.
        self._apps: dict[uuid.UUID, Application[Any, Any, Any, Any, Any, Any]] = {}
        self._shutdown = asyncio.Event()

    # ------------------------------------------------------------------
    # Startup / shutdown
    # ------------------------------------------------------------------

    async def run(self) -> None:
        """Load identities, connect all bots, and block until SIGINT/SIGTERM.

        With no enabled identities the gateway warns and re-polls the DB every
        60 s (R8) — tokens added via `pigents identity set` or the dashboard
        are picked up without a restart.
        """
        install_signal_handlers(self._shutdown)

        identities = await wait_for_identities(
            self._session_factory, self._collective_id, self.PLATFORM, self._shutdown
        )
        if not identities:  # shutdown fired while polling
            await self._engine.dispose()
            return

        for agent_id, (bot_token, _app_token, display_name) in identities.items():
            app = Application.builder().token(bot_token).build()
            app.add_handler(
                MessageHandler(
                    filters.TEXT & ~filters.COMMAND & filters.ChatType.PRIVATE,
                    self._make_inbound_handler(agent_id),
                )
            )
            self._apps[agent_id] = app
            logger.info(
                "Built Telegram bot for agent %s (%s)",
                agent_id,
                display_name or "unnamed",
            )

        if not self._apps:
            logger.warning("No Telegram bots built — waiting for shutdown signal")
            await self._shutdown.wait()
            await self._engine.dispose()
            return

        await asyncio.gather(*(app.initialize() for app in self._apps.values()))
        await asyncio.gather(*(app.start() for app in self._apps.values()))
        await asyncio.gather(
            *(
                app.updater.start_polling(allowed_updates=Update.ALL_TYPES)
                for app in self._apps.values()
                if app.updater is not None
            )
        )

        logger.info(
            "Telegram gateway started: %d bot(s) for collective %s",
            len(self._apps),
            self._collective_id,
        )

        # Deliver any messages that arrived while the gateway was offline.
        await self._deliver_pending()

        outbound_task = asyncio.create_task(
            self._outbound_listener(), name="telegram-outbound-listener"
        )

        await self._shutdown.wait()

        outbound_task.cancel()
        try:
            await outbound_task
        except asyncio.CancelledError:
            pass

        await asyncio.gather(
            *(app.updater.stop() for app in self._apps.values() if app.updater is not None)
        )
        await asyncio.gather(*(app.stop() for app in self._apps.values()))
        await asyncio.gather(*(app.shutdown() for app in self._apps.values()))
        await self._engine.dispose()
        logger.info("Telegram gateway stopped")

    # ------------------------------------------------------------------
    # Inbound handling
    # ------------------------------------------------------------------

    def _make_inbound_handler(self, agent_id: uuid.UUID) -> Any:
        """Return a message handler closure bound to *agent_id*."""

        async def _handle(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
            if not update.message or not update.message.text:
                return

            chat_id = str(update.message.chat_id)
            thread_id = (
                str(update.message.message_thread_id)
                if update.message.message_thread_id
                else None
            )

            try:
                async with self._session_factory() as session:
                    await route_human_message(
                        message_text=update.message.text,
                        platform=self.PLATFORM,
                        platform_chat_id=chat_id,
                        collective_id=self._collective_id,
                        session=session,
                        platform_thread_id=thread_id,
                        target_agent_id=agent_id,
                    )
                    await session.commit()
                logger.info("Routed inbound DM from chat %s to agent %s", chat_id, agent_id)
            except Exception:
                logger.exception(
                    "Failed to route inbound DM from chat %s to agent %s", chat_id, agent_id
                )

        return _handle

    # ------------------------------------------------------------------
    # Bot helpers
    # ------------------------------------------------------------------

    def _bot_for(self, agent_id: uuid.UUID | None) -> Any:
        """Return the Application.bot for *agent_id*, or any available bot."""
        if agent_id is not None:
            app = self._apps.get(agent_id)
            if app:
                return app.bot
        return self._any_bot()

    def _any_bot(self) -> Any:
        """Return any available bot, or None if no apps are loaded."""
        if not self._apps:
            return None
        return next(iter(self._apps.values())).bot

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
        """Send one outbound message to Telegram through the from-agent's bot."""
        chat_id = msg.platform_chat_id
        if not chat_id:
            logger.warning("Outbound message %s has no platform_chat_id — skipping", msg.id)
            return

        content = msg.content
        text = (
            content.get("text") or str(content)
            if isinstance(content, dict)
            else str(content)
        )

        bot = self._bot_for(msg.from_agent_id)
        if not bot:
            logger.warning("No Telegram bot available to deliver msg %s — skipping", msg.id)
            return

        try:
            await bot.send_message(
                chat_id=int(chat_id),
                text=text,
                message_thread_id=(
                    int(msg.platform_thread_id) if msg.platform_thread_id else None
                ),
            )
            await mark_delivered(msg.id, session)
            logger.debug("Delivered outbound msg %s to Telegram chat %s", msg.id, chat_id)
        except Exception:
            logger.exception("Failed to deliver msg %s to Telegram chat %s", msg.id, chat_id)

    async def _outbound_listener(self) -> None:
        """Listen on pigents_outbound_telegram; deliver on each NOTIFY wake."""
        raw_dsn = self._db_dsn.replace("postgresql+asyncpg://", "postgresql://", 1)
        channel = f"pigents_outbound_{self.PLATFORM}"
        wake = asyncio.Event()

        async def _on_notify(notification: asyncpg_listen.NotificationOrTimeout) -> None:
            if isinstance(notification, asyncpg_listen.Notification):
                logger.debug("NOTIFY on %s", channel)
                wake.set()

        listener = asyncpg_listen.NotificationListener(
            asyncpg_listen.connect_func(dsn=raw_dsn)
        )
        listener_task = asyncio.create_task(
            listener.run({channel: _on_notify}, notification_timeout=_NOTIFY_KEEPALIVE)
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
    """Run the Telegram gateway until shutdown (settings: BaseAppSettings)."""
    collective_id = await _resolve_collective_id(settings.database_url)

    gateway = TelegramGateway(
        db_dsn=settings.database_url,
        collective_id=collective_id,
    )
    await gateway.run()
