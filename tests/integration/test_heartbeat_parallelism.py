"""Tests for P11-04/P11-05: parallel Stage A in _heartbeat_loop."""
from __future__ import annotations

import asyncio
import time
import uuid
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from sqlalchemy import text

from pigents.agent.core import AgentCore
from pigents.db.session import build_engine, build_session_factory
from pigents.messaging.router import process_incoming_messages
from pigents.tasks.board import checkout_pending_tasks

from .conftest import (
    _DEFAULT_DB_URL,
    AGENT_A_ID,
    TEST_COLLECTIVE_ID,
)

_DB_URL = _DEFAULT_DB_URL
_AGENT_ID = AGENT_A_ID
_COLLECTIVE_ID = TEST_COLLECTIVE_ID


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_core() -> AgentCore:
    settings = MagicMock()
    settings.heartbeat_interval = 1
    settings.task_timeout_seconds = 60
    settings.local_context_budget = 4096
    return AgentCore(settings=settings)


@asynccontextmanager
async def _null_session():
    yield MagicMock()


def _null_session_factory():
    return _null_session()


# ---------------------------------------------------------------------------
# Test A: Stage A operations are issued before Stage B
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_stage_a_before_stage_b_and_c():
    """All Stage A ops (ollama, recover, schedules) appear in the call log before Stage B
    (process_incoming_messages) and Stage B appears before Stage C (checkout)."""
    call_log: list[str] = []

    async def mock_recover(agent_id, timeout, session, exclude_ids=None):
        call_log.append("recover")

    async def mock_schedules(agent_id, collective_id, session):
        call_log.append("schedules")
        return 0

    async def mock_process_messages(agent_id, collective_id, session):
        call_log.append("process_messages")
        return 0

    async def mock_checkout(agent_id, session):
        call_log.append("checkout")
        return []

    core = _make_core()

    _orig_health = core._check_and_update_ollama_health

    async def mock_ollama_health(local_client, agent_id, session_factory):  # noqa: ARG001
        call_log.append("ollama_health")

    core._check_and_update_ollama_health = mock_ollama_health

    # Exit the loop after one iteration.
    async def mock_sleep(shutdown, wake, timeout):  # noqa: ARG001
        shutdown.set()

    with (
        patch("pigents.agent.core.recover_timed_out_tasks", mock_recover),
        patch("pigents.agent.core.check_due_schedules", mock_schedules),
        patch("pigents.agent.core.process_incoming_messages", mock_process_messages),
        patch("pigents.agent.core.checkout_pending_tasks", mock_checkout),
        patch("pigents.agent.core._sleep_until_wake", mock_sleep),
        patch("pigents.agent.core._write_heartbeat_and_set_status", AsyncMock()),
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

    stage_a_ops = {"recover", "schedules", "ollama_health"}
    assert stage_a_ops.issubset(set(call_log)), "Not all Stage A ops were called"

    stage_b_pos = call_log.index("process_messages")
    for op in stage_a_ops:
        assert call_log.index(op) < stage_b_pos, f"{op} was not called before process_messages"

    stage_c_pos = call_log.index("checkout")
    assert stage_b_pos < stage_c_pos, "process_messages must precede checkout"


# ---------------------------------------------------------------------------
# Test B: message created in Stage B is available for checkout in Stage C
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_message_to_task_stage_b_then_c(db_url, schema, seeded_agents, reset_db):  # noqa: ARG001
    """An inbound message inserted into the DB is converted to a task in Stage B and
    checked out in Stage C."""
    engine = build_engine(db_url)
    sf = build_session_factory(engine)

    msg_id = uuid.uuid4()

    try:
        # Seed one inbound message for AGENT_A.
        async with engine.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO messages"
                    " (id, collective_id, to_agent_id, direction, source,"
                    "  content, created_at)"
                    " VALUES (:id, :cid, :to, 'inbound', 'human',"
                    "  '{\"text\": \"Hello from test\"}'::jsonb, NOW())"
                ),
                {
                    "id": str(msg_id),
                    "cid": str(_COLLECTIVE_ID),
                    "to": str(_AGENT_ID),
                },
            )

        # Stage B: convert the message to a task.
        async with sf() as session:
            enqueued = await process_incoming_messages(_AGENT_ID, _COLLECTIVE_ID, session)

        assert enqueued == 1, "Expected exactly one message to be converted to a task"

        # Stage C: check out the task created in Stage B.
        async with sf() as session:
            pending = await checkout_pending_tasks(_AGENT_ID, session)

        assert len(pending) == 1, "Expected checkout to return the task created in Stage B"
        payload = pending[0].payload
        assert payload.get("type") == "message"
        assert payload.get("message_id") == str(msg_id)

    finally:
        await engine.dispose()


# ---------------------------------------------------------------------------
# Test C: combined pre-task latency < 500ms against the real test DB
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_pre_task_latency_under_500ms(db_url, schema, seeded_agents, reset_db):  # noqa: ARG001
    """Stage A (gather) + Stage B + Stage C complete in under 500ms against the live test DB."""
    from pigents.tasks.board import recover_timed_out_tasks
    from pigents.tasks.scheduler import check_due_schedules

    engine = build_engine(db_url)
    sf = build_session_factory(engine)

    try:
        start = time.monotonic()

        # Stage A.
        async def _recover():
            async with sf() as session:
                await recover_timed_out_tasks(_AGENT_ID, 60, session)

        async def _schedules():
            async with sf() as session:
                await check_due_schedules(_AGENT_ID, _COLLECTIVE_ID, session)

        # Ollama health check is an HTTP call — skip it in this timing test.
        await asyncio.gather(_recover(), _schedules())

        # Stage B.
        async with sf() as session:
            await process_incoming_messages(_AGENT_ID, _COLLECTIVE_ID, session)

        # Stage C.
        async with sf() as session:
            await checkout_pending_tasks(_AGENT_ID, session)

        elapsed_ms = (time.monotonic() - start) * 1000
        assert elapsed_ms < 500, f"Pre-task latency {elapsed_ms:.1f}ms exceeded 500ms budget"

    finally:
        await engine.dispose()
