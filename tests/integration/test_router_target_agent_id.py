"""P9-03 — target_agent_id short-circuit in route_human_message."""
from __future__ import annotations

import asyncio
import uuid

import pytest
from sqlalchemy import text

from pigents.db.session import build_engine, build_session_factory
from pigents.messaging.router import route_human_message

# Mirror the fixed IDs from conftest so we can reference them without importing it.
TEST_COLLECTIVE_ID = uuid.UUID("cccccccc-0000-0000-0000-000000000001")
AGENT_A_ID = uuid.UUID("aaaaaaaa-0000-0000-0000-000000000001")
AGENT_B_ID = uuid.UUID("aaaaaaaa-0000-0000-0000-000000000002")

# Extra agent with a \w-compatible name so @name parsing can be tested.
_NAME_AGENT_ID = uuid.UUID("aaaaaaaa-0000-0000-0000-000000009303")
_NAME_AGENT_NAME = "alice"

pytestmark = pytest.mark.usefixtures("seeded_agents", "reset_db")


# ---------------------------------------------------------------------------
# Module-scoped fixture: seed a named-routing test agent
# ---------------------------------------------------------------------------

@pytest.fixture(scope="module", autouse=True)
def seed_named_agent(db_url: str, schema: None) -> None:  # noqa: ARG001
    async def _seed() -> None:
        eng = build_engine(db_url)
        try:
            async with eng.begin() as conn:
                await conn.execute(
                    text(
                        "INSERT INTO agents"
                        " (id, collective_id, name, role, status, heartbeat_interval, created_at)"
                        " VALUES (:id, :cid, :name, 'tester', 'offline', 60, NOW())"
                        " ON CONFLICT (id) DO NOTHING"
                    ),
                    {"id": str(_NAME_AGENT_ID), "cid": str(TEST_COLLECTIVE_ID), "name": _NAME_AGENT_NAME},
                )
        finally:
            await eng.dispose()

    asyncio.run(_seed())


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _run(coro):  # type: ignore[no-untyped-def]
    return asyncio.run(coro)


async def _route(
    db_url: str,
    msg_text: str,
    *,
    target_agent_id: uuid.UUID | None = None,
) -> list:
    sf = build_session_factory(build_engine(db_url))
    async with sf() as session:
        msgs = await route_human_message(
            message_text=msg_text,
            platform="test",
            platform_chat_id="chat-1",
            collective_id=TEST_COLLECTIVE_ID,
            session=session,
            target_agent_id=target_agent_id,
        )
        await session.commit()
    return msgs


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------

def test_target_agent_id_routes_directly(db_url: str) -> None:
    """When target_agent_id is given the message goes to exactly that agent."""
    msgs = _run(_route(db_url, "hello", target_agent_id=AGENT_A_ID))
    assert len(msgs) == 1
    assert msgs[0].to_agent_id == AGENT_A_ID


def test_target_agent_id_ignores_name_in_text(db_url: str) -> None:
    """target_agent_id takes precedence over any @name mention in the text."""
    # Text names alice but we route to agent B explicitly.
    msgs = _run(_route(db_url, f"@{_NAME_AGENT_NAME} do something", target_agent_id=AGENT_B_ID))
    assert len(msgs) == 1
    assert msgs[0].to_agent_id == AGENT_B_ID


def test_target_agent_id_unknown_returns_empty(db_url: str) -> None:
    """An unknown target_agent_id (not in the collective) returns no messages."""
    msgs = _run(_route(db_url, "hello", target_agent_id=uuid.uuid4()))
    assert msgs == []


def test_no_target_agent_id_named_target(db_url: str) -> None:
    """Without target_agent_id, @name mention routes to the named agent."""
    msgs = _run(_route(db_url, f"@{_NAME_AGENT_NAME} help"))
    assert len(msgs) == 1
    assert msgs[0].to_agent_id == _NAME_AGENT_ID


def test_no_target_agent_id_broadcast(db_url: str) -> None:
    """Without target_agent_id and no name in text, message is broadcast to all agents."""
    msgs = _run(_route(db_url, "anyone there?"))
    recipient_ids = {m.to_agent_id for m in msgs}
    assert AGENT_A_ID in recipient_ids
    assert AGENT_B_ID in recipient_ids
