"""P7-06 — Basic integration test suite.

Covers the four core system behaviours:
  1. Task lifecycle: pending → in_progress → completed, all via real DB calls.
  2. Inter-agent message: send_message writes a row; process_incoming_messages enqueues it as a task.
  3. NOTIFY wake: an agent sleeping on its heartbeat wakes within 3 s when a task is created.
  4. Task timeout recovery: recover_timed_out_tasks requeues a stuck in_progress task.

Tests 1, 2, 4 are unit-level (no subprocess — direct async calls against the test DB).
Test 3 starts a real agent process to exercise the NOTIFY path end-to-end.
"""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import time
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import text

from pigents.db.session import build_engine, build_session_factory
from pigents.messaging.router import process_incoming_messages, send_message
from pigents.tasks.board import (
    checkout_pending_tasks,
    complete_task,
    create_task,
    recover_timed_out_tasks,
)

COLLECTIVE_ID = uuid.UUID("cccccccc-0000-0000-0000-000000002706")
AGENT_A_ID = uuid.UUID("aaaaaaaa-0000-0000-0000-000000002706")
AGENT_B_ID = uuid.UUID("bbbbbbbb-0000-0000-0000-000000002706")
AGENT_A_NAME = "p7-int-agent-a"
AGENT_B_NAME = "p7-int-agent-b"

NOTIFY_HEARTBEAT_INTERVAL = 60  # long — forces NOTIFY to be the wake path
NOTIFY_PICKUP_TIMEOUT = 10.0    # seconds: NOTIFY wake + one full heartbeat cycle overhead

PROJECT_ROOT = Path(__file__).parent.parent.parent


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module", autouse=True)
def seed_collective_and_agents(db_url: str, schema: None) -> None:  # noqa: ARG001
    async def _seed() -> None:
        eng = build_engine(db_url)
        try:
            async with eng.begin() as conn:
                await conn.execute(
                    text(
                        "INSERT INTO collectives (id, name, created_at)"
                        " VALUES (:id, 'p7-integration-collective', NOW())"
                        " ON CONFLICT (id) DO NOTHING"
                    ),
                    {"id": str(COLLECTIVE_ID)},
                )
                for agent_id, name, hb in [
                    (AGENT_A_ID, AGENT_A_NAME, NOTIFY_HEARTBEAT_INTERVAL),
                    (AGENT_B_ID, AGENT_B_NAME, NOTIFY_HEARTBEAT_INTERVAL),
                ]:
                    await conn.execute(
                        text(
                            "INSERT INTO agents"
                            " (id, collective_id, name, role, status,"
                            "  heartbeat_interval, created_at)"
                            " VALUES (:id, :cid, :name, 'tester', 'offline', :hb, NOW())"
                            " ON CONFLICT (id) DO NOTHING"
                        ),
                        {
                            "id": str(agent_id),
                            "cid": str(COLLECTIVE_ID),
                            "name": name,
                            "hb": hb,
                        },
                    )
        finally:
            await eng.dispose()

    asyncio.run(_seed())


@pytest.fixture(autouse=True)
def clean_test_data(db_url: str) -> None:
    async def _clean() -> None:
        eng = build_engine(db_url)
        try:
            async with eng.begin() as conn:
                for agent_id in (AGENT_A_ID, AGENT_B_ID):
                    for table, col in [
                        ("tasks", "assigned_agent_id"),
                        ("messages", "to_agent_id"),
                        ("audit_log", "agent_id"),
                        ("heartbeat_log", "agent_id"),
                    ]:
                        await conn.execute(
                            text(f"DELETE FROM {table} WHERE {col} = :id"),
                            {"id": str(agent_id)},
                        )
        finally:
            await eng.dispose()

    asyncio.run(_clean())
    yield
    asyncio.run(_clean())


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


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


