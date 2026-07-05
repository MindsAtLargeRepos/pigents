"""Tests for message task priority in checkout and heartbeat loop drain.

Verifies that:
  (a) checkout_pending_tasks returns message tasks before non-message tasks.
  (b) checkout_message_tasks returns only message-type tasks.
  (c) The heartbeat loop drains message tasks between non-message tasks.
"""
from __future__ import annotations

import asyncio
import uuid
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from sqlalchemy import text

from pigents.agent.core import AgentCore, _is_message_task
from pigents.db.session import build_engine, build_session_factory
from pigents.tasks.board import checkout_message_tasks, checkout_pending_tasks

from .conftest import _DEFAULT_DB_URL, AGENT_A_ID, TEST_COLLECTIVE_ID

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


async def _seed_tasks(engine, agent_id: uuid.UUID, collective_id: uuid.UUID) -> tuple[uuid.UUID, uuid.UUID]:
    """Seed one scheduled task and one message task. Returns (scheduled_id, message_id)."""
    scheduled_id = uuid.uuid4()
    message_id = uuid.uuid4()
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO tasks (id, collective_id, assigned_agent_id, status, payload, created_at) VALUES "
                "(:s_id, :cid, :aid, 'pending', '{\"type\": \"scheduled\", \"description\": \"do work\"}'::jsonb, NOW() - interval '2 seconds'),"
                "(:m_id, :cid, :aid, 'pending', '{\"type\": \"message\",   \"description\": \"hello\"}'::jsonb,   NOW() - interval '1 second')"
            ),
            {"s_id": str(scheduled_id), "m_id": str(message_id), "cid": str(collective_id), "aid": str(agent_id)},
        )
    return scheduled_id, message_id


# ---------------------------------------------------------------------------
# (a) checkout_pending_tasks orders message tasks first
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_checkout_pending_tasks_message_first(db_url, schema, seeded_agents, reset_db):  # noqa: ARG001
    engine = build_engine(db_url)
    sf = build_session_factory(engine)

    try:
        scheduled_id, message_id = await _seed_tasks(engine, _AGENT_ID, _COLLECTIVE_ID)

        async with sf() as session:
            tasks = await checkout_pending_tasks(_AGENT_ID, session)

        assert len(tasks) == 2
        assert tasks[0].id == message_id, "message task must be first"
        assert tasks[1].id == scheduled_id, "scheduled task must be second"
    finally:
        await engine.dispose()


# ---------------------------------------------------------------------------
# (b) checkout_message_tasks returns only message tasks
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_checkout_message_tasks_only(db_url, schema, seeded_agents, reset_db):  # noqa: ARG001
    engine = build_engine(db_url)
    sf = build_session_factory(engine)

    try:
        _scheduled_id, message_id = await _seed_tasks(engine, _AGENT_ID, _COLLECTIVE_ID)

        async with sf() as session:
            tasks = await checkout_message_tasks(_AGENT_ID, session)

        assert len(tasks) == 1
        assert tasks[0].id == message_id
        payload = tasks[0].payload
        assert payload.get("type") == "message"
    finally:
        await engine.dispose()


# ---------------------------------------------------------------------------
# (c) _is_message_task helper
# ---------------------------------------------------------------------------


def test_is_message_task_true():
    task = MagicMock()
    task.payload = {"type": "message", "description": "hi"}
    assert _is_message_task(task) is True


def test_is_message_task_false_scheduled():
    task = MagicMock()
    task.payload = {"type": "scheduled", "description": "do work"}
    assert _is_message_task(task) is False


def test_is_message_task_false_no_type():
    task = MagicMock()
    task.payload = {"description": "no type key"}
    assert _is_message_task(task) is False


# ---------------------------------------------------------------------------
# (d) heartbeat loop drains message tasks between non-message tasks
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_heartbeat_drains_messages_between_other_tasks():
    """After each non-message task, the loop calls process_incoming_messages
    and checkout_message_tasks to drain any queued messages immediately."""
    call_log: list[str] = []

    # One non-message task in the initial checkout batch.
    fake_scheduled = MagicMock()
    fake_scheduled.id = uuid.uuid4()
    fake_scheduled.payload = {"type": "scheduled", "description": "work"}

    # One message task returned by the drain step.
    fake_message = MagicMock()
    fake_message.id = uuid.uuid4()
    fake_message.payload = {"type": "message", "description": "hi"}

    async def mock_checkout(agent_id, session):
        call_log.append("checkout")
        return [fake_scheduled]

    drain_called = False

    async def mock_checkout_messages(agent_id, session):
        nonlocal drain_called
        if not drain_called:
            drain_called = True
            call_log.append("checkout_messages")
            return [fake_message]
        call_log.append("checkout_messages_empty")
        return []

    async def mock_process_messages(agent_id, collective_id, session):
        call_log.append("process_messages_drain")
        return 0

    run_order: list[uuid.UUID] = []

    core = _make_core()

    async def mock_run_task(task, **kwargs):  # noqa: ARG001
        run_order.append(task.id)

    core._run_task = mock_run_task

    async def mock_ollama_health(local_client, agent_id, session_factory):  # noqa: ARG001
        pass

    core._check_and_update_ollama_health = mock_ollama_health

    async def mock_sleep(shutdown, wake, timeout):  # noqa: ARG001
        # R5: task execution runs in a background worker — let it finish
        # draining the batch before requesting shutdown.
        if core._worker is not None:
            await core._worker
        shutdown.set()

    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def _null_session():
        yield MagicMock()

    def _null_sf():
        return _null_session()

    with (
        patch("pigents.agent.core.recover_timed_out_tasks", AsyncMock()),
        patch("pigents.agent.core.check_due_schedules", AsyncMock(return_value=0)),
        patch("pigents.agent.core.process_incoming_messages", mock_process_messages),
        patch("pigents.agent.core.checkout_pending_tasks", mock_checkout),
        patch("pigents.agent.core.checkout_message_tasks", mock_checkout_messages),
        patch("pigents.agent.core._sleep_until_wake", mock_sleep),
        patch("pigents.agent.core._write_heartbeat_and_set_status", AsyncMock()),
        patch("pigents.agent.core._set_agent_status", AsyncMock()),
    ):
        await core._heartbeat_loop(
            agent_id=_AGENT_ID,
            collective_id=_COLLECTIVE_ID,
            session_factory=_null_sf,
            local_client=MagicMock(),
            cloud_client=None,
            wake_event=asyncio.Event(),
            available_skills={},
        )

    # Scheduled task ran first, then message task was drained and ran second.
    assert run_order == [fake_scheduled.id, fake_message.id], (
        f"Expected [scheduled, message] but got {run_order}"
    )
    assert "process_messages_drain" in call_log, "process_incoming_messages should be called during drain"
    assert "checkout_messages" in call_log, "checkout_message_tasks should be called during drain"
