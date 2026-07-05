"""Phase 2 — dashboard auth: bcrypt login, signed sessions, epoch, rate limit, CSRF.

The gate is driven by ``DashboardSettings`` (fail-closed at process startup).
Unit tests here drive the ASGI app without lifespan; auth activates when the
``PIGENTS_SESSION_SECRET`` / ``PIGENTS_ADMIN_PASSWORD_HASH`` env vars are set
and the module's cached settings are reset. Also verifies htmx is served
locally (no CDN) so the dashboard works offline.
"""
from __future__ import annotations

import time
from pathlib import Path

import bcrypt
import pytest
from starlette.testclient import TestClient

import pigents.dashboard.app as dashboard_app
from pigents.dashboard import auth, csrf
from pigents.dashboard.deps import reset_auth_state

PASSWORD = "test-dashboard-pw"
# Cost 4 keeps the suite fast; verify_password accepts any cost.
PASSWORD_HASH = bcrypt.hashpw(PASSWORD.encode(), bcrypt.gensalt(rounds=4)).decode()
SECRET = "unit-test-session-secret-0123456789abcdef"
DUMMY_DSN = "postgresql+asyncpg://pigents:pigents@localhost:5433/pigents_test"

AUTH_ENV = {
    "PIGENTS_DATABASE_URL": DUMMY_DSN,
    "PIGENTS_SESSION_SECRET": SECRET,
    "PIGENTS_ADMIN_PASSWORD_HASH": PASSWORD_HASH,
}


@pytest.fixture(autouse=True)
def _clean_auth_state(monkeypatch: pytest.MonkeyPatch):
    """Every test starts and ends with no cached settings or limiter state."""
    for var in (
        "PIGENTS_SESSION_SECRET",
        "PIGENTS_ADMIN_PASSWORD_HASH",
        "PIGENTS_INSECURE_NO_AUTH",
        "PIGENTS_COOKIE_SECURE",
        "PIGENTS_SESSION_MAX_AGE",
    ):
        monkeypatch.delenv(var, raising=False)
    reset_auth_state()
    yield
    reset_auth_state()


def _enable_auth(monkeypatch: pytest.MonkeyPatch, **extra: str) -> None:
    for key, value in {**AUTH_ENV, **extra}.items():
        monkeypatch.setenv(key, value)
    reset_auth_state()


def _client() -> TestClient:
    # raise_server_exceptions=False so a pass-through to a DB-backed route
    # surfaces as a 500 rather than crashing the test — the gate decisions we
    # assert on (303/401/200) all happen in middleware before any handler runs.
    return TestClient(dashboard_app.app, raise_server_exceptions=False)


def _login(client: TestClient) -> None:
    resp = client.post("/login", data={"password": PASSWORD}, follow_redirects=False)
    assert resp.status_code == 303


# ---------------------------------------------------------------------------
# auth module unit tests
# ---------------------------------------------------------------------------

class TestPassword:
    def test_correct_password(self) -> None:
        assert auth.verify_password(PASSWORD, PASSWORD_HASH) is True

    def test_wrong_password(self) -> None:
        assert auth.verify_password("nope", PASSWORD_HASH) is False

    def test_malformed_hash_fails_closed(self) -> None:
        assert auth.verify_password(PASSWORD, "not-a-bcrypt-hash") is False


class TestSession:
    def test_round_trip(self) -> None:
        token = auth.issue_session(SECRET, epoch=0)
        assert auth.verify_session(token, SECRET, max_age=3600, current_epoch=0)

    def test_tampered_token_rejected(self) -> None:
        token = auth.issue_session(SECRET, epoch=0)
        assert not auth.verify_session(token + "x", SECRET, 3600, 0)
        assert not auth.verify_session("garbage", SECRET, 3600, 0)
        assert not auth.verify_session(None, SECRET, 3600, 0)

    def test_wrong_secret_rejected(self) -> None:
        token = auth.issue_session(SECRET, epoch=0)
        assert not auth.verify_session(token, "another-secret-another-secret!!", 3600, 0)

    def test_stale_epoch_rejected(self) -> None:
        token = auth.issue_session(SECRET, epoch=0)
        assert not auth.verify_session(token, SECRET, 3600, current_epoch=1)

    def test_expired_session_rejected(self) -> None:
        token = auth.issue_session(SECRET, epoch=0)
        time.sleep(1.1)  # itsdangerous timestamps have 1 s granularity
        assert not auth.verify_session(token, SECRET, max_age=0, current_epoch=0)