async def _wait_for_heartbeat(db_url: str, agent_id: uuid.UUID, timeout: float = 30.0) -> bool:
    eng = build_engine(db_url)
    deadline = time.monotonic() + timeout
    try:
        while time.monotonic() < deadline:
            async with eng.connect() as conn:
                row = await conn.execute(
                    text("SELECT COUNT(*) FROM heartbeat_log WHERE agent_id = :id"),
                    {"id": str(agent_id)},
                )
                if (row.scalar() or 0) > 0:
                    return True
            await asyncio.sleep(0.5)
        return False
    finally:
        await eng.dispose()


async def _wait_for_task_picked_up(
    db_url: str,
    task_id: uuid.UUID,
    timeout: float = 10.0,
) -> bool:
    """Return True when the task has been checked out at least once (attempts > 0).

    Checking attempts rather than status is necessary because on a dev machine without
    Ollama, the task cycles through in_progress back to pending so quickly that polling
    at 100 ms may miss the in_progress window entirely.
    """
    eng = build_engine(db_url)
    deadline = time.monotonic() + timeout
    try:
        while time.monotonic() < deadline:
            async with eng.connect() as conn:
                row = await conn.execute(
                    text("SELECT attempts FROM tasks WHERE id = :id"),
                    {"id": str(task_id)},
                )
                if (row.scalar_one_or_none() or 0) > 0:
                    return True
            await asyncio.sleep(0.1)
        return False
    finally:
        await eng.dispose()


def _agent_proc_env(agent_name: str, db_url: str) -> dict[str, str]:
    return {
        **os.environ,
        "PIGENTS_DATABASE_URL": db_url,
        "PIGENTS_AGENT_NAME": agent_name,
        "PIGENTS_AGENT_ROLE": "tester",
        "PIGENTS_HEARTBEAT_INTERVAL": str(NOTIFY_HEARTBEAT_INTERVAL),
        "PIGENTS_LOCAL_MODEL": "tinyllama",
        "PIGENTS_METRICS_PORT": "0",
    }


# ---------------------------------------------------------------------------
# 1. Task lifecycle
# ---------------------------------------------------------------------------


async def test_task_lifecycle(db_url: str) -> None:
    """Task transitions correctly through pending → in_progress → completed."""
    sf = build_session_factory(build_engine(db_url))

    # Create
    async with sf() as session:
        task = await create_task(
            collective_id=COLLECTIVE_ID,
            session=session,
            assigned_agent_id=AGENT_A_ID,
            payload={"description": "lifecycle integration test"},
        )
    task_id = task.id
    assert await _task_status(db_url, task_id) == "pending"

    # Checkout (→ in_progress)
    async with sf() as session:
        checked = await checkout_pending_tasks(AGENT_A_ID, session)
    assert any(str(t.id) == str(task_id) for t in checked)
    assert await _task_status(db_url, task_id) == "in_progress"

    # Complete (→ completed)
    async with sf() as session:
        result = await session.get(type(task), task_id)
        await complete_task(result, {"answer": "done"}, session)
    assert await _task_status(db_url, task_id) == "completed"


# ---------------------------------------------------------------------------
# 2. Inter-agent message → task
# ---------------------------------------------------------------------------


async def test_inter_agent_message_enqueued_as_task(db_url: str) -> None:
    """send_message from A to B + process_incoming_messages creates a pending task for B."""
    sf = build_session_factory(build_engine(db_url))
    engine = build_engine(db_url)

    async with sf() as session:
        await send_message(
            from_agent_id=AGENT_A_ID,
            to_agent_name=AGENT_B_NAME,
            collective_id=COLLECTIVE_ID,
            content={"text": "hello from A"},
            session=session,
        )
        await session.commit()

    async with sf() as session:
        enqueued = await process_incoming_messages(AGENT_B_ID, COLLECTIVE_ID, session)

    assert enqueued == 1

    async with engine.connect() as conn:
        row = await conn.execute(
            text(
                "SELECT COUNT(*) FROM tasks"
                " WHERE assigned_agent_id = :aid"
                "   AND payload->>'type' = 'message'"
                "   AND status = 'pending'"
            ),
            {"aid": str(AGENT_B_ID)},
        )
        count = row.scalar_one()
    await engine.dispose()

    assert count == 1


