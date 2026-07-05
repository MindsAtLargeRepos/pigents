"""Phase 4 — /healthz: unauthenticated DB-backed health probe."""
from __future__ import annotations

import asyncio

import bcrypt
import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker
from starlette.testclient import TestClient

import pigents.dashboard.app as dashboard_app
from pigents.dashboard.deps import reset_auth_state
from pigents.db.session import build_engine

PASSWORD_HASH = bcrypt.hashpw(b"pw", bcrypt.gensalt(rounds=4)).decode()
SECRET = "unit-test-session-secret-0123456789abcdef"


@pytest.fixture(autouse=True)
def _clean_state(monkeypatch: pytest.MonkeyPatch):
    for var in ("PIGENTS_SESSION_SECRET", "PIGENTS_ADMIN_PASSWORD_HASH",
                "PIGENTS_INSECURE_NO_AUTH"):
        monkeypatch.delenv(var, raising=False)
    reset_auth_state()
    dashboard_app.state.session_factory = None
    yield
    reset_auth_state()
    dashboard_app.state.session_factory = None


def _client() -> TestClient:
    return TestClient(dashboard_app.app, raise_server_exceptions=False)


def test_healthz_ok_with_live_db(db_url: str) -> None:
    engine = build_engine(db_url)
    dashboard_app.state.session_factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        resp = _client().get("/healthz")
        assert resp.status_code == 200
        assert resp.json() == {"status": "ok", "database": "ok"}
    finally:
        asyncio.run(engine.dispose())


def test_healthz_503_when_uninitialised() -> None:
    resp = _client().get("/healthz")
    assert resp.status_code == 503
    assert resp.json()["status"] == "unhealthy"
    assert resp.json()["database"] == "not initialised"


def test_healthz_503_when_db_unreachable() -> None:
    engine = build_engine("postgresql+asyncpg://x:x@127.0.0.1:1/nope")
    dashboard_app.state.session_factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        resp = _client().get("/healthz")
        assert resp.status_code == 503
        assert resp.json()["database"] == "unreachable"
    finally:
        asyncio.run(engine.dispose())


def test_healthz_bypasses_login_gate(
    monkeypatch: pytest.MonkeyPatch, db_url: str
) -> None:
    """With auth enforced, /healthz answers without a session while / redirects.

    Uses the TestClient as a context manager so the real lifespan runs (engine,
    session factory, SSE broadcaster) and both requests share one event loop.
    """
    monkeypatch.setenv("PIGENTS_DATABASE_URL", db_url)
    monkeypatch.setenv("PIGENTS_SESSION_SECRET", SECRET)
    monkeypatch.setenv("PIGENTS_ADMIN_PASSWORD_HASH", PASSWORD_HASH)
    reset_auth_state()

    with _client() as client:
        gated = client.get("/", follow_redirects=False)
        assert gated.status_code == 303  # login gate active
        probe = client.get("/healthz", follow_redirects=False)
        assert probe.status_code == 200
        assert probe.json() == {"status": "ok", "database": "ok"}
