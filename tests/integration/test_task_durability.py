"""P7-05 — Task durability across agent restart.

Tests verify:
  - detect_orphaned_tasks finds in_progress tasks left from a prior run
  - requeue_or_resume_orphaned transitions orphans to pending (or failed at max attempts)
  - pending tasks accumulate in Postgres while no agent is running
  - the agent startup path requeues orphaned in_progress tasks before the heartbeat loop
  - pending tasks created while the agent is offline are processed on restart
"""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import text

from pigents.db.session import build_engine, build_session_factory
from pigents.tasks.board import detect_orphaned_tasks, requeue_or_resume_orphaned

COLLECTIVE_ID = uuid.UUID("cccccccc-0000-0000-0000-000000002705")
AGENT_ID = uuid.UUID("aaaaaaaa-0000-0000-0000-000000002715")
AGENT_NAME = "p7-durability-agent"
TEST_HEARTBEAT_INTERVAL = 5

PROJECT_ROOT = Path(__file__).parent.parent.parent


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module", autouse=True)
def seed_collective_and_agent(db_url: str, schema: None) -> None:  # noqa: ARG001
    async def _seed() -> None:
        eng = build_engine(db_url)
        try:
            async with eng.begin() as conn:
                await conn.execute(
                    text(
                        "INSERT INTO collectives (id, name, created_at)"
                        " VALUES (:id, 'p7-durability-collective', NOW())"
                        " ON CONFLICT (id) DO NOTHING"
                    ),
                    {"id": str(COLLECTIVE_ID)},
                )
                await conn.execute(
                    text(
                        "INSERT INTO agents"
                        " (id, collective_id, name, role, status,"
                        "  heartbeat_interval, created_at)"
                        " VALUES (:id, :cid, :name, 'tester', 'offline', :hb, NOW())"
                        " ON CONFLICT (id) DO NOTHING"
                    ),
                    {
                        "id": str(AGENT_ID),
                        "cid": str(COLLECTIVE_ID),
                        "name": AGENT_NAME,
                        "hb": TEST_HEARTBEAT_INTERVAL,
                    },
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
                await conn.execute(
                    text("DELETE FROM heartbeat_log WHERE agent_id = :id"),
                    {"id": str(AGENT_ID)},
                )
        finally:
            await eng.dispose()

    asyncio.run(_clean())
    yield
    asyncio.run(_clean())


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


async def _insert_task(
    db_url: str,
    *,
    status: str = "in_progress",
    attempts: int = 1,
    max_attempts: int = 3,
    payload: dict | None = None,  # type: ignore[type-arg]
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
                    " VALUES (:id, :cid, :aid, :status, cast(:payload as jsonb),"
                    "         :attempts, :max_attempts, :started_at, NOW())"
                ),
                {
                    "id": str(task_id),
                    "cid": str(COLLECTIVE_ID),
                    "aid": str(AGENT_ID),
                    "status": status,
                    "payload": json.dumps(payload or {"description": "no-op test task"}),
                    "attempts": attempts,
                    "max_attempts": max_attempts,
                    "started_at": datetime.now(UTC) if status == "in_progress" else None,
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


async def _wait_for_heartbeat(db_url: str, timeout: float = 30.0) -> bool:
    eng = build_engine(db_url)
    deadline = time.monotonic() + timeout
    try:
        while time.monotonic() < deadline:
            async with eng.connect() as conn:
                row = await conn.execute(
                    text("SELECT COUNT(*) FROM heartbeat_log WHERE agent_id = :id"),
                    {"id": str(AGENT_ID)},
                )
                if (row.scalar() or 0) > 0:
                    return True
            await asyncio.sleep(0.5)
        return False
    finally:
        await eng.dispose()


async def _wait_for_orphan_recovery(
    db_url: str,
    task_id: uuid.UUID,
    *,
    inserted_attempts: int,
    timeout: float = 30.0,
) -> str | None:
    """Poll until there is proof that startup orphan recovery ran on the task.

    Proof is either the task leaving in_progress (requeued/completed/failed) or
    its attempt counter rising above *inserted_attempts*: checkout only claims
    *pending* tasks and increments attempts, so a higher counter means the
    orphan was requeued and re-claimed even if the poll never sampled the
    transient pending state (the flake this replaced — a slow inference could
    hold the re-claimed task in_progress past any fixed poll window).
    Returns the observed status, or None on timeout.
    """
    eng = build_engine(db_url)
    deadline = time.monotonic() + timeout
    try:
        while time.monotonic() < deadline:
            async with eng.connect() as conn:
                row = await conn.execute(
                    text("SELECT status, attempts FROM tasks WHERE id = :id"),
                    {"id": str(task_id)},
                )
                rec = row.one_or_none()
                if rec is not None:
                    status, attempts = rec
                    if status != "in_progress" or attempts > inserted_attempts:
                        return str(status)
            await asyncio.sleep(0.5)
        return None
    finally:
        await eng.dispose()


async def _wait_for_task_terminal(
    db_url: str,
    task_id: uuid.UUID,
    timeout: float = 120.0,
) -> str | None:
    """Poll until the task reaches completed or failed."""
    eng = build_engine(db_url)
    deadline = time.monotonic() + timeout
    try:
        while time.monotonic() < deadline:
            async with eng.connect() as conn:
                row = await conn.execute(
                    text("SELECT status FROM tasks WHERE id = :id"),
                    {"id": str(task_id)},
                )
                status = row.scalar_one_or_none()
                if status in {"completed", "failed"}:
                    return status
            await asyncio.sleep(0.5)
        return None
    finally:
        await eng.dispose()


def _agent_proc_env(db_url: str) -> dict[str, str]:
    return {
        **os.environ,
        "PIGENTS_DATABASE_URL": db_url,
        "PIGENTS_AGENT_NAME": AGENT_NAME,
        "PIGENTS_AGENT_ROLE": "tester",
        "PIGENTS_HEARTBEAT_INTERVAL": str(TEST_HEARTBEAT_INTERVAL),
        "PIGENTS_LOCAL_MODEL": "tinyllama",
        "PIGENTS_METRICS_PORT": "0",
    }


# ---------------------------------------------------------------------------
# Unit tests — no process spawning, direct DB calls
# ---------------------------------------------------------------------------


async def test_detect_orphaned_finds_in_progress_tasks(db_url: str) -> None:
    """detect_orphaned_tasks returns in_progress tasks for the agent."""
    task_id = await _insert_task(db_url, status="in_progress")

    sf = build_session_factory(build_engine(db_url))
    async with sf() as session:
        orphaned = await detect_orphaned_tasks(AGENT_ID, session)

    assert any(str(t.id) == str(task_id) for t in orphaned)


async def test_detect_orphaned_ignores_pending_tasks(db_url: str) -> None:
    """detect_orphaned_tasks does not return pending tasks."""
    await _insert_task(db_url, status="pending")

    sf = build_session_factory(build_engine(db_url))
    async with sf() as session:
        orphaned = await detect_orphaned_tasks(AGENT_ID, session)

    assert orphaned == []


async def test_requeue_orphaned_transitions_to_pending(db_url: str) -> None:
    """An in_progress task with remaining attempts is requeued as pending."""
    task_id = await _insert_task(db_url, status="in_progress", attempts=1, max_attempts=3)

    sf = build_session_factory(build_engine(db_url))
    async with sf() as session:
        orphaned = await detect_orphaned_tasks(AGENT_ID, session)
        await requeue_or_resume_orphaned(orphaned, session)

    assert await _task_status(db_url, task_id) == "pending"


async def test_requeue_orphaned_at_max_attempts_marks_failed(db_url: str) -> None:
    """An in_progress task at max_attempts is marked failed instead of requeued."""
    task_id = await _insert_task(db_url, status="in_progress", attempts=3, max_attempts=3)

    sf = build_session_factory(build_engine(db_url))
    async with sf() as session:
        orphaned = await detect_orphaned_tasks(AGENT_ID, session)
        await requeue_or_resume_orphaned(orphaned, session)

    assert await _task_status(db_url, task_id) == "failed"


async def test_requeue_orphaned_multiple_tasks(db_url: str) -> None:
    """Mixed orphans: one requeued, one failed."""
    retry_id = await _insert_task(db_url, status="in_progress", attempts=1, max_attempts=3)
    exhaust_id = await _insert_task(db_url, status="in_progress", attempts=3, max_attempts=3)

    sf = build_session_factory(build_engine(db_url))
    async with sf() as session:
        orphaned = await detect_orphaned_tasks(AGENT_ID, session)
        await requeue_or_resume_orphaned(orphaned, session)

    assert await _task_status(db_url, retry_id) == "pending"
    assert await _task_status(db_url, exhaust_id) == "failed"


async def test_pending_task_persists_without_agent(db_url: str) -> None:
    """A pending task remains pending in Postgres when no agent is running."""
    task_id = await _insert_task(db_url, status="pending", attempts=0)

    await asyncio.sleep(1.0)

    assert await _task_status(db_url, task_id) == "pending"


# ---------------------------------------------------------------------------
# Integration tests — real agent process
# ---------------------------------------------------------------------------


def test_agent_startup_requeues_orphaned_task(db_url: str, tmp_path: Path) -> None:
    """On restart, an in_progress task moves out of in_progress within one startup cycle.

    The agent calls detect_orphaned_tasks + requeue_or_resume_orphaned at startup,
    before the heartbeat loop begins.  This confirms that a task stuck in_progress
    at crash time is not lost.
    """
    task_id = asyncio.run(
        _insert_task(db_url, status="in_progress", attempts=1, max_attempts=3)
    )

    log_path = tmp_path / "agent_durability.log"
    log_file = log_path.open("wb")
    proc = subprocess.Popen(
        [sys.executable, "-m", "pigents", "agent"],
        env=_agent_proc_env(db_url),
        cwd=PROJECT_ROOT,
        stdout=subprocess.DEVNULL,
        stderr=log_file,
    )
    try:
        if not asyncio.run(_wait_for_heartbeat(db_url, timeout=90)):
            raise RuntimeError(
                f"Agent did not register a heartbeat within 90s. Log: {log_path}"
            )

        # After startup recovery the task must have been requeued: it either
        # left in_progress, or was re-claimed (attempts incremented) and is
        # legitimately in_progress again while the model runs.
        final = asyncio.run(
            _wait_for_orphan_recovery(db_url, task_id, inserted_attempts=1, timeout=15)
        )
        assert final is not None, (
            "Task remained in_progress after agent restart — orphan recovery did not run"
        )
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
        log_file.close()


def test_pending_task_processed_after_agent_restart(db_url: str, tmp_path: Path) -> None:
    """Pending tasks created while the agent is offline are processed on restart.

    Inserts a pending task with no agent running, then starts the agent and
    waits for the task to reach a terminal state.
    """
    task_id = asyncio.run(
        _insert_task(
            db_url,
            status="pending",
            attempts=0,
            max_attempts=3,
            payload={"description": "say hello"},
        )
    )

    log_path = tmp_path / "agent_pending.log"
    log_file = log_path.open("wb")
    proc = subprocess.Popen(
        [sys.executable, "-m", "pigents", "agent"],
        env=_agent_proc_env(db_url),
        cwd=PROJECT_ROOT,
        stdout=subprocess.DEVNULL,
        stderr=log_file,
    )
    try:
        final = asyncio.run(_wait_for_task_terminal(db_url, task_id, timeout=120))
        assert final is not None, (
            "Pending task was never processed within 120s after agent restart"
        )
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
        log_file.close()
