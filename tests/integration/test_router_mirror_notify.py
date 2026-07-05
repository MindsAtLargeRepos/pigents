"""P8-05 — verify send_message() and broadcast_message() emit pigents_mirror NOTIFY."""
from __future__ import annotations

import asyncio
import uuid

import asyncpg
import pytest

from pigents.db.session import build_engine, build_session_factory
from pigents.messaging.router import broadcast_message, send_message

COLLECTIVE_ID = uuid.UUID("cccccccc-0000-0000-0000-000000008002")
AGENT_A_ID = uuid.UUID("aaaaaaaa-0000-0000-0000-000000008002")
AGENT_B_ID = uuid.UUID("bbbbbbbb-0000-0000-0000-000000008002")
AGENT_A_NAME = "p8-mirror-agent-a"
AGENT_B_NAME = "p8-mirror-agent-b"

_LISTEN_TIMEOUT = 5.0  # seconds to wait for NOTIFY


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture(scope="module", autouse=True)
def seed(db_url: str, schema: None) -> None:  # noqa: ARG001
    from sqlalchemy import text

    async def _seed() -> None:
        eng = build_engine(db_url)
        try:
            async with eng.begin() as conn:
                await conn.execute(
                    text(
                        "INSERT INTO collectives (id, name, created_at)"
                        " VALUES (:id, 'p8-mirror-collective', NOW())"
                        " ON CONFLICT (id) DO NOTHING"
                    ),
                    {"id": str(COLLECTIVE_ID)},
                )
                for agent_id, name in [(AGENT_A_ID, AGENT_A_NAME), (AGENT_B_ID, AGENT_B_NAME)]:
                    await conn.execute(
                        text(
                            "INSERT INTO agents"
                            " (id, collective_id, name, role, status, heartbeat_interval, created_at)"
                            " VALUES (:id, :cid, :name, 'tester', 'offline', 60, NOW())"
                            " ON CONFLICT (id) DO NOTHING"
                        ),
                        {"id": str(agent_id), "cid": str(COLLECTIVE_ID), "name": name},
                    )
        finally:
            await eng.dispose()

    asyncio.run(_seed())


@pytest.fixture(autouse=True)
def clean(db_url: str) -> None:
    from sqlalchemy import text

    async def _clean() -> None:
        eng = build_engine(db_url)
        try:
            async with eng.begin() as conn:
                await conn.execute(
                    text("DELETE FROM messages WHERE collective_id = :cid"),
                    {"cid": str(COLLECTIVE_ID)},
                )
        finally:
            await eng.dispose()

    asyncio.run(_clean())
    yield
    asyncio.run(_clean())


# ---------------------------------------------------------------------------
# Helper: listen for pigents_mirror NOTIFY
# ---------------------------------------------------------------------------

async def _listen_for_mirror(db_url: str, timeout: float) -> list[str]:
    """Connect directly with asyncpg, LISTEN on pigents_mirror, return payloads received."""
    raw_dsn = db_url.replace("postgresql+asyncpg://", "postgresql://", 1)
    payloads: list[str] = []
    conn = await asyncpg.connect(raw_dsn)
    try:
        await conn.add_listener("pigents_mirror", lambda *args: payloads.append(args[3]))
        await asyncio.sleep(timeout)
    finally:
        await conn.close()
    return payloads


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------

async def test_send_message_emits_mirror_notify(db_url: str) -> None:
    """send_message() must emit a pigents_mirror NOTIFY with the message ID as payload."""
    raw_dsn = db_url.replace("postgresql+asyncpg://", "postgresql://", 1)
    payloads: list[str] = []

    conn = await asyncpg.connect(raw_dsn)
    try:
        await conn.add_listener("pigents_mirror", lambda *args: payloads.append(args[3]))

        sf = build_session_factory(build_engine(db_url))
        async with sf() as session:
            msg = await send_message(
                from_agent_id=AGENT_A_ID,
                to_agent_name=AGENT_B_NAME,
                collective_id=COLLECTIVE_ID,
                content={"text": "mirror test"},
                session=session,
            )
            await session.commit()

        msg_id_str = str(msg.id)
        # Give Postgres a moment to deliver the NOTIFY.
        deadline = asyncio.get_event_loop().time() + _LISTEN_TIMEOUT
        while msg_id_str not in payloads and asyncio.get_event_loop().time() < deadline:
            await asyncio.sleep(0.1)
    finally:
        await conn.close()

    assert msg_id_str in payloads, (
        f"pigents_mirror NOTIFY not received within {_LISTEN_TIMEOUT}s for msg {msg_id_str}"
    )


async def test_broadcast_message_emits_mirror_notify_per_recipient(db_url: str) -> None:
    """broadcast_message() must emit one pigents_mirror NOTIFY per recipient message."""
    raw_dsn = db_url.replace("postgresql+asyncpg://", "postgresql://", 1)
    payloads: list[str] = []

    conn = await asyncpg.connect(raw_dsn)
    try:
        await conn.add_listener("pigents_mirror", lambda *args: payloads.append(args[3]))

        sf = build_session_factory(build_engine(db_url))
        async with sf() as session:
            msgs = await broadcast_message(
                from_agent_id=AGENT_A_ID,
                collective_id=COLLECTIVE_ID,
                content={"text": "broadcast mirror test"},
                session=session,
            )
            await session.commit()

        assert len(msgs) >= 1, "Expected at least one recipient for broadcast"
        expected_ids = {str(m.id) for m in msgs}

        deadline = asyncio.get_event_loop().time() + _LISTEN_TIMEOUT
        while not expected_ids.issubset(set(payloads)) and asyncio.get_event_loop().time() < deadline:
            await asyncio.sleep(0.1)
    finally:
        await conn.close()

    assert expected_ids.issubset(set(payloads)), (
        f"Not all pigents_mirror NOTIFYs received within {_LISTEN_TIMEOUT}s. "
        f"Expected: {expected_ids}, Got: {set(payloads)}"
    )
