"""Tests for P11-08: consolidated heartbeat DB writes."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from sqlalchemy import text

from pigents.agent.core import AgentCore, _write_heartbeat_and_set_status
from pigents.db.session import build_engine, build_session_factory

from .conftest import _DEFAULT_DB_URL, AGENT_A_ID, TEST_COLLECTIVE_ID

_DB_URL = _DEFAULT_DB_URL
_AGENT_ID = AGENT_A_ID
_COLLECTIVE_ID = TEST_COLLECTIVE_ID


# ---------------------------------------------------------------------------
# (a) Combined helper issues two execute calls and exactly one commit
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_combined_helper_single_commit():
    """_write_heartbeat_and_set_status executes both statements and commits once."""
    session = AsyncMock()

    await _write_heartbeat_and_set_status(session, _AGENT_ID, tasks_processed=3)

    assert session.execute.await_count == 2, "Expected exactly two execute calls"
    assert session.commit.await_count == 1, "Expected exactly one commit"

    # First call should be the UPDATE agents statement.
    first_sql = str(session.execute.call_args_list[0].args[0])
    assert "UPDATE agents" in first_sql

    # Second call should be the INSERT INTO heartbeat_log statement.
    second_sql = str(session.execute.call_args_list[1].args[0])
    assert "heartbeat_log" in second_sql


# ---------------------------------------------------------------------------
# (b) _heartbeat_loop uses the combined helper (not the two old helpers)
# ---------------------------------------------------------------------------


def _make_core() -> AgentCore:
    settings = MagicMock()
    settings.heartbeat_interval = 1
    settings.task_timeout_seconds = 60
    settings.local_context_budget = 4096
    return AgentCore(settings=settings)


@asynccontextmanager
async def _null_session():
    yield AsyncMock()


def _null_session_factory():
    return _null_session()


@pytest.mark.asyncio
async def test_heartbeat_loop_uses_combined_helper():
    """After one heartbeat iteration, the end-of-cycle heartbeat write and status
    update happen via the combined helper in a single commit (called once)."""
    combined = AsyncMock()

    async def mock_recover(agent_id, timeout, session, exclude_ids=None):  # noqa: ARG001
        pass

    async def mock_schedules(agent_id, collective_id, session):  # noqa: ARG001
        return 0

    async def mock_process_messages(agent_id, collective_id, session):  # noqa: ARG001
        return 0

    async def mock_checkout(agent_id, session):  # noqa: ARG001
        return []

    async def mock_sleep(shutdown, wake, timeout):  # noqa: ARG001
        shutdown.set()

    core = _make_core()

    async def mock_ollama_health(local_client, agent_id, session_factory):  # noqa: ARG001
        pass

    core._check_and_update_ollama_health = mock_ollama_health

    with (
        patch("pigents.agent.core.recover_timed_out_tasks", mock_recover),
        patch("pigents.agent.core.check_due_schedules", mock_schedules),
        patch("pigents.agent.core.process_incoming_messages", mock_process_messages),
        patch("pigents.agent.core.checkout_pending_tasks", mock_checkout),
        patch("pigents.agent.core._sleep_until_wake", mock_sleep),
        patch("pigents.agent.core._write_heartbeat_and_set_status", combined),
    ):
        await core._heartbeat_loop(
            agent_id=_AGENT_ID,
            collective_id=_COLLECTIVE_ID,
            session_factory=_null_session_factory,
            local_client=MagicMock(),
            cloud_client=None,
            wake_event=asyncio.Event(),
            available_skills={},
        )

    combined.assert_awaited_once()


# ---------------------------------------------------------------------------
# (c) Real DB: both agents.status and heartbeat_log are updated in one call
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_combined_helper_writes_both_tables(db_url, schema, seeded_agents, reset_db):  # noqa: ARG001
    """Calling _write_heartbeat_and_set_status updates agents.status and inserts a
    heartbeat_log row within the same transaction."""
    engine = build_engine(db_url)
    sf = build_session_factory(engine)

    try:
        async with sf() as session:
            await _write_heartbeat_and_set_status(session, _AGENT_ID, tasks_processed=7)

        async with engine.connect() as conn:
            status_row = await conn.execute(
                text("SELECT status FROM agents WHERE id = :id"),
                {"id": str(_AGENT_ID)},
            )
            assert status_row.scalar() == "online"

            hb_row = await conn.execute(
                text(
                    "SELECT tasks_processed FROM heartbeat_log "
                    "WHERE agent_id = :id ORDER BY recorded_at DESC LIMIT 1"
                ),
                {"id": str(_AGENT_ID)},
            )
            assert hb_row.scalar() == 7

    finally:
        await engine.dispose()