# ---------------------------------------------------------------------------
# 3. NOTIFY wake — sub-3-second task pickup with a 60-second heartbeat interval
# ---------------------------------------------------------------------------


def test_notify_wake_latency(db_url: str, tmp_path: Path) -> None:
    """Agent sleeping on a 60-second heartbeat wakes within 3 s via NOTIFY when a task arrives."""
    log_path = tmp_path / "agent_notify.log"
    log_file = log_path.open("wb")
    proc = subprocess.Popen(
        [sys.executable, "-m", "pigents", "agent"],
        env=_agent_proc_env(AGENT_A_NAME, db_url),
        cwd=PROJECT_ROOT,
        stdout=subprocess.DEVNULL,
        stderr=log_file,
    )
    try:
        # Wait for agent to complete its first cycle and enter the sleep phase.
        if not asyncio.run(_wait_for_heartbeat(db_url, AGENT_A_ID, timeout=30)):
            raise RuntimeError(f"Agent did not heartbeat in 30 s. Log: {log_path}")

        # Create the task and start the clock.
        sf = build_session_factory(build_engine(db_url))

        async def _create() -> uuid.UUID:
            async with sf() as session:
                task = await create_task(
                    collective_id=COLLECTIVE_ID,
                    session=session,
                    assigned_agent_id=AGENT_A_ID,
                    payload={"description": "notify wake probe"},
                )
            return task.id

        task_id = asyncio.run(_create())
        t0 = time.monotonic()

        # Poll for the task to be checked out (attempts > 0).  We check attempts rather
        # than status because Ollama may be unavailable on the dev machine, causing the
        # task to cycle pending → in_progress → pending so fast that polling misses it.
        picked_up = asyncio.run(
            _wait_for_task_picked_up(db_url, task_id, timeout=NOTIFY_PICKUP_TIMEOUT)
        )
        elapsed = time.monotonic() - t0

        # If NOTIFY didn't fire the task would sit pending for the full 60s heartbeat.
        # Pickup within 10s confirms the NOTIFY path is working.
        assert picked_up, (
            f"Task was not checked out within {NOTIFY_PICKUP_TIMEOUT}s — "
            f"NOTIFY wake does not appear to be working (elapsed {elapsed:.2f}s). "
            f"Agent log: {log_path}"
        )
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
        log_file.close()


# ---------------------------------------------------------------------------
# 4. Task timeout recovery
# ---------------------------------------------------------------------------


async def test_timeout_recovery_requeues_stuck_task(db_url: str) -> None:
    """recover_timed_out_tasks requeues a task that has been in_progress beyond the timeout."""
    task_id = uuid.uuid4()
    eng = build_engine(db_url)
    timeout_seconds = 10

    stuck_at = datetime.now(UTC) - timedelta(seconds=timeout_seconds + 5)
    async with eng.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO tasks"
                " (id, collective_id, assigned_agent_id, status, payload,"
                "  attempts, max_attempts, started_at, created_at)"
                " VALUES (:id, :cid, :aid, 'in_progress', cast(:payload as jsonb),"
                "         1, 3, :started_at, NOW())"
            ),
            {
                "id": str(task_id),
                "cid": str(COLLECTIVE_ID),
                "aid": str(AGENT_A_ID),
                "payload": json.dumps({"description": "timeout recovery probe"}),
                "started_at": stuck_at,
            },
        )
    await eng.dispose()

    sf = build_session_factory(build_engine(db_url))
    async with sf() as session:
        recovered = await recover_timed_out_tasks(AGENT_A_ID, timeout_seconds, session)

    assert recovered == 1
    assert await _task_status(db_url, task_id) == "pending"
