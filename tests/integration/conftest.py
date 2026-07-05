"""Database fixtures for the integration suite (``tests/integration/``).

Prerequisites
-------------
- PostgreSQL running with a ``pigents_test`` database already created
  (``docker compose -f docker-compose.test.yml up -d`` or ``createdb pigents_test``).
- Set ``PIGENTS_TEST_DATABASE_URL`` to override the default connection string.
- Ollama with ``tinyllama`` is needed only when tests process LLM tasks.
  Harness startup only requires heartbeat registration — no Ollama calls are
  made if no tasks are seeded.

The ``schema`` fixture runs ``alembic upgrade head`` automatically, so the
test DB schema is always up to date at the start of the session.
"""
from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import time
import uuid
from collections.abc import Generator
from pathlib import Path

import pytest
from sqlalchemy import text

from pigents.db.session import build_engine

PROJECT_ROOT = Path(__file__).parent.parent.parent

# Fixed IDs so test files can reference agents without magic strings.
TEST_COLLECTIVE_ID = uuid.UUID("cccccccc-0000-0000-0000-000000000001")
AGENT_A_ID = uuid.UUID("aaaaaaaa-0000-0000-0000-000000000001")
AGENT_B_ID = uuid.UUID("aaaaaaaa-0000-0000-0000-000000000002")
AGENT_A_NAME = "test-agent-a"
AGENT_B_NAME = "test-agent-b"

# Dedicated agent for P2-10-E (offline durability) — separate ID avoids competing
# with the session-scoped two_agent_processes fixture that owns AGENT_B_ID.
AGENT_OFFLINE_ID = uuid.UUID("aaaaaaaa-0000-0000-0000-000000000003")
AGENT_OFFLINE_NAME = "test-agent-offline"

# Keep heartbeat short so test startup stays fast.
TEST_HEARTBEAT_INTERVAL = 5  # seconds
_HB_WAIT_TIMEOUT = 90.0  # max seconds to wait for first heartbeat (slow under full-suite load)

# Matches the Postgres started by docker-compose.test.yml. Override with
# PIGENTS_TEST_DATABASE_URL to point anywhere else.
_DEFAULT_DB_URL = "postgresql+asyncpg://pigents:pigents@localhost:5433/pigents_test"


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _run(coro):  # type: ignore[no-untyped-def]
    """Run an async coroutine from synchronous fixture code."""
    return asyncio.run(coro)


def _apply_migrations(db_url: str) -> None:
    result = subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        env={**os.environ, "DATABASE_URL": db_url},
        cwd=PROJECT_ROOT,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        raise RuntimeError(
            f"alembic upgrade head failed (exit {result.returncode}):\n{result.stderr}"
        )


async def _seed(db_url: str) -> None:
    """Insert test collective and two agents (idempotent)."""
    engine = build_engine(db_url)
    try:
        async with engine.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO collectives (id, name, created_at)"
                    " VALUES (:id, :name, NOW())"
                    " ON CONFLICT (id) DO NOTHING"
                ),
                {"id": str(TEST_COLLECTIVE_ID), "name": "test-collective"},
            )
            for agent_id, name in (
                (AGENT_A_ID, AGENT_A_NAME),
                (AGENT_B_ID, AGENT_B_NAME),
            ):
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
                        "cid": str(TEST_COLLECTIVE_ID),
                        "name": name,
                        "hb": TEST_HEARTBEAT_INTERVAL,
                    },
                )
    finally:
        await engine.dispose()


async def _wait_for_heartbeat(
    db_url: str, agent_id: uuid.UUID, timeout: float
) -> bool:
    """Poll heartbeat_log until the agent has at least one entry or timeout."""
    engine = build_engine(db_url)
    deadline = time.monotonic() + timeout
    try:
        while time.monotonic() < deadline:
            async with engine.connect() as conn:
                row = await conn.execute(
                    text("SELECT COUNT(*) FROM heartbeat_log WHERE agent_id = :id"),
                    {"id": str(agent_id)},
                )
                if (row.scalar() or 0) > 0:
                    return True
            await asyncio.sleep(0.5)
        return False
    finally:
        await engine.dispose()


