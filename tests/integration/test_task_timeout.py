"""P7-01 — Task timeout recovery (REL-02).

Tests verify that recover_timed_out_tasks():
  - requeues tasks within max_attempts as pending
  - marks tasks at max_attempts as failed
  - leaves tasks that haven't timed out untouched
  - writes an audit_log entry for each recovered task
"""
from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text

from pigents.db.session import build_engine, build_session_factory
from pigents.tasks.board import recover_timed_out_tasks

pytestmark = pytest.mark.asyncio

TIMEOUT_SECONDS = 30
COLLECTIVE_ID = uuid.UUID("cccccccc-0000-0000-0000-000000002701")
AGENT_ID = uuid.UUID("aaaaaaaa-0000-0000-0000-000000002701")


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def engine(db_url: str):  # type: ignore[no-untyped-def]
    eng = build_engine(db_url)
    yield eng
    asyncio.run(eng.dispose())


@pytest.fixture(scope="module", autouse=True)
def seed_collective_and_agent(db_url: str, schema: None) -> None:  # noqa: ARG001
    async def _seed() -> None:
        eng = build_engine(db_url)
        try:
            async with eng.begin() as conn:
                await conn.execute(
                    text(
                        "INSERT INTO collectives (id, name, created_at)"
                        " VALUES (:id, 'p7-timeout-collective', NOW())"
                        " ON CONFLICT (id) DO NOTHING"
                    ),
                    {"id": str(COLLECTIVE_ID)},
                )
                await conn.execute(
                    text(
                        "INSERT INTO agents"
                        " (id, collective_id, name, role, status, heartbeat_interval, created_at)"
                        " VALUES (:id, :cid, 'p7-timeout-agent', 'tester', 'offline', 60, NOW())"
                        " ON CONFLICT (id) DO NOTHING"
                    ),
                    {"id": str(AGENT_ID), "cid": str(COLLECTIVE_ID)},
                )
        finally:
            await eng.dispose()

    asyncio.run(_seed())


@pytest.fixture(autouse=True)
def clean_tasks(db_url: str) -> None:
    async def _clean() -> None:
        eng = build_engine(db_url)
        try:
            async with eng.begin() as conn:
                await conn.execute(
                    text("DELETE FROM audit_log WHERE agent_id = :id"),
                    {"id": str(AGENT_ID)},
                )
                await conn.execute(
                    text("DELETE FROM tasks WHERE assigned_agent_id = :id"),
                    {"id": str(AGENT_ID)},
                )
        finally:
            await eng.dispose()

    asyncio.run(_clean())
    yield
    asyncio.run(_clean())


async def _insert_task(
    db_url: str,
    *,
    started_at: datetime,
    attempts: int,
    max_attempts: int,
) -> uuid.UUID:
    task_id = uuid.uuid4()
    eng = build_engine(db_url)
    try:
        async with eng.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO tasks"
                    " (id, collective_id, assigned_agent_id, status, payload,"
                    "  attempts, max_attempts, started_at, created_at)"
                    " VALUES (:id, :cid, :aid, 'in_progress', '{}'::jsonb,"
                    "         :attempts, :max_attempts, :started_at, NOW())"
                ),
                {
                    "id": str(task_id),
                    "cid": str(COLLECTIVE_ID),
                    "aid": str(AGENT_ID),
                    "attempts": attempts,
                    "max_attempts": max_attempts,
                    "started_at": started_at,
                },
            )
    finally:
        await eng.dispose()
    return task_id


async def _task_status(db_url: str, task_id: uuid.UUID) -> str:
    eng = build_engine(db_url)
    try:
        async with eng.connect() as conn:
            row = await conn.execute(
                text("SELECT status FROM tasks WHERE id = :id"),
                {"id": str(task_id)},
            )
            return row.scalar_one()
    finally:
        await eng.dispose()


async def _audit_count(db_url: str, task_id: uuid.UUID) -> int:
    eng = build_engine(db_url)
    try:
        async with eng.connect() as conn:
            row = await conn.execute(
                text(
                    "SELECT COUNT(*) FROM audit_log"
                    " WHERE event_type = 'task_timeout_recovery'"
                    " AND details->>'task_id' = :tid"
                ),
                {"tid": str(task_id)},
            )
            return row.scalar_one()
    finally:
        await eng.dispose()


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


async def test_requeues_task_with_remaining_attempts(db_url: str) -> None:
    old_start = datetime.now(UTC) - timedelta(seconds=TIMEOUT_SECONDS + 1)
    task_id = await _insert_task(db_url, started_at=old_start, attempts=1, max_attempts=3)

    sf = build_session_factory(build_engine(db_url))
    async with sf() as session:
        recovered = await recover_timed_out_tasks(AGENT_ID, TIMEOUT_SECONDS, session)

    assert recovered == 1
    assert await _task_status(db_url, task_id) == "pending"
    assert await _audit_count(db_url, task_id) == 1


async def test_fails_task_at_max_attempts(db_url: str) -> None:
    old_start = datetime.now(UTC) - timedelta(seconds=TIMEOUT_SECONDS + 1)
    task_id = await _insert_task(db_url, started_at=old_start, attempts=3, max_attempts=3)

    sf = build_session_factory(build_engine(db_url))
    async with sf() as session:
        recovered = await recover_timed_out_tasks(AGENT_ID, TIMEOUT_SECONDS, session)

    assert recovered == 1
    assert await _task_status(db_url, task_id) == "failed"
    assert await _audit_count(db_url, task_id) == 1


async def test_ignores_task_within_timeout(db_url: str) -> None:
    recent_start = datetime.now(UTC) - timedelta(seconds=TIMEOUT_SECONDS - 5)
    task_id = await _insert_task(db_url, started_at=recent_start, attempts=1, max_attempts=3)

    sf = build_session_factory(build_engine(db_url))
    async with sf() as session:
        recovered = await recover_timed_out_tasks(AGENT_ID, TIMEOUT_SECONDS, session)

    assert recovered == 0
    assert await _task_status(db_url, task_id) == "in_progress"
    assert await _audit_count(db_url, task_id) == 0


async def test_mixed_tasks_recovered_selectively(db_url: str) -> None:
    old_start = datetime.now(UTC) - timedelta(seconds=TIMEOUT_SECONDS + 10)
    recent_start = datetime.now(UTC) - timedelta(seconds=TIMEOUT_SECONDS - 5)

    stuck_id = await _insert_task(db_url, started_at=old_start, attempts=1, max_attempts=3)
    fresh_id = await _insert_task(db_url, started_at=recent_start, attempts=1, max_attempts=3)

    sf = build_session_factory(build_engine(db_url))
    async with sf() as session:
        recovered = await recover_timed_out_tasks(AGENT_ID, TIMEOUT_SECONDS, session)

    assert recovered == 1
    assert await _task_status(db_url, stuck_id) == "pending"
    assert await _task_status(db_url, fresh_id) == "in_progress"


async def test_no_tasks_returns_zero(db_url: str) -> None:
    sf = build_session_factory(build_engine(db_url))
    async with sf() as session:
        recovered = await recover_timed_out_tasks(AGENT_ID, TIMEOUT_SECONDS, session)

    assert recovered == 0
