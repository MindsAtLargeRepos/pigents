"""Phase 2 multi-agent integration tests.

P2-10-A  Harness smoke test: both agents start and register heartbeats.
P2-10-B  Delegation scenario.
P2-10-C  NOTIFY wake timing assertion.
P2-10-D  Agent B executes and writes result.
P2-10-E  Offline durability.
"""
from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import time
import uuid

import pytest
from sqlalchemy import text

from pigents.db.session import build_engine
from tests.integration.conftest import (
    AGENT_A_ID,
    AGENT_A_NAME,
    AGENT_B_ID,
    AGENT_B_NAME,
    PROJECT_ROOT,
    TEST_COLLECTIVE_ID,
    TEST_HEARTBEAT_INTERVAL,
)

# ---------------------------------------------------------------------------
# Helpers shared across test classes
# ---------------------------------------------------------------------------


async def _heartbeat_count(db_url: str, agent_id: uuid.UUID) -> int:
    engine = build_engine(db_url)
    try:
        async with engine.connect() as conn:
            row = await conn.execute(
                text("SELECT COUNT(*) FROM heartbeat_log WHERE agent_id = :id"),
                {"id": str(agent_id)},
            )
            return int(row.scalar() or 0)
    finally:
        await engine.dispose()


async def _wait_until_idle(engine, agent_id: uuid.UUID, timeout: float = 90.0) -> None:
    """Block until the agent's status is 'online' (not busy generating).

    Timing-sensitive tests must start from an idle agent — a leftover generation
    from an earlier test otherwise delays pickup and fails the wrong assertion.
    """
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        async with engine.connect() as conn:
            row = await conn.execute(
                text("SELECT status FROM agents WHERE id = :id"),
                {"id": str(agent_id)},
            )
            if row.scalar() == "online":
                return
        await asyncio.sleep(0.5)
    pytest.fail(f"Agent {agent_id} never returned to 'online' within {timeout}s")


# ---------------------------------------------------------------------------
# P2-10-A: harness smoke tests
# ---------------------------------------------------------------------------


class TestHarnessInfrastructure:
    """P2-10-A: verify that the test harness starts both agents correctly."""

    def test_agent_a_process_running(self, two_agent_processes):
        proc_a, _ = two_agent_processes
        assert proc_a.poll() is None, f"{AGENT_A_NAME} process has unexpectedly exited"

    def test_agent_b_process_running(self, two_agent_processes):
        _, proc_b = two_agent_processes
        assert proc_b.poll() is None, f"{AGENT_B_NAME} process has unexpectedly exited"

    async def test_agent_a_heartbeat_registered(self, two_agent_processes, db_url):
        count = await _heartbeat_count(db_url, AGENT_A_ID)
        assert count > 0, f"No heartbeats found for {AGENT_A_NAME} ({AGENT_A_ID})"

    async def test_agent_b_heartbeat_registered(self, two_agent_processes, db_url):
        count = await _heartbeat_count(db_url, AGENT_B_ID)
        assert count > 0, f"No heartbeats found for {AGENT_B_NAME} ({AGENT_B_ID})"

    async def test_reset_db_clears_tasks(self, two_agent_processes, db_url, reset_db):
        """Verify reset_db deletes task rows inserted during the test."""
        engine = build_engine(db_url)
        from tests.integration.conftest import TEST_COLLECTIVE_ID

        try:
            async with engine.begin() as conn:
                await conn.execute(
                    text(
                        "INSERT INTO tasks"
                        " (id, collective_id, status, payload, created_at)"
                        " VALUES (:id, :cid, 'pending', '{}', NOW())"
                    ),
                    {"id": str(uuid.uuid4()), "cid": str(TEST_COLLECTIVE_ID)},
                )
            async with engine.connect() as conn:
                row = await conn.execute(text("SELECT COUNT(*) FROM tasks"))
                assert (row.scalar() or 0) >= 1, "Inserted task should be visible"
        finally:
            await engine.dispose()
        # reset_db post-yield will delete the row; verified implicitly by the
        # next test seeing an empty tasks table.


# ---------------------------------------------------------------------------
# P2-10-B: delegation scenario
# ---------------------------------------------------------------------------

_DELEGATION_TIMEOUT = 120.0  # seconds; includes a real tinyllama inference, which can
# take minutes on a loaded RPi — generous so full-suite load doesn't flake it
_NOTIFY_WAKE_TIMEOUT = 3.0  # seconds; NOTIFY should wake B well before its heartbeat fires