class TestRateLimiter:
    def test_allows_until_max_failures(self) -> None:
        limiter = auth.LoginRateLimiter(max_failures=3, window=60)
        for _ in range(3):
            assert limiter.allowed("1.2.3.4")
            limiter.record_failure("1.2.3.4")
        assert not limiter.allowed("1.2.3.4")

    def test_per_ip_isolation(self) -> None:
        limiter = auth.LoginRateLimiter(max_failures=1, window=60)
        limiter.record_failure("1.2.3.4")
        assert not limiter.allowed("1.2.3.4")
        assert limiter.allowed("5.6.7.8")

    def test_window_expiry(self) -> None:
        limiter = auth.LoginRateLimiter(max_failures=1, window=0.05)
        limiter.record_failure("1.2.3.4")
        assert not limiter.allowed("1.2.3.4")
        time.sleep(0.06)
        assert limiter.allowed("1.2.3.4")

    def test_reset_clears_failures(self) -> None:
        limiter = auth.LoginRateLimiter(max_failures=1, window=60)
        limiter.record_failure("1.2.3.4")
        limiter.reset("1.2.3.4")
        assert limiter.allowed("1.2.3.4")


class TestCsrfModule:
    def test_round_trip(self) -> None:
        token = csrf.issue_csrf(SECRET)
        assert csrf.verify_csrf(token, SECRET, max_age=3600)

    def test_tampered_rejected(self) -> None:
        token = csrf.issue_csrf(SECRET)
        assert not csrf.verify_csrf(token + "x", SECRET, 3600)
        assert not csrf.verify_csrf(None, SECRET, 3600)

    def test_wrong_secret_rejected(self) -> None:
        token = csrf.issue_csrf(SECRET)
        assert not csrf.verify_csrf(token, "another-secret-another-secret!!", 3600)

    def test_session_token_is_not_a_csrf_token(self) -> None:
        # Different salts: a leaked session cookie can't be replayed as CSRF.
        assert not csrf.verify_csrf(auth.issue_session(SECRET, 0), SECRET, 3600)


# ---------------------------------------------------------------------------
# Gate inactive (unconfigured / explicit insecure mode)
# ---------------------------------------------------------------------------

