"""Phase 4 / R4 — shared LISTEN broadcaster for dashboard chat streams."""
from __future__ import annotations

import asyncio

import asyncpg

from pigents.dashboard import sse
from pigents.db.notify import _to_raw_dsn


def test_broadcast_fans_out_to_all_subscribers() -> None:
    """_broadcast delivers one payload to every subscribed queue (no DB needed)."""
    b = sse.ReplyBroadcaster()
    with b.subscribe() as q1, b.subscribe() as q2:
        b._broadcast("wake")
        assert q1.get_nowait() == "wake"
        assert q2.get_nowait() == "wake"
    # Context exit unsubscribes; later broadcasts go nowhere and don't raise.
    b._broadcast("late")
    assert q1.empty() and q2.empty()


def test_notify_reaches_every_subscriber(db_url: str) -> None:
    """One Postgres NOTIFY on the shared channel wakes all subscribed streams."""

    async def _exercise() -> None:
        raw_dsn = _to_raw_dsn(db_url)
        b = sse.ReplyBroadcaster()
        assert b.running is False
        await b.start(raw_dsn)
        assert b.running is True
        conn = await asyncpg.connect(raw_dsn)
        try:
            with b.subscribe() as q1, b.subscribe() as q2:
                # The LISTEN connection comes up asynchronously — re-NOTIFY
                # until the first queue sees a payload.
                payload: str | None = None
                for _ in range(100):
                    await conn.execute(
                        "SELECT pg_notify($1, $2)", sse.STREAM_CHANNEL, "ping"
                    )
                    try:
                        payload = await asyncio.wait_for(q1.get(), timeout=0.2)
                        break
                    except TimeoutError:
                        continue
                assert payload == "ping"
                assert await asyncio.wait_for(q2.get(), timeout=2.0) == "ping"
        finally:
            await conn.close()
            await b.stop()
        assert b.running is False

    asyncio.run(_exercise())


def test_stop_is_idempotent() -> None:
    async def _exercise() -> None:
        b = sse.ReplyBroadcaster()
        await b.stop()  # never started
        assert b.running is False

    asyncio.run(_exercise())