class TestDelegationScenario:
    @pytest.mark.ollama
    async def test_agent_a_creates_task_for_b(self, two_agent_processes, db_url, reset_db):
        """P2-10-B: a task with spawn_tasks in its payload causes A to delegate to B.

        Seeds agent A with a task whose payload contains a spawn_tasks directive.
        After A's graph runs write_result (completing A's task) then spawn_subtasks,
        a child task must appear in Postgres assigned to agent B with a non-blocked
        status — confirming the task was created as 'pending', not 'blocked'.
        """
        engine = build_engine(db_url)
        task_a_id = uuid.uuid4()

        try:
            # 1. Insert a pending task for A containing a spawn_tasks directive for B.
            #    The graph's load_context node reads payload["spawn_tasks"] and passes
            #    it to spawn_subtasks, which calls create_task_for_agent for each entry.
            async with engine.begin() as conn:
                await conn.execute(
                    text(
                        "INSERT INTO tasks"
                        " (id, collective_id, assigned_agent_id, status, payload, created_at)"
                        " VALUES (:id, :cid, :aid, 'pending', cast(:payload as jsonb), NOW())"
                    ),
                    {
                        "id": str(task_a_id),
                        "cid": str(TEST_COLLECTIVE_ID),
                        "aid": str(AGENT_A_ID),
                        "payload": json.dumps({
                            "description": "Delegate a subtask to test-agent-b.",
                            "spawn_tasks": [
                                {
                                    "for_agent": AGENT_B_NAME,
                                    "payload": {"description": "Delegated work from agent A."},
                                }
                            ],
                        }),
                    },
                )
                # Wake A immediately via NOTIFY rather than waiting for its heartbeat timer.
                await conn.execute(
                    text(f"SELECT pg_notify('pigents_agent_{AGENT_A_ID}', '')")
                )

            # 2. Poll until A's task is 'completed'. spawn_subtasks runs after write_result,
            #    so a completed parent guarantees the child task has been created.
            deadline = time.monotonic() + _DELEGATION_TIMEOUT
            a_completed = False
            while time.monotonic() < deadline:
                async with engine.connect() as conn:
                    row = await conn.execute(
                        text("SELECT status FROM tasks WHERE id = :id"),
                        {"id": str(task_a_id)},
                    )
                    if row.scalar() == "completed":
                        a_completed = True
                        break
                await asyncio.sleep(0.5)

            assert a_completed, (
                f"Agent A's task {task_a_id} did not reach 'completed' within "
                f"{_DELEGATION_TIMEOUT}s. Ensure Ollama is running (tinyllama) and "
                "the agent process is healthy."
            )

            # 3. Query for the child task created by A's spawn_subtasks node.
            async with engine.connect() as conn:
                row = await conn.execute(
                    text(
                        "SELECT id, assigned_agent_id, status"
                        " FROM tasks"
                        " WHERE parent_task_id = :parent_id"
                    ),
                    {"parent_id": str(task_a_id)},
                )
                delegated = row.fetchone()

        finally:
            await engine.dispose()

        assert delegated is not None, (
            f"No child task found with parent_task_id={task_a_id}. "
            "spawn_subtasks did not create a task for B."
        )

        delegated_agent_id = uuid.UUID(str(delegated[1]))
        delegated_status = delegated[2]

        assert delegated_agent_id == AGENT_B_ID, (
            f"Delegated task assigned to {delegated_agent_id}, "
            f"expected {AGENT_B_ID} ({AGENT_B_NAME!r})."
        )
        # 'pending', 'in_progress', or 'completed' all confirm the task was created
        # as pending (not blocked). 'blocked' would mean the parent was not yet
        # committed when spawn_subtasks ran — a sequencing bug.
        assert delegated_status != "blocked", (
            f"Delegated task has status={delegated_status!r}. "
            "Expected 'pending' (or a later active status). "
            "A 'blocked' status means spawn_subtasks ran before write_result committed."
        )


# ---------------------------------------------------------------------------
# P2-10-C: NOTIFY wake timing (stub)
# ---------------------------------------------------------------------------


