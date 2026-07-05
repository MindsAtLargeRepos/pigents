"""T-D04 — Postgres pass: checkout index + consolidated heartbeat sessions.

Covers:
  - the ix_tasks_checkout index exists after migration and the hot checkout
    query can use it (index scan, not seq scan)
  - the heartbeat loop runs process_incoming_messages and
    checkout_pending_tasks in a single DB session per cycle (and the same for
    the mid-cycle message drain), halving short-lived sessions to a Postgres
    that lives on another Pi
"""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from sqlalchemy import text

from pigents.agent.core import AgentCore
from pigents.db.session import build_engine, build_session_factory
from pigents.tasks.board import checkout_pending_tasks, create_task

from .conftest import AGENT_A_ID, TEST_COLLECTIVE_ID

_AGENT_ID = AGENT_A_ID
_COLLECTIVE_ID = TEST_COLLECTIVE_ID


# ---------------------------------------------------------------------------
# Index existence and usability (real DB)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_checkout_index_exists(db_url, schema):  # noqa: ARG001
    engine = build_engine(db_url)
    try:
        async with engine.connect() as conn:
            row = await conn.execute(
                text(
                    "SELECT indexdef FROM pg_indexes "
                    "WHERE tablename = 'tasks' AND indexname = 'ix_tasks_checkout'"
                )
            )
            indexdef = row.scalar()
        assert indexdef is not None, "ix_tasks_checkout missing — migration 0013 not applied"
        for col in ("assigned_agent_id", "status", "scheduled_at"):
            assert col in indexdef
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_checkout_query_uses_index(db_url, schema, seeded_agents, reset_db):  # noqa: ARG001
    """EXPLAIN on the checkout filter shows an index scan on ix_tasks_checkout.

    enable_seqscan is disabled for the check: on a near-empty test table the
    planner would otherwise always pick a seq scan regardless of indexes.
    """
    engine = build_engine(db_url)
    sf = build_session_factory(engine)
    try:
        async with sf() as session:
            await create_task(
                collective_id=_COLLECTIVE_ID,
                session=session,
                assigned_agent_id=_AGENT_ID,
                payload={"type": "message", "description": "hi"},
            )

        async with engine.connect() as conn:
            await conn.execute(text("SET enable_seqscan = off"))
            rows = await conn.execute(
                text(
                    "EXPLAIN SELECT * FROM tasks "
                    "WHERE assigned_agent_id = :aid AND status = 'pending' "
                    "AND (scheduled_at IS NULL OR scheduled_at <= now())"
                ),
                {"aid": str(_AGENT_ID)},
            )
            plan = "\n".join(r[0] for r in rows)
        assert "ix_tasks_checkout" in plan, f"checkout query did not use the index:\n{plan}"
    finally:
        await engine.dispose()


# ---------------------------------------------------------------------------
# Shared session: message conversion + checkout in one round-trip context
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_checkout_sees_tasks_created_in_same_session(
    db_url, schema, seeded_agents, reset_db  # noqa: ARG001
):
    """A task created and checked out within one session round-trips correctly —
    the consolidation must not hide freshly-converted message tasks."""
    engine = build_engine(db_url)
    sf = build_session_factory(engine)
    try:
        async with sf() as session:
            created = await create_task(
                collective_id=_COLLECTIVE_ID,
                session=session,
                assigned_agent_id=_AGENT_ID,
                payload={"type": "message", "description": "same-session checkout"},
            )
            claimed = await checkout_pending_tasks(_AGENT_ID, session)
        assert [t.id for t in claimed] == [created.id]
        assert claimed[0].status == "in_progress"
    finally:
        await engine.dispose()


# ---------------------------------------------------------------------------
# Loop-level: Stage B and Stage C share one session object
# ---------------------------------------------------------------------------


def _make_core() -> AgentCore:
    settings = MagicMock()
    settings.heartbeat_interval = 1
    settings.task_timeout_seconds = 60
    settings.local_context_budget = 4096
    return AgentCore(settings=settings)


@pytest.mark.asyncio
async def test_loop_converts_and_checks_out_in_one_session():
    """One heartbeat cycle: process_incoming_messages and checkout_pending_tasks
    receive the *same* session object (T-D04)."""
    seen_sessions: dict[str, object] = {}

    @asynccontextmanager
    async def _fresh_session():
        # Each `async with session_factory()` yields a distinct mock, so shared
        # usage is only possible if the loop reuses one context for both calls.
        yield AsyncMock()

    async def mock_recover(agent_id, timeout, session, exclude_ids=None):  # noqa: ARG001
        pass

    async def mock_schedules(agent_id, collective_id, session):  # noqa: ARG001
        return 0

    async def mock_process_messages(agent_id, collective_id, session):  # noqa: ARG001
        seen_sessions["process_incoming_messages"] = session
        return 0

    async def mock_checkout(agent_id, session):  # noqa: ARG001
        seen_sessions["checkout_pending_tasks"] = session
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
        patch("pigents.agent.core._write_heartbeat_and_set_status", AsyncMock()),
    ):
        await core._heartbeat_loop(
            agent_id=_AGENT_ID,
            collective_id=_COLLECTIVE_ID,
            session_factory=_fresh_session,
            local_client=MagicMock(),
            cloud_client=None,
            wake_event=asyncio.Event(),
            available_skills={},
        )

    assert seen_sessions["process_incoming_messages"] is seen_sessions["checkout_pending_tasks"]
