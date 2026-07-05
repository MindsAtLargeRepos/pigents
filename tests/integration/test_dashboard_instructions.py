"""P10-11/P10-12 — GET /api/agents/{id}/instructions + PATCH/GET round-trip + detail page tabs."""
from __future__ import annotations

import asyncio
import uuid
from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool
from starlette.testclient import TestClient

from pigents.db.session import _parse_dsn, build_engine

COLLECTIVE_ID = uuid.UUID("cccccccc-0000-0000-0000-000000020001")
AGENT_ID = uuid.UUID("aaaaaaaa-0000-0000-0000-000000020001")

CANONICAL_FILES = ("persona.md", "behavior.md", "memory.md", "skills.md")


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
                        " VALUES (:id, 'p10-dash-instr-collective', NOW())"
                        " ON CONFLICT (id) DO NOTHING"
                    ),
                    {"id": str(COLLECTIVE_ID)},
                )
                await conn.execute(
                    text(
                        "INSERT INTO agents"
                        " (id, collective_id, name, role, status, heartbeat_interval, created_at)"
                        " VALUES (:id, :cid, 'p10-dash-instr-agent', 'tester', 'offline', 60, NOW())"
                        " ON CONFLICT (id) DO NOTHING"
                    ),
                    {"id": str(AGENT_ID), "cid": str(COLLECTIVE_ID)},
                )
                for fname in CANONICAL_FILES:
                    await conn.execute(
                        text(
                            "INSERT INTO agent_instruction_files"
                            " (id, agent_id, filename, content, created_at, updated_at)"
                            " VALUES (:id, :aid, :fn, :c, NOW(), NOW())"
                            " ON CONFLICT (agent_id, filename) DO UPDATE"
                            " SET content = EXCLUDED.content"
                        ),
                        {
                            "id": str(uuid.uuid4()),
                            "aid": str(AGENT_ID),
                            "fn": fname,
                            "c": "",
                        },
                    )
        finally:
            await eng.dispose()

    _run(_seed())


def _make_db_client(db_url: str):
    """Return (TestClient, app_module) wired to the real test DB (NullPool — no cross-loop reuse)."""
    import pigents.dashboard.app as dashboard_app

    url, connect_args = _parse_dsn(db_url)
    engine = create_async_engine(url, poolclass=NullPool, connect_args=connect_args)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    dashboard_app.state.session_factory = factory
    return TestClient(dashboard_app.app, raise_server_exceptions=True), dashboard_app


# ---------------------------------------------------------------------------
# (a) GET /api/agents/{id}/instructions — four stub files returned
# ---------------------------------------------------------------------------

def test_get_instructions_returns_four_files(db_url: str) -> None:
    client, app = _make_db_client(db_url)
    try:
        resp = client.get(f"/api/agents/{AGENT_ID}/instructions")
        assert resp.status_code == 200
        data = resp.json()
        assert set(data.keys()) == set(CANONICAL_FILES)
    finally:
        app.state.session_factory = None


def test_get_instructions_unknown_agent_returns_empty_dict(db_url: str) -> None:
    client, app = _make_db_client(db_url)
    try:
        resp = client.get(f"/api/agents/{uuid.uuid4()}/instructions")
        assert resp.status_code == 200
        data = resp.json()
        assert all(v == "" for v in data.values())
    finally:
        app.state.session_factory = None


# ---------------------------------------------------------------------------
# (b) PATCH saves and is returned on next GET
# ---------------------------------------------------------------------------

def test_patch_save_round_trips_to_get(db_url: str) -> None:
    client, app = _make_db_client(db_url)
    try:
        patch_resp = client.patch(
            f"/api/agents/{AGENT_ID}/instructions/persona.md",
            data={"content": "You are a test agent."},
        )
        assert patch_resp.status_code == 200

        get_resp = client.get(f"/api/agents/{AGENT_ID}/instructions")
        assert get_resp.status_code == 200
        assert get_resp.json()["persona.md"] == "You are a test agent."
    finally:
        app.state.session_factory = None


# ---------------------------------------------------------------------------
# (c) Agent detail page renders all four instruction tabs
# ---------------------------------------------------------------------------

def _setup_mock_app():
    import pigents.dashboard.app as dashboard_app

    agent = MagicMock()
    agent.id = uuid.uuid4()
    agent.name = "p10-dash-instr-agent"
    agent.role = "tester"
    agent.heartbeat_interval = 60
    agent.cloud_provider = None
    agent.cloud_model = None
    agent.cloud_api_key_encrypted = None
    agent.enabled_skills = []
    agent.local_model = None
    agent.local_context_budget = None

    mock_session = MagicMock()
    mock_session.__aenter__ = AsyncMock(return_value=mock_session)
    mock_session.__aexit__ = AsyncMock(return_value=False)

    call_count = [0]

    async def _execute(*_a, **_kw):  # type: ignore[no-untyped-def]
        i = call_count[0]
        call_count[0] += 1
        r = MagicMock()
        if i == 0:
            r.scalar_one_or_none.return_value = agent
        elif i == 3:
            r.mappings.return_value.one.return_value = {"local_tokens": 0, "cloud_tokens": 0}
        elif i == 5:
            rows = []
            for fname in CANONICAL_FILES:
                row = MagicMock()
                row.filename = fname
                row.content = ""
                rows.append(row)
            r.scalars.return_value.all.return_value = rows
        else:
            r.scalars.return_value.all.return_value = []
        return r

    mock_session.execute = _execute
    dashboard_app.state.session_factory = MagicMock(return_value=mock_session)
    return dashboard_app, agent


def test_agent_detail_renders_all_four_instruction_files() -> None:
    app, agent = _setup_mock_app()
    try:
        client = TestClient(app.app, raise_server_exceptions=True)
        resp = client.get(f"/agents/{agent.id}")
        assert resp.status_code == 200
        body = resp.text
        for fname in CANONICAL_FILES:
            assert fname in body, f"Expected {fname} in agent detail page"
    finally:
        app.state.session_factory = None


def test_agent_detail_instruction_panel_has_htmx_patch_forms() -> None:
    app, agent = _setup_mock_app()
    try:
        client = TestClient(app.app, raise_server_exceptions=True)
        resp = client.get(f"/agents/{agent.id}")
        body = resp.text
        assert "hx-patch=" in body
        assert "/api/agents/" in body
        assert "/instructions/" in body
    finally:
        app.state.session_factory = None
