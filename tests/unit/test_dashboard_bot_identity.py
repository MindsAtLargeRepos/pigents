"""P9-08 — Dashboard bot identity editor: set/clear per-agent bot tokens."""
from __future__ import annotations

import os
import uuid
from types import ModuleType
from unittest.mock import AsyncMock, MagicMock, patch

# ---------------------------------------------------------------------------
# Shared mock helpers
# ---------------------------------------------------------------------------

def _make_agent(agent_id: uuid.UUID | None = None) -> MagicMock:
    a = MagicMock()
    a.id = agent_id or uuid.uuid4()
    a.name = "dennis"
    a.role = "coordinator"
    a.status = "online"
    a.heartbeat_interval = 60
    a.cloud_provider = None
    a.cloud_model = None
    a.cloud_api_key_encrypted = None
    a.enabled_skills = []
    a.last_heartbeat_at = None
    return a


def _make_bot_identity(
    platform: str = "slack",
    bot_token_encrypted: str = "enc:tok",
    app_token_encrypted: str | None = "enc:app",
    enabled: bool = True,
) -> MagicMock:
    row = MagicMock()
    row.platform = platform
    row.bot_token_encrypted = bot_token_encrypted
    row.app_token_encrypted = app_token_encrypted
    row.enabled = enabled
    return row


class _ScalarResult:
    def __init__(self, items: list) -> None:
        self._items = items

    def all(self) -> list:
        return self._items

    def one(self) -> object:
        return self._items[0]


class _ScalarsWrapper:
    def __init__(self, items: list) -> None:
        self._items = items

    def all(self) -> list:
        return self._items

    def scalars(self) -> _ScalarsWrapper:
        return self


class _MappingRow(dict):
    pass


class _MappingsResult:
    def __init__(self, rows: list[dict]) -> None:
        self._rows = [_MappingRow(r) for r in rows]

    def all(self) -> list:
        return self._rows

    def one(self) -> dict:
        return self._rows[0]


class _FakeResult:
    """Wraps a raw value and provides scalar_one_or_none / scalars / mappings."""

    def __init__(self, value: object) -> None:
        self._value = value

    def scalar_one_or_none(self) -> object:
        return self._value

    def scalars(self) -> _ScalarsWrapper:
        return _ScalarsWrapper(self._value if isinstance(self._value, list) else [self._value])

    def mappings(self) -> _MappingsResult:
        rows = self._value if isinstance(self._value, list) else [self._value]
        return _MappingsResult(rows)  # type: ignore[arg-type]


def _build_session(execute_results: list) -> MagicMock:
    """Return a mock async session whose execute() pops from execute_results in order."""
    idx = 0

    async def _execute(*_args, **_kwargs) -> _FakeResult:
        nonlocal idx
        result = execute_results[idx]
        idx += 1
        return _FakeResult(result)

    session = MagicMock()
    session.__aenter__ = AsyncMock(return_value=session)
    session.__aexit__ = AsyncMock(return_value=False)
    session.execute = _execute
    session.add = MagicMock()
    session.commit = AsyncMock()
    return session


def _setup_agent_detail_mock(
    agent_id: uuid.UUID,
    bot_identity_rows: list,
) -> ModuleType:
    """Wire up the dashboard session factory for GET /agents/{agent_id}."""
    import pigents.dashboard.app as dashboard_app

    agent = _make_agent(agent_id)
    execute_results = [
        agent,                                          # Agent lookup
        [],                                             # AgentMemory rows
        [],                                             # Skill names
        {"local_tokens": 0, "cloud_tokens": 0},        # audit_log token stats
        bot_identity_rows,                              # AgentBotIdentity rows
        [],                                             # AgentInstructionFile rows (P10-09)
        [],                                             # chat history (P12-01)
    ]
    session = _build_session(execute_results)
    dashboard_app.state.session_factory = MagicMock(return_value=session)
    return dashboard_app


# ---------------------------------------------------------------------------
# GET /agents/{id} — "configured" booleans, not ciphertext
# ---------------------------------------------------------------------------