async def _clear_transient_rows(db_url: str) -> None:
    """Delete all transient rows, keeping collectives and agents."""
    engine = build_engine(db_url)
    try:
        async with engine.begin() as conn:
            for table in (
                "audit_log",
                "heartbeat_log",
                "agent_memory",
                "messages",
                "schedules",
                "tasks",
            ):
                await conn.execute(text(f"DELETE FROM {table}"))
    finally:
        await engine.dispose()


async def _seed_extra_agent(db_url: str, agent_id: uuid.UUID, name: str) -> None:
    """Seed one additional agent into the test collective (idempotent)."""
    engine = build_engine(db_url)
    try:
        async with engine.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO collectives (id, name, created_at)"
                    " VALUES (:id, :name, NOW())"
                    " ON CONFLICT (id) DO NOTHING"
                ),
                {"id": str(TEST_COLLECTIVE_ID), "name": "test-collective"},
            )
            await conn.execute(
                text(
                    "INSERT INTO agents"
                    " (id, collective_id, name, role, status, heartbeat_interval, created_at)"
                    " VALUES (:id, :cid, :name, 'tester', 'offline', :hb, NOW())"
                    " ON CONFLICT (id) DO NOTHING"
                ),
                {
                    "id": str(agent_id),
                    "cid": str(TEST_COLLECTIVE_ID),
                    "name": name,
                    "hb": TEST_HEARTBEAT_INTERVAL,
                },
            )
    finally:
        await engine.dispose()


async def _clear_agent_heartbeats(db_url: str, agent_id: uuid.UUID) -> None:
    """Delete heartbeat_log rows for one agent so _wait_for_heartbeat sees only fresh entries."""
    engine = build_engine(db_url)
    try:
        async with engine.begin() as conn:
            await conn.execute(
                text("DELETE FROM heartbeat_log WHERE agent_id = :id"),
                {"id": str(agent_id)},
            )
    finally:
        await engine.dispose()


def agent_env(name: str, db_url: str) -> dict[str, str]:
    """Environment for a spawned agent subprocess (`python -m pigents agent`).

    The agent self-registers by PIGENTS_AGENT_NAME, adopting the pre-seeded
    row's fixed UUID. Metrics are disabled so parallel agents never contend
    for the port.
    """
    return {
        **os.environ,
        "PIGENTS_DATABASE_URL": db_url,
        "PIGENTS_AGENT_NAME": name,
        "PIGENTS_AGENT_ROLE": "tester",
        "PIGENTS_HEARTBEAT_INTERVAL": str(TEST_HEARTBEAT_INTERVAL),
        "PIGENTS_LOCAL_MODEL": "tinyllama",
        "PIGENTS_METRICS_PORT": "0",
    }


def _stop(*procs: subprocess.Popen) -> None:  # type: ignore[type-arg]
    for p in procs:
        if p.poll() is None:
            p.terminate()
    for p in procs:
        try:
            p.wait(timeout=10)
        except subprocess.TimeoutExpired:
            p.kill()
            p.wait()


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(scope="session")
def db_url() -> str:
    return os.environ.get(
        "PIGENTS_TEST_DATABASE_URL",
        os.environ.get("PIGENTS_TEST_DB_URL", _DEFAULT_DB_URL),
    )


@pytest.fixture(scope="session", autouse=True)
def schema(db_url: str) -> None:
    """Ensure the test DB schema is up to date before any test runs."""
    _apply_migrations(db_url)


@pytest.fixture(scope="session")
def seeded_agents(db_url: str, schema: None) -> None:  # noqa: ARG001
    """Insert test collective and two agents (idempotent via ON CONFLICT DO NOTHING)."""
    _run(_seed(db_url))


