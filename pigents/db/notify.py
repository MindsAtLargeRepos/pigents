from __future__ import annotations

import asyncio
import logging
import uuid

import asyncpg_listen
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

logger = logging.getLogger(__name__)

_KEEPALIVE_TIMEOUT = 5.0  # seconds; asyncpg-listen polls at this interval when idle


async def emit_notify(
    agent_id: uuid.UUID,
    session: AsyncSession,
    payload: str = "",
) -> None:
    """Issue NOTIFY on pigents_agent_{agent_id} within the current session.

    Uses pg_notify() so the UUID's hyphens in the channel name never need quoting.
    The caller is responsible for committing (or the notification fires on commit).
    """
    channel = f"pigents_agent_{agent_id}"
    await session.execute(
        text("SELECT pg_notify(:channel, :payload)"),
        {"channel": channel, "payload": payload},
    )


def _to_raw_dsn(sqlalchemy_dsn: str) -> str:
    """Strip the SQLAlchemy driver prefix so asyncpg-listen can connect."""
    return sqlalchemy_dsn.replace("postgresql+asyncpg://", "postgresql://", 1)


class NotifyListener:
    """
    Dedicated LISTEN connection for one agent's notification channel.

    Uses a single long-lived raw asyncpg connection managed by asyncpg-listen,
    kept entirely separate from the SQLAlchemy pool so the two never contend.

    On each NOTIFY, sets wake_event so the heartbeat loop wakes immediately
    instead of waiting for its full timer interval.
    """

    def __init__(self, dsn: str, agent_id: uuid.UUID) -> None:
        self._raw_dsn = _to_raw_dsn(dsn)
        self._channel = f"pigents_agent_{agent_id}"
        self.wake_event: asyncio.Event = asyncio.Event()

    async def listen(self, shutdown: asyncio.Event) -> None:
        """Run the LISTEN loop; returns when shutdown is set."""
        listener = asyncpg_listen.NotificationListener(
            asyncpg_listen.connect_func(dsn=self._raw_dsn)
        )

        async def _on_notify(notification: asyncpg_listen.NotificationOrTimeout) -> None:
            if isinstance(notification, asyncpg_listen.Notification):
                logger.debug(
                    "NOTIFY on %s payload=%r", self._channel, notification.payload
                )
                self.wake_event.set()

        listener_task = asyncio.create_task(
            listener.run(
                {self._channel: _on_notify},
                notification_timeout=_KEEPALIVE_TIMEOUT,
            )
        )

        await shutdown.wait()
        listener_task.cancel()
        try:
            await listener_task
        except (asyncio.CancelledError, Exception):
            pass
        logger.debug("NotifyListener stopped for channel %s", self._channel)