class TestNotifyWakeTiming:
    async def test_b_picks_up_task_within_3s(self, two_agent_processes, db_url, reset_db):
        """P2-10-C: B must transition a directly-assigned task within 3s of NOTIFY.

        Seeds a pending task assigned to B, commits, then sends NOTIFY on B's channel
        in a second transaction and records t0 at that commit.  Polls until B moves the
        task to in_progress/completed/failed, then asserts elapsed < _NOTIFY_WAKE_TIMEOUT.

        The test heartbeat interval is 5s (TEST_HEARTBEAT_INTERVAL).  A sub-3s pickup
        can only happen via the NOTIFY listener — pure polling would take up to 5s.
        """
        engine = build_engine(db_url)
        task_id = uuid.uuid4()

        try:
            # 0. Wait until B is idle. The wake-latency assertion below is only
            #    meaningful when B is parked in _sleep_until_wake — if B is still
            #    generating for a task from an earlier test, pickup is delayed by
            #    that generation, not by the NOTIFY path under test.
            await _wait_until_idle(engine, AGENT_B_ID)

            # 1. Insert the task in one transaction so it is visible before the NOTIFY.
            async with engine.begin() as conn:
                await conn.execute(
                    text(
                        "INSERT INTO tasks"
                        " (id, collective_id, assigned_agent_id, status, payload, created_at)"
                        " VALUES (:id, :cid, :aid, 'pending', cast(:payload as jsonb), NOW())"
                    ),
                    {
                        "id": str(task_id),
                        "cid": str(TEST_COLLECTIVE_ID),
                        "aid": str(AGENT_B_ID),
                        "payload": json.dumps({"description": "NOTIFY timing probe task."}),
                    },
                )

            # 2. Send NOTIFY in a separate transaction; record t0 at commit so the
            #    clock starts the moment B can both see the row and receive the signal.
            async with engine.begin() as conn:
                await conn.execute(
                    text(f"SELECT pg_notify('pigents_agent_{AGENT_B_ID}', '')")
                )
            t0 = time.monotonic()

            # 3. Poll until B transitions the task out of 'pending'.  Use a wide outer
            #    deadline to surface a clear failure message; the real assertion is on
            #    elapsed time, not on whether the task was picked up at all.
            outer_deadline = t0 + 10.0
            elapsed: float | None = None
            while time.monotonic() < outer_deadline:
                async with engine.connect() as conn:
                    row = await conn.execute(
                        text("SELECT status FROM tasks WHERE id = :id"),
                        {"id": str(task_id)},
                    )
                    status = row.scalar()
                if status in ("in_progress", "completed", "failed"):
                    elapsed = time.monotonic() - t0
                    break
                await asyncio.sleep(0.1)

        finally:
            await engine.dispose()

        assert elapsed is not None, (
            f"Agent B did not pick up task {task_id} within 10s after NOTIFY. "
            "Check that the NOTIFY listener is running and the agent process is healthy."
        )
        assert elapsed < _NOTIFY_WAKE_TIMEOUT, (
            f"Agent B took {elapsed:.2f}s to pick up the task — "
            f"expected < {_NOTIFY_WAKE_TIMEOUT}s. "
            "This suggests B is waking via the heartbeat timer rather than NOTIFY. "
            f"Test heartbeat interval is {5}s; a sub-3s pickup requires NOTIFY."
        )


# ---------------------------------------------------------------------------
# P2-10-D: agent B executes and writes result
# ---------------------------------------------------------------------------

_COMPLETION_TIMEOUT = 120.0  # seconds; 5s heartbeat + a real Ollama inference under load


class TestAgentBExecution:
    @pytest.mark.ollama
    async def test_b_completes_task_with_result(self, two_agent_processes, db_url, reset_db):
        """P2-10-D: B transitions pending→in_progress→completed and writes a non-empty result.

        Seeds a task directly for agent B (no delegation from A), wakes B via NOTIFY,
        then asserts the task reaches 'completed' with a non-empty result.output string.
        """
        engine = build_engine(db_url)
        task_id = uuid.uuid4()

        try:
            # The 30s completion budget assumes B starts idle — wait out any
            # leftover generation from the previous test first.
            await _wait_until_idle(engine, AGENT_B_ID)

            async with engine.begin() as conn:
                await conn.execute(
                    text(
                        "INSERT INTO tasks"
                        " (id, collective_id, assigned_agent_id, status, payload, created_at)"
                        " VALUES (:id, :cid, :aid, 'pending', cast(:payload as jsonb), NOW())"
                    ),
                    {
                        "id": str(task_id),
                        "cid": str(TEST_COLLECTIVE_ID),
                        "aid": str(AGENT_B_ID),
                        "payload": json.dumps({"description": "What is 2 + 2?"}),
                    },
                )

            # Wake B immediately rather than waiting for its heartbeat timer.
            async with engine.begin() as conn:
                await conn.execute(
                    text(f"SELECT pg_notify('pigents_agent_{AGENT_B_ID}', '')")
                )

            # Poll until B completes (or fails) the task.
            deadline = time.monotonic() + _COMPLETION_TIMEOUT
            final_status = None
            result_data = None
            while time.monotonic() < deadline:
                async with engine.connect() as conn:
                    row = await conn.execute(
                        text("SELECT status, result FROM tasks WHERE id = :id"),
                        {"id": str(task_id)},
                    )
                    record = row.fetchone()
                    if record and record[0] in ("completed", "failed"):
                        final_status = record[0]
                        result_data = record[1]
                        break
                await asyncio.sleep(0.5)
        finally:
            await engine.dispose()

        assert final_status == "completed", (
            f"Task {task_id} reached status {final_status!r} instead of 'completed'. "
            "Ensure Ollama is running (tinyllama) and the agent process is healthy."
        )
        assert result_data is not None, f"Task {task_id} has no result data."
        output = result_data.get("output") if isinstance(result_data, dict) else str(result_data)
        assert output, (
            f"Task {task_id} completed but result['output'] is empty: {result_data!r}"
        )