class TestAgentDetailBotIdentities:
    def _get_page(self, agent_id: uuid.UUID, bot_rows: list) -> tuple:
        from starlette.testclient import TestClient
        dashboard_app = _setup_agent_detail_mock(agent_id, bot_rows)
        try:
            client = TestClient(dashboard_app.app, raise_server_exceptions=True)
            resp = client.get(f"/agents/{agent_id}")
        finally:
            dashboard_app.state.session_factory = None
        return resp

    def test_slack_configured_shown_when_identity_exists(self) -> None:
        agent_id = uuid.uuid4()
        bot_rows = [_make_bot_identity(platform="slack")]
        resp = self._get_page(agent_id, bot_rows)
        assert resp.status_code == 200
        assert "configured" in resp.text

    def test_slack_not_configured_when_no_identity(self) -> None:
        agent_id = uuid.uuid4()
        resp = self._get_page(agent_id, [])
        assert resp.status_code == 200
        assert "not configured" in resp.text

    def test_ciphertext_never_in_response(self) -> None:
        """The raw encrypted token must never appear in the HTML."""
        agent_id = uuid.uuid4()
        ciphertext = "gAAAAAB_SUPERSECRET_CIPHERTEXT"
        bot_rows = [_make_bot_identity(
            platform="slack",
            bot_token_encrypted=ciphertext,
            app_token_encrypted=ciphertext,
        )]
        resp = self._get_page(agent_id, bot_rows)
        assert resp.status_code == 200
        assert ciphertext not in resp.text

    def test_telegram_configured_shown(self) -> None:
        agent_id = uuid.uuid4()
        bot_rows = [_make_bot_identity(platform="telegram", app_token_encrypted=None)]
        resp = self._get_page(agent_id, bot_rows)
        assert resp.status_code == 200
        assert "configured" in resp.text

    def test_enabled_badge_shown(self) -> None:
        agent_id = uuid.uuid4()
        bot_rows = [_make_bot_identity(platform="slack", enabled=True)]
        resp = self._get_page(agent_id, bot_rows)
        assert resp.status_code == 200
        assert "enabled" in resp.text

    def test_disabled_badge_shown(self) -> None:
        agent_id = uuid.uuid4()
        bot_rows = [_make_bot_identity(platform="slack", enabled=False)]
        resp = self._get_page(agent_id, bot_rows)
        assert resp.status_code == 200
        assert "disabled" in resp.text

    def test_remove_button_visible_when_configured(self) -> None:
        agent_id = uuid.uuid4()
        bot_rows = [_make_bot_identity(platform="slack")]
        resp = self._get_page(agent_id, bot_rows)
        assert resp.status_code == 200
        assert "Remove" in resp.text

    def test_remove_button_absent_when_not_configured(self) -> None:
        agent_id = uuid.uuid4()
        resp = self._get_page(agent_id, [])
        assert resp.status_code == 200
        # "Remove" button only appears when the identity exists
        # Check that no delete form is rendered (only Save buttons present)
        assert "bot-identity/delete" not in resp.text


# ---------------------------------------------------------------------------
# POST /agents/{id}/bot-identity — upsert
# ---------------------------------------------------------------------------