class TestGateInactive:
    def test_unconfigured_login_redirects_home(self) -> None:
        resp = _client().get("/login", follow_redirects=False)
        assert resp.status_code == 303
        assert resp.headers["location"] == "/"

    def test_insecure_mode_disables_gate(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("PIGENTS_DATABASE_URL", DUMMY_DSN)
        monkeypatch.setenv("PIGENTS_SESSION_SECRET", SECRET)
        monkeypatch.setenv("PIGENTS_INSECURE_NO_AUTH", "true")
        reset_auth_state()
        resp = _client().get("/", follow_redirects=False)
        # Reaches the handler (no DB factory configured -> 500), but crucially
        # is NOT redirected to /login.
        assert resp.status_code != 303 or resp.headers.get("location") != "/login"


# ---------------------------------------------------------------------------
# Gate enabled
# ---------------------------------------------------------------------------

class TestGateEnabled:
    def test_unauthenticated_redirects_to_login(self, monkeypatch) -> None:
        _enable_auth(monkeypatch)
        resp = _client().get("/", follow_redirects=False)
        assert resp.status_code == 303
        assert resp.headers["location"] == "/login"

    def test_htmx_request_gets_hx_redirect(self, monkeypatch) -> None:
        _enable_auth(monkeypatch)
        resp = _client().get(
            "/api/overview/agents",
            headers={"HX-Request": "true"},
            follow_redirects=False,
        )
        assert resp.status_code == 401
        assert resp.headers["HX-Redirect"] == "/login"

    def test_login_form_renders(self, monkeypatch) -> None:
        _enable_auth(monkeypatch)
        resp = _client().get("/login")
        assert resp.status_code == 200
        assert 'name="password"' in resp.text

    def test_static_assets_exempt(self, monkeypatch) -> None:
        _enable_auth(monkeypatch)
        resp = _client().get("/static/js/htmx.min.js", follow_redirects=False)
        assert resp.status_code == 200

    def test_wrong_password_rejected(self, monkeypatch) -> None:
        _enable_auth(monkeypatch)
        resp = _client().post(
            "/login", data={"password": "nope"}, follow_redirects=False
        )
        assert resp.status_code == 401
        assert "Incorrect password" in resp.text

    def test_correct_password_sets_cookie_and_redirects(self, monkeypatch) -> None:
        _enable_auth(monkeypatch)
        resp = _client().post(
            "/login", data={"password": PASSWORD}, follow_redirects=False
        )
        assert resp.status_code == 303
        assert resp.headers["location"] == "/"
        assert auth.SESSION_COOKIE in resp.headers.get("set-cookie", "")

    def test_valid_cookie_passes_gate(self, monkeypatch) -> None:
        _enable_auth(monkeypatch)
        client = _client()
        _login(client)
        # Already-authenticated users hitting /login bounce to "/", which
        # only happens if the middleware + handler accept the cookie.
        resp = client.get("/login", follow_redirects=False)
        assert resp.status_code == 303
        assert resp.headers["location"] == "/"

    def test_rate_limit_locks_out_after_failures(self, monkeypatch) -> None:
        _enable_auth(monkeypatch)
        client = _client()
        for _ in range(auth.RATE_LIMIT_MAX_FAILURES):
            resp = client.post(
                "/login", data={"password": "nope"}, follow_redirects=False
            )
            assert resp.status_code == 401
        # Even the correct password is refused once the window is exhausted.
        resp = client.post(
            "/login", data={"password": PASSWORD}, follow_redirects=False
        )
        assert resp.status_code == 429

    def test_logout_clears_cookie(self, monkeypatch) -> None:
        _enable_auth(monkeypatch)
        client = _client()
        _login(client)
        token = csrf.issue_csrf(SECRET)
        resp = client.post(
            "/logout",
            data={"csrf_token": token},
            follow_redirects=False,
        )
        assert resp.status_code == 303
        assert resp.headers["location"] == "/login"
        assert auth.SESSION_COOKIE in resp.headers.get("set-cookie", "")


# ---------------------------------------------------------------------------
# CSRF enforcement
# ---------------------------------------------------------------------------

class TestCsrfEnforcement:
    def test_mutating_request_without_token_rejected(self, monkeypatch) -> None:
        _enable_auth(monkeypatch)
        client = _client()
        _login(client)
        resp = client.post("/logout", follow_redirects=False)
        assert resp.status_code == 403

    def test_header_token_accepted(self, monkeypatch) -> None:
        _enable_auth(monkeypatch)
        client = _client()
        _login(client)
        resp = client.post(
            "/logout",
            headers={csrf.CSRF_HEADER: csrf.issue_csrf(SECRET)},
            follow_redirects=False,
        )
        assert resp.status_code == 303

    def test_form_field_token_accepted(self, monkeypatch) -> None:
        _enable_auth(monkeypatch)
        client = _client()
        _login(client)
        resp = client.post(
            "/logout",
            data={"csrf_token": csrf.issue_csrf(SECRET)},
            follow_redirects=False,
        )
        assert resp.status_code == 303

    def test_invalid_token_rejected(self, monkeypatch) -> None:
        _enable_auth(monkeypatch)
        client = _client()
        _login(client)
        resp = client.post(
            "/logout",
            headers={csrf.CSRF_HEADER: "forged"},
            follow_redirects=False,
        )
        assert resp.status_code == 403

    def test_login_exempt_from_csrf(self, monkeypatch) -> None:
        _enable_auth(monkeypatch)
        resp = _client().post(
            "/login", data={"password": PASSWORD}, follow_redirects=False
        )
        assert resp.status_code == 303

    def test_get_requests_never_need_token(self, monkeypatch) -> None:
        _enable_auth(monkeypatch)
        client = _client()
        _login(client)
        resp = client.get("/login", follow_redirects=False)
        assert resp.status_code == 303  # authed → bounced home, not 403

    def test_pages_embed_token(self, monkeypatch) -> None:
        _enable_auth(monkeypatch)
        client = _client()
        resp = client.get("/login")
        assert 'name="csrf-token"' in resp.text


# ---------------------------------------------------------------------------
# Session epoch — global logout (uses the test Postgres)
# ---------------------------------------------------------------------------

class TestSessionEpoch:
    def test_bump_invalidates_outstanding_sessions(self, db_url: str) -> None:
        import asyncio

        from sqlalchemy.ext.asyncio import async_sessionmaker

        from pigents.db.session import build_engine

        async def scenario() -> None:
            engine = build_engine(db_url)
            factory = async_sessionmaker(engine, expire_on_commit=False)
            try:
                epoch = auth.SessionEpoch()
                before = await epoch.get(factory)
                token = auth.issue_session(SECRET, before)
                assert auth.verify_session(token, SECRET, 3600, before)

                after = await epoch.bump(factory)
                assert after == before + 1
                assert not auth.verify_session(token, SECRET, 3600, after)

                # A fresh instance (e.g. after process restart) reads the
                # persisted value once its cache expires — verify persistence.
                fresh = auth.SessionEpoch()
                assert await fresh.get(factory) == after
            finally:
                await engine.dispose()

        asyncio.run(scenario())

    def test_epoch_without_factory_defaults_to_zero(self) -> None:
        import asyncio

        epoch = auth.SessionEpoch()
        assert asyncio.run(epoch.get(None)) == 0


# ---------------------------------------------------------------------------
# Vendored assets (no CDN)
# ---------------------------------------------------------------------------

class TestVendoredAssets:
    _STATIC = Path(dashboard_app.STATIC_DIR) / "js"
    _BASE = Path(dashboard_app.TEMPLATES_DIR) / "base.html"

    def test_htmx_vendored_on_disk(self) -> None:
        assert (self._STATIC / "htmx.min.js").exists()
        assert (self._STATIC / "marked.min.js").exists()
        assert (self._STATIC / "purify.min.js").exists()

    def test_base_template_references_local_htmx(self) -> None:
        html = self._BASE.read_text()
        assert "/static/js/htmx.min.js" in html
        assert "unpkg.com" not in html
        assert "cdn" not in html.lower()
