"""Shared LISTEN broadcaster for dashboard chat streams (R4).

One Postgres LISTEN connection on ``pigents_outbound_dashboard`` (the channel
``create_outbound_message`` NOTIFYs on) is shared by every open SSE chat
stream, instead of each stream holding its own dedicated connection. Each
subscriber gets an asyncio.Queue; every NOTIFY payload is fanned out to all
of them, and the subscriber re-queries the database itself (payload content
is irrelevant — it is only a wake-up).

Reconnects are handled by asyncpg-listen. A NOTIFY fired while the LISTEN
connection is briefly down is lost, which is why stream generators must also
re-check the database on their periodic keepalive tick.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from collections.abc import Iterator
from typing import Any

import asyncpg_listen

logger = logging.getLogger(__name__)

STREAM_CHANNEL = "pigents_outbound_dashboard"
_LISTEN_TIMEOUT_S = 30.0  # asyncpg-listen idle poll; also its liveness check


def sse_frame(event: str, data: dict[str, Any]) -> str:
    """Format one Server-Sent Event frame."""
    return f"event: {event}\ndata: {json.dumps(data)}\n\n"


class ReplyBroadcaster:
    """Fan one LISTEN connection out to every subscribed chat stream."""

    def __init__(self) -> None:
        self._subscribers: set[asyncio.Queue[str]] = set()
        self._task: asyncio.Task[None] | None = None

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    async def start(self, raw_dsn: str) -> None:
        """Open the shared LISTEN connection (idempotent)."""
        if self.running:
            return
        listener = asyncpg_listen.NotificationListener(
            asyncpg_listen.connect_func(dsn=raw_dsn)
        )

        async def _on_notify(
            notification: asyncpg_listen.NotificationOrTimeout,
        ) -> None:
            if isinstance(notification, asyncpg_listen.Notification):
                self._broadcast(notification.payload or "")

        self._task = asyncio.create_task(
            listener.run(
                {STREAM_CHANNEL: _on_notify},
                notification_timeout=_LISTEN_TIMEOUT_S,
            ),
            name="dashboard-reply-broadcaster",
        )
        logger.info("SSE reply broadcaster listening on %s", STREAM_CHANNEL)

    async def stop(self) -> None:
        if self._task is None:
            return
        self._task.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await self._task
        self._task = None

    @contextlib.contextmanager
    def subscribe(self) -> Iterator[asyncio.Queue[str]]:
        """Register a wake-up queue for the duration of one SSE stream."""
        queue: asyncio.Queue[str] = asyncio.Queue()
        self._subscribers.add(queue)
        try:
            yield queue
        finally:
            self._subscribers.discard(queue)

    def _broadcast(self, payload: str) -> None:
        for queue in self._subscribers:
            queue.put_nowait(payload)


broadcaster = ReplyBroadcaster()