class TestBotIdentityUpsert:
    def _post(
        self,
        agent_id: uuid.UUID,
        form: dict,
        existing_identity=None,
    ) -> tuple:
        from starlette.testclient import TestClient

        import pigents.dashboard.app as dashboard_app

        execute_results = [
            existing_identity,  # AgentBotIdentity lookup (scalar_one_or_none)
            None,               # update() execute result (ignored)
        ]
        session = _build_session(execute_results)
        dashboard_app.state.session_factory = MagicMock(return_value=session)
        try:
            client = TestClient(dashboard_app.app, raise_server_exceptions=True)
            resp = client.post(
                f"/agents/{agent_id}/bot-identity",
                data=form,
                follow_redirects=False,
            )
        finally:
            dashboard_app.state.session_factory = None
        return resp, session

    def test_create_new_identity_redirects(self) -> None:
        agent_id = uuid.uuid4()
        with patch.dict(os.environ, {"PIGENTS_MASTER_KEY": "wW6wgLSU-q50pG7TWwHD17GgPUDqYjHNkgL3wA507Xs="}):
            resp, session = self._post(
                agent_id,
                {"platform": "slack", "bot_token": "xoxb-test", "enabled": "true"},
                existing_identity=None,
            )
        assert resp.status_code == 303
        assert f"/agents/{agent_id}" in resp.headers["location"]

    def test_create_calls_session_add(self) -> None:
        agent_id = uuid.uuid4()
        with patch.dict(os.environ, {"PIGENTS_MASTER_KEY": "wW6wgLSU-q50pG7TWwHD17GgPUDqYjHNkgL3wA507Xs="}):
            resp, session = self._post(
                agent_id,
                {"platform": "telegram", "bot_token": "1234567890:ABC"},
                existing_identity=None,
            )
        session.add.assert_called_once()
        added = session.add.call_args[0][0]
        # Must never pass plaintext token — should be encrypted
        assert added.bot_token_encrypted != "1234567890:ABC"

    def test_no_create_when_bot_token_blank(self) -> None:
        """Submitting with no token and no existing identity → redirect, no add."""
        agent_id = uuid.uuid4()
        resp, session = self._post(
            agent_id,
            {"platform": "slack", "bot_token": ""},
            existing_identity=None,
        )
        assert resp.status_code == 303
        session.add.assert_not_called()

    def test_update_existing_identity_redirects(self) -> None:
        agent_id = uuid.uuid4()
        existing = _make_bot_identity(platform="slack")
        with patch.dict(os.environ, {"PIGENTS_MASTER_KEY": "wW6wgLSU-q50pG7TWwHD17GgPUDqYjHNkgL3wA507Xs="}):
            resp, session = self._post(
                agent_id,
                {"platform": "slack", "bot_token": "xoxb-new"},
                existing_identity=existing,
            )
        assert resp.status_code == 303

    def test_blank_token_on_update_preserves_existing(self) -> None:
        """Empty bot_token on update must not overwrite the stored token."""
        agent_id = uuid.uuid4()
        existing = _make_bot_identity(platform="slack")
        resp, session = self._post(
            agent_id,
            {"platform": "slack", "bot_token": "", "enabled": "true"},
            existing_identity=existing,
        )
        assert resp.status_code == 303
        # session.add should NOT be called (existing identity path, no new object)
        session.add.assert_not_called()


# ---------------------------------------------------------------------------
# POST /agents/{id}/bot-identity/delete
# ---------------------------------------------------------------------------

class TestBotIdentityDelete:
    def _delete(self, agent_id: uuid.UUID, platform: str) -> tuple:
        from starlette.testclient import TestClient

        import pigents.dashboard.app as dashboard_app

        execute_results = [None]  # delete() execute result
        session = _build_session(execute_results)
        dashboard_app.state.session_factory = MagicMock(return_value=session)
        try:
            client = TestClient(dashboard_app.app, raise_server_exceptions=True)
            resp = client.post(
                f"/agents/{agent_id}/bot-identity/delete",
                data={"platform": platform},
                follow_redirects=False,
            )
        finally:
            dashboard_app.state.session_factory = None
        return resp, session

    def test_delete_redirects(self) -> None:
        agent_id = uuid.uuid4()
        resp, _ = self._delete(agent_id, "slack")
        assert resp.status_code == 303
        assert f"/agents/{agent_id}" in resp.headers["location"]

    def test_delete_commits(self) -> None:
        agent_id = uuid.uuid4()
        _, session = self._delete(agent_id, "telegram")
        session.commit.assert_awaited_once()


# ---------------------------------------------------------------------------
# Encrypt/decrypt round-trip for bot tokens
# ---------------------------------------------------------------------------

class TestBotTokenEncryption:
    def test_encrypt_decrypt_round_trip(self) -> None:
        from pigents.db.encryption import decrypt, encrypt

        token = "xoxb-1234567890-abcdefghij"
        with patch.dict(os.environ, {"PIGENTS_MASTER_KEY": "wW6wgLSU-q50pG7TWwHD17GgPUDqYjHNkgL3wA507Xs="}):
            ciphertext = encrypt(token)
            assert ciphertext != token
            recovered = decrypt(ciphertext)
        assert recovered == token

    def test_encrypt_telegram_token_round_trip(self) -> None:
        from pigents.db.encryption import decrypt, encrypt

        token = "1234567890:ABCDefghIJKlmnoPQRstuvwxyz"
        with patch.dict(os.environ, {"PIGENTS_MASTER_KEY": "wW6wgLSU-q50pG7TWwHD17GgPUDqYjHNkgL3wA507Xs="}):
            ciphertext = encrypt(token)
            recovered = decrypt(ciphertext)
        assert recovered == token