@pytest.fixture(scope="session")
def two_agent_processes(
    db_url: str,
    seeded_agents: None,
    tmp_path_factory: pytest.TempPathFactory,
) -> Generator[tuple[subprocess.Popen, subprocess.Popen], None, None]:  # type: ignore[type-arg]
    """Start agent A and B, block until each has registered a heartbeat, then yield.

    Yields:
        ``(proc_a, proc_b)`` — Popen handles for agent A and agent B.

    Raises:
        RuntimeError: if either agent fails to heartbeat within ``_HB_WAIT_TIMEOUT``
                      seconds. Agent stderr is written to the session temp directory.
    """
    tmp = tmp_path_factory.mktemp("agents")

    log_a = (tmp / "agent_a.log").open("wb")
    log_b = (tmp / "agent_b.log").open("wb")

    proc_a = subprocess.Popen(
        [sys.executable, "-m", "pigents", "agent"],
        env=agent_env(AGENT_A_NAME, db_url),
        cwd=PROJECT_ROOT,
        stdout=subprocess.DEVNULL,
        stderr=log_a,
    )
    proc_b = subprocess.Popen(
        [sys.executable, "-m", "pigents", "agent"],
        env=agent_env(AGENT_B_NAME, db_url),
        cwd=PROJECT_ROOT,
        stdout=subprocess.DEVNULL,
        stderr=log_b,
    )

    try:
        for agent_id, name, log_path in (
            (AGENT_A_ID, AGENT_A_NAME, tmp / "agent_a.log"),
            (AGENT_B_ID, AGENT_B_NAME, tmp / "agent_b.log"),
        ):
            if not _run(_wait_for_heartbeat(db_url, agent_id, _HB_WAIT_TIMEOUT)):
                raise RuntimeError(
                    f"{name} ({agent_id}) did not register a heartbeat within "
                    f"{_HB_WAIT_TIMEOUT}s. Agent stderr: {log_path}"
                )

        yield proc_a, proc_b
    finally:
        _stop(proc_a, proc_b)
        log_a.close()
        log_b.close()


@pytest.fixture()
def offline_agent_setup(
    db_url: str,
    schema: None,  # noqa: ARG001 — ensures migrations ran before we start the process
    tmp_path: Path,
) -> Generator[tuple[Path, uuid.UUID], None, None]:
    """Seed the offline test agent, start it until its first heartbeat, then stop it.

    Designed for P2-10-E (offline durability).  Uses a dedicated agent ID
    (AGENT_OFFLINE_ID) so it never competes with the session-scoped
    ``two_agent_processes`` fixture that owns AGENT_A_ID / AGENT_B_ID.

    Yields:
        ``(env, AGENT_OFFLINE_ID)`` — the test restarts the agent with ``env``
        to verify durability behaviour.
    """
    _run(_seed_extra_agent(db_url, AGENT_OFFLINE_ID, AGENT_OFFLINE_NAME))
    # Wipe stale heartbeat rows so _wait_for_heartbeat only sees entries from this run.
    _run(_clear_agent_heartbeats(db_url, AGENT_OFFLINE_ID))

    env = agent_env(AGENT_OFFLINE_NAME, db_url)

    log_file = (tmp_path / "agent_offline_start.log").open("wb")
    proc = subprocess.Popen(
        [sys.executable, "-m", "pigents", "agent"],
        env=env,
        cwd=PROJECT_ROOT,
        stdout=subprocess.DEVNULL,
        stderr=log_file,
    )
    try:
        if not _run(_wait_for_heartbeat(db_url, AGENT_OFFLINE_ID, _HB_WAIT_TIMEOUT)):
            raise RuntimeError(
                f"{AGENT_OFFLINE_NAME} ({AGENT_OFFLINE_ID}) did not register a heartbeat "
                f"within {_HB_WAIT_TIMEOUT}s. "
                f"Agent stderr: {tmp_path / 'agent_offline_start.log'}"
            )
    finally:
        _stop(proc)
        log_file.close()

    yield env, AGENT_OFFLINE_ID


@pytest.fixture()
def reset_db(db_url: str) -> Generator[None, None, None]:
    """Clear transient rows before and after each test.

    Clears: tasks, messages, heartbeat_log, audit_log, agent_memory.
    Keeps: collectives, agents.

    Apply per-module with::

        pytestmark = pytest.mark.usefixtures("reset_db")

    or per-test by including ``reset_db`` in the test's parameter list.
    """
    _run(_clear_transient_rows(db_url))
    yield
    _run(_clear_transient_rows(db_url))
