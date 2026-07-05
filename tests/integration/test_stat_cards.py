"""P10-12 — GET /api/stats/{metric} returns the correct count as an integer HTML fragment."""
from __future__ import annotations

import asyncio
import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool
from starlette.testclient import TestClient

from pigents.db.session import _parse_dsn, build_engine

COLLECTIVE_ID = uuid.UUID("cccccccc-0000-0000-0000-000000030001")
AGENT_ID = uuid.UUID("aaaaaaaa-0000-0000-0000-000000030001")


def _run(coro):  # type: ignore[no-untyped-def]
    return asyncio.run(coro)


@pytest.fixture(scope="module", autouse=True)
def seed(db_url: str, schema: None) -> None:  # noqa: ARG001
    async def _seed() -> None:
        eng = build_engine(db_url)
        try:
            async with eng.begin() as conn:
                await conn.execute(
                    text(
                        "INSERT INTO collectives (id, name, created_at)"
                        " VALUES (:id, 'stat-cards-collective', NOW())"
                        " ON CONFLICT (id) DO NOTHING"
                    ),
                    {"id": str(COLLECTIVE_ID)},
                )
                await conn.execute(
                    text(
                        "INSERT INTO agents"
                        " (id, collective_id, name, role, status, heartbeat_interval, created_at)"
                        " VALUES (:id, :cid, 'stat-cards-agent', 'tester', 'offline', 60, NOW())"
                        " ON CONFLICT (id) DO NOTHING"
                    ),
                    {"id": str(AGENT_ID), "cid": str(COLLECTIVE_ID)},
                )
        finally:
            await eng.dispose()

    _run(_seed())


@pytest.fixture()
def db_client(db_url: str):
    import pigents.dashboard.app as dashboard_app

    url, connect_args = _parse_dsn(db_url)
    engine = create_async_engine(url, poolclass=NullPool, connect_args=connect_args)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    dashboard_app.state.session_factory = factory
    client = TestClient(dashboard_app.app, raise_server_exceptions=True)
    yield client, dashboard_app
    dashboard_app.state.session_factory = None


@pytest.fixture()
def pending_tasks(db_url: str):
    """Insert two pending tasks and clean up after the test."""
    task_ids = [uuid.uuid4(), uuid.uuid4()]

    async def _insert() -> None:
        eng = build_engine(db_url)
        try:
            async with eng.begin() as conn:
                for tid in task_ids:
                    await conn.execute(
                        text(
                            "INSERT INTO tasks"
                            " (id, collective_id, assigned_agent_id, status, payload, attempts, created_at)"
                            " VALUES (:id, :cid, :aid, 'pending', '{}', 0, NOW())"
                        ),
                        {"id": str(tid), "cid": str(COLLECTIVE_ID), "aid": str(AGENT_ID)},
                    )
        finally:
            await eng.dispose()

    async def _cleanup() -> None:
        eng = build_engine(db_url)
        try:
            async with eng.begin() as conn:
                for tid in task_ids:
                    await conn.execute(
                        text("DELETE FROM tasks WHERE id = :id"),
                        {"id": str(tid)},
                    )
        finally:
            await eng.dispose()

    _run(_insert())
    yield task_ids
    _run(_cleanup())


# ---------------------------------------------------------------------------
# tasks_pending returns correct count
# ---------------------------------------------------------------------------

def test_tasks_pending_returns_correct_count(db_client, pending_tasks) -> None:
    client, _ = db_client
    resp = client.get("/api/stats/tasks_pending")
    assert resp.status_code == 200
    count = int(resp.text.strip())
    assert count >= 2, f"Expected at least 2 pending tasks, got {count}"


def test_tasks_pending_fragment_is_plain_integer(db_client, pending_tasks) -> None:
    client, _ = db_client
    resp = client.get("/api/stats/tasks_pending")
    assert resp.status_code == 200
    assert resp.text.strip().isdigit()


def test_unknown_metric_returns_zero(db_client) -> None:
    client, _ = db_client
    resp = client.get("/api/stats/nonexistent_metric")
    assert resp.status_code == 200
    assert resp.text.strip() == "0"


def test_all_valid_metrics_return_integer(db_client) -> None:
    client, _ = db_client
    metrics = [
        "agents_online", "agents_offline",
        "tasks_pending", "tasks_in_progress",
        "tasks_completed_today", "tasks_failed_today",
    ]
    for metric in metrics:
        resp = client.get(f"/api/stats/{metric}")
        assert resp.status_code == 200
        assert resp.text.strip().isdigit(), f"Metric {metric} did not return a plain integer"
