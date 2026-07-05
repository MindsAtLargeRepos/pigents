"""Tests for P12-09: busy agent status."""
from __future__ import annotations

import asyncio
import uuid
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from sqlalchemy import text

from pigents.agent.core import AgentCore, _set_agent_status, _write_heartbeat_and_set_status
from pigents.db.session import build_engine, build_session_factory

from .conftest import _DEFAULT_DB_URL, AGENT_A_ID, TEST_COLLECTIVE_ID

_DB_URL = _DEFAULT_DB_URL
_AGENT_ID = AGENT_A_ID
_COLLECTIVE_ID = TEST_COLLECTIVE_ID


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


# ---------------------------------------------------------------------------
# (a) Heartbeat loop calls _set_agent_status("busy") before running a task
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_busy_status_written_before_task():
    """`_set_agent_status` is called with 'busy' before `_run_task` executes."""
    status_calls: list[str] = []

    async def mock_set_status(session, agent_id, status):  # noqa: ARG001
        status_calls.append(status)

    task_ran = []

    async def mock_run_task(**kwargs):  # noqa: ARG001
        # Record the statuses written so far when the task runs
        task_ran.append(list(status_calls))

    fake_task = MagicMock()
    fake_task.id = uuid.uuid4()

    async def mock_recover(agent_id, timeout, session, exclude_ids=None):  # noqa: ARG001
        pass

    async def mock_schedules(agent_id, collective_id, session):  # noqa: ARG001
        return 0

    async def mock_process_messages(agent_id, collective_id, session):  # noqa: ARG001
        return 0

    async def mock_checkout(agent_id, session):  # noqa: ARG001
        return [fake_task]

    async def mock_sleep(shutdown, wake, timeout):  # noqa: ARG001
        # R5: task execution runs in a background worker — let it finish
        # before requesting shutdown so the busy write is observable.
        if core._worker is not None:
            await core._worker
        shutdown.set()

    core = _make_core()

    async def mock_ollama_health(local_client, agent_id, session_factory):  # noqa: ARG001
        pass

    core._check_and_update_ollama_health = mock_ollama_health
    core._run_task = mock_run_task

    with (
        patch("pigents.agent.core.recover_timed_out_tasks", mock_recover),
        patch("pigents.agent.core.check_due_schedules", mock_schedules),
        patch("pigents.agent.core.process_incoming_messages", mock_process_messages),
        patch("pigents.agent.core.checkout_pending_tasks", mock_checkout),
        patch("pigents.agent.core.checkout_message_tasks", AsyncMock(return_value=[])),
        patch("pigents.agent.core._sleep_until_wake", mock_sleep),
        patch("pigents.agent.core._write_heartbeat_and_set_status", AsyncMock()),
        patch("pigents.agent.core._set_agent_status", mock_set_status),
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

    assert task_ran, "mock_run_task was never called"
    assert "busy" in task_ran[0], (
        f"Expected 'busy' to have been written before task ran; "
        f"status_calls at task run time: {task_ran[0]}"
    )


# ---------------------------------------------------------------------------
# (b) _write_heartbeat_and_set_status defaults to "online" after task loop
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_heartbeat_write_defaults_to_online():
    """_write_heartbeat_and_set_status issues UPDATE agents with status='online'."""
    session = AsyncMock()
    await _write_heartbeat_and_set_status(session, _AGENT_ID, tasks_processed=1)

    first_sql = str(session.execute.call_args_list[0].args[0])
    assert "UPDATE agents" in first_sql

    first_params = session.execute.call_args_list[0].args[1]
    assert first_params["status"] == "online"


# ---------------------------------------------------------------------------
# (c) DB: status transitions online → busy → online correctly
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_status_transitions_busy_then_online(db_url, schema, seeded_agents, reset_db):  # noqa: ARG001
    """Agent status can be set to 'busy', then back to 'online' via heartbeat write."""
    engine = build_engine(db_url)
    sf = build_session_factory(engine)

    try:
        # Set to busy
        async with sf() as session:
            await _set_agent_status(session, _AGENT_ID, "busy")

        async with engine.connect() as conn:
            row = await conn.execute(
                text("SELECT status FROM agents WHERE id = :id"),
                {"id": str(_AGENT_ID)},
            )
            assert row.scalar() == "busy"

        # Heartbeat write restores to online
        async with sf() as session:
            await _write_heartbeat_and_set_status(session, _AGENT_ID, tasks_processed=1)

        async with engine.connect() as conn:
            row = await conn.execute(
                text("SELECT status FROM agents WHERE id = :id"),
                {"id": str(_AGENT_ID)},
            )
            assert row.scalar() == "online"

    finally:
        await engine.dispose()


# ---------------------------------------------------------------------------
# (d) CSS: badge-busy class is defined
# ---------------------------------------------------------------------------


def test_badge_busy_css_defined():
    """The pigents.css file defines a .badge-busy rule."""
    from pathlib import Path

    css_path = (
        Path(__file__).parent.parent.parent
        / "pigents"
        / "dashboard"
        / "static"
        / "css"
        / "pigents.css"
    )
    css = css_path.read_text()
    assert ".badge-busy" in css, "Expected .badge-busy class in pigents.css"
    assert "badge-busy" not in css.replace(".badge-busy", ""), (
        "badge-busy class definition is missing"
    )
