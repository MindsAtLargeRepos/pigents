"""P12-08 — GET /api/agents/{id}/stats/latency returns median response_time_ms fragment."""
from __future__ import annotations

import asyncio
import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool
from starlette.testclient import TestClient

from pigents.db.session import _parse_dsn, build_engine

COLLECTIVE_ID = uuid.UUID("cccccccc-0000-0000-0000-000000120800")
AGENT_ID = uuid.UUID("aaaaaaaa-0000-0000-0000-000000120800")
AGENT_EMPTY_ID = uuid.UUID("aaaaaaaa-0000-0000-0000-000000120801")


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
                        " VALUES (:id, 'p12-latency-collective', NOW())"
                        " ON CONFLICT (id) DO NOTHING"
                    ),
                    {"id": str(COLLECTIVE_ID)},
                )
                for agent_id in (AGENT_ID, AGENT_EMPTY_ID):
                    await conn.execute(
                        text(
                            "INSERT INTO agents"
                            " (id, collective_id, name, role, status, heartbeat_interval, created_at)"
                            " VALUES (:id, :cid, :name, 'tester', 'offline', 60, NOW())"
                            " ON CONFLICT (id) DO NOTHING"
                        ),
                        {
                            "id": str(agent_id),
                            "cid": str(COLLECTIVE_ID),
                            "name": f"latency-agent-{str(agent_id)[-4:]}",
                        },
                    )
                # Seed 10 task_completed audit rows for AGENT_ID with known response_time_ms values.
                # Values: 100, 200, 300, 400, 500, 600, 700, 800, 900, 1000
                # Median of 10 values = avg of 5th and 6th = (500+600)/2 = 550
                for i, ms in enumerate(range(100, 1100, 100)):
                    await conn.execute(
                        text(
                            "INSERT INTO audit_log"
                            " (agent_id, event_type, details, recorded_at)"
                            " VALUES (:aid, 'task_completed',"
                            "  CAST(:details AS jsonb), NOW() - (:offset || ' seconds')::interval)"
                        ),
                        {
                            "aid": str(AGENT_ID),
                            "details": f'{{"response_time_ms": {ms}}}',
                            "offset": str(i * 10),
                        },
                    )
        finally:
            await eng.dispose()

    _run(_seed())


def _make_db_client(db_url: str):
    import pigents.dashboard.app as dashboard_app

    url, connect_args = _parse_dsn(db_url)
    engine = create_async_engine(url, poolclass=NullPool, connect_args=connect_args)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    dashboard_app.state.session_factory = factory
    return TestClient(dashboard_app.app, raise_server_exceptions=True), dashboard_app


# ---------------------------------------------------------------------------
# (a) Endpoint returns the median of the last 10 tasks
# ---------------------------------------------------------------------------

def test_latency_returns_median(db_url: str) -> None:
    """Median of [100…1000] ms = 550 ms."""
    client, app = _make_db_client(db_url)
    try:
        resp = client.get(f"/api/agents/{AGENT_ID}/stats/latency")
        assert resp.status_code == 200
        assert "550 ms" in resp.text
    finally:
        app.state.session_factory = None


# ---------------------------------------------------------------------------
# (b) Endpoint returns "—" when agent has no completed tasks
# ---------------------------------------------------------------------------

def test_latency_dash_when_no_data(db_url: str) -> None:
    """Agent with no audit rows gets '—' rather than an error."""
    client, app = _make_db_client(db_url)
    try:
        resp = client.get(f"/api/agents/{AGENT_EMPTY_ID}/stats/latency")
        assert resp.status_code == 200
        assert resp.text.strip() == "—"
    finally:
        app.state.session_factory = None


# ---------------------------------------------------------------------------
# (c) Stat card is rendered on the agent detail page
# ---------------------------------------------------------------------------

def test_latency_stat_card_on_agent_detail(db_url: str) -> None:
    """Agent detail page includes a Recent Latency stat card with HTMX polling."""
    client, app = _make_db_client(db_url)
    try:
        resp = client.get(f"/agents/{AGENT_ID}")
        assert resp.status_code == 200
        assert "Recent Latency" in resp.text
        assert f"/api/agents/{AGENT_ID}/stats/latency" in resp.text
        assert "every 60s" in resp.text
    finally:
        app.state.session_factory = None


# ---------------------------------------------------------------------------
# (d) Only the last 10 tasks are used for the median
# ---------------------------------------------------------------------------

def test_latency_uses_last_10_tasks(db_url: str) -> None:
    """Add 5 older rows with very high values; they should be excluded from the window."""
    async def _seed_old() -> None:
        eng = build_engine(db_url)
        try:
            async with eng.begin() as conn:
                for i, ms in enumerate([9000, 9100, 9200, 9300, 9400]):
                    await conn.execute(
                        text(
                            "INSERT INTO audit_log"
                            " (agent_id, event_type, details, recorded_at)"
                            " VALUES (:aid, 'task_completed',"
                            "  CAST(:details AS jsonb),"
                            "  NOW() - (:offset || ' minutes')::interval)"
                        ),
                        {
                            "aid": str(AGENT_ID),
                            "details": f'{{"response_time_ms": {ms}}}',
                            "offset": str(60 + i),
                        },
                    )
        finally:
            await eng.dispose()

    _run(_seed_old())

    client, app = _make_db_client(db_url)
    try:
        resp = client.get(f"/api/agents/{AGENT_ID}/stats/latency")
        assert resp.status_code == 200
        # The 5 old 9000+ ms rows should not shift median into the thousands
        text_val = resp.text.strip()
        # Extract the numeric part (drop " ms")
        numeric = int(text_val.replace(",", "").replace(" ms", ""))
        assert numeric < 2000, f"Median {numeric} ms suggests old rows leaked into window"
    finally:
        app.state.session_factory = None