# ---------------------------------------------------------------------------
# P2-10-E: offline durability
# ---------------------------------------------------------------------------

# Seconds to poll while B is offline — long enough to be meaningful (> 1 heartbeat).
_DURABILITY_WAIT = 1.5 * TEST_HEARTBEAT_INTERVAL  # 7.5 s with TEST_HEARTBEAT_INTERVAL=5
# Time to wait after restarting B before sending NOTIFY (lets the process connect to Postgres).
_RESTART_SETTLE = 2.0
# Timeout for B to complete the task after restart.
_RESTART_COMPLETION_TIMEOUT = 120.0


class TestOfflineDurability:
    @pytest.mark.ollama
    async def test_task_survives_b_restart(
        self, offline_agent_setup, db_url, reset_db, tmp_path
    ):
        """P2-10-E: a pending task assigned to an offline agent is not lost or auto-failed.

        Flow:
        1. ``offline_agent_setup`` has already proved the agent can start (heartbeat
           confirmed) and then stopped it — the agent is now offline.
        2. Seed a pending task for the offline agent.
        3. Poll for ``_DURABILITY_WAIT`` seconds and assert the task stays 'pending'
           throughout — no background job should auto-fail or steal it.
        4. Restart the agent, send NOTIFY.
        5. Assert the task reaches 'completed' within ``_RESTART_COMPLETION_TIMEOUT``.

        Uses AGENT_OFFLINE_ID rather than AGENT_B_ID to avoid competing with the
        session-scoped ``two_agent_processes`` fixture.
        """
        env, agent_id = offline_agent_setup
        engine = build_engine(db_url)
        task_id = uuid.uuid4()

        try:
            # 1. Seed a pending task while the agent is offline.
            async with engine.begin() as conn:
                await conn.execute(
                    text(
                        "INSERT INTO tasks"
                        " (id, collective_id, assigned_agent_id, status, payload, created_at)"
                        " VALUES (:id, :cid, :aid, 'pending', cast(:payload as jsonb), NOW())"
                    ),
                    {
                        "id": str(task_id),
                        "cid": str(TEST_COLLECTIVE_ID),
                        "aid": str(agent_id),
                        "payload": json.dumps({"description": "Offline durability probe."}),
                    },
                )

            # 2. Assert the task stays 'pending' for the full durability window.
            poll_end = time.monotonic() + _DURABILITY_WAIT
            while time.monotonic() < poll_end:
                async with engine.connect() as conn:
                    row = await conn.execute(
                        text("SELECT status FROM tasks WHERE id = :id"),
                        {"id": str(task_id)},
                    )
                    current = row.scalar()
                assert current == "pending", (
                    f"Task {task_id} changed to {current!r} while the agent was offline. "
                    "Tasks must stay 'pending' until a live agent picks them up."
                )
                await asyncio.sleep(0.5)

            # 3. Restart the agent.
            log_path = tmp_path / "agent_offline_restart.log"
            log_file = log_path.open("wb")
            proc = subprocess.Popen(
                [sys.executable, "-m", "pigents", "agent"],
                env=env,
                cwd=PROJECT_ROOT,
                stdout=subprocess.DEVNULL,
                stderr=log_file,
            )
            try:
                # Give the process time to connect before NOTIFY.
                await asyncio.sleep(_RESTART_SETTLE)

                async with engine.begin() as conn:
                    await conn.execute(
                        text(f"SELECT pg_notify('pigents_agent_{agent_id}', '')")
                    )

                # 4. Poll until the agent completes (or fails) the task.
                deadline = time.monotonic() + _RESTART_COMPLETION_TIMEOUT
                final_status = None
                result_data = None
                while time.monotonic() < deadline:
                    async with engine.connect() as conn:
                        row = await conn.execute(
                            text("SELECT status, result FROM tasks WHERE id = :id"),
                            {"id": str(task_id)},
                        )
                        record = row.fetchone()
                        if record and record[0] in ("completed", "failed"):
                            final_status = record[0]
                            result_data = record[1]
                            break
                    await asyncio.sleep(0.5)
            finally:
                proc.terminate()
                try:
                    proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
                log_file.close()

        finally:
            await engine.dispose()

        assert final_status == "completed", (
            f"Task {task_id} reached {final_status!r} instead of 'completed' within "
            f"{_RESTART_COMPLETION_TIMEOUT}s of the agent restarting. "
            f"Agent restart log: {log_path}"
        )
        output = result_data.get("output") if isinstance(result_data, dict) else str(result_data)
        assert output, (
            f"Task {task_id} completed but result['output'] is empty: {result_data!r}"
        )
