"""P10-05 — Model selection dropdowns: local_model and cloud model grouped select."""
from __future__ import annotations

import uuid
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, MagicMock, patch

if TYPE_CHECKING:
    from httpx import Response


def _make_agent(
    agent_id: uuid.UUID | None = None,
    local_model: str | None = None,
    cloud_model: str | None = None,
    cloud_provider: str | None = None,
) -> MagicMock:
    a = MagicMock()
    a.id = agent_id or uuid.uuid4()
    a.name = "dennis"
    a.role = "coordinator"
    a.status = "online"
    a.heartbeat_interval = 60
    a.cloud_provider = cloud_provider
    a.cloud_model = cloud_model
    a.cloud_api_key_encrypted = None
    a.enabled_skills = []
    a.last_heartbeat_at = None
    a.local_model = local_model
    a.local_context_budget = None
    return a


class _ScalarsWrapper:
    def __init__(self, items: list) -> None:
        self._items = items

    def all(self) -> list:
        return self._items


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


_TEST_LOCAL_MODELS = ["gemma3:1b", "qwen2.5:1.5b", "qwen2.5:3b"]


def _setup_detail_mock(agent: MagicMock):
    import pigents.dashboard.app as dashboard_app

    execute_results = [
        agent,
        [],                                         # AgentMemory rows
        [],                                         # Skill names
        {"local_tokens": 0, "cloud_tokens": 0},    # audit token stats
        [],                                         # AgentBotIdentity rows
        [],                                         # AgentInstructionFile rows (P10-09)
        [],                                         # chat history (P12-01)
    ]
    session = _build_session(execute_results)
    dashboard_app.state.session_factory = MagicMock(return_value=session)
    return dashboard_app


def _setup_edit_mock(captured_values: dict):
    """Wire agent_edit endpoint; record values passed to DB update."""
    import pigents.dashboard.app as dashboard_app

    async def _execute(stmt, *args, **kwargs):
        # Capture keyword arguments carried on the update statement
        if hasattr(stmt, "_values"):
            for k, v in stmt._values.items():
                captured_values[k.key] = v.value
        return _FakeResult(None)

    session = MagicMock()
    session.__aenter__ = AsyncMock(return_value=session)
    session.__aexit__ = AsyncMock(return_value=False)
    session.execute = _execute
    session.commit = AsyncMock()
    dashboard_app.state.session_factory = MagicMock(return_value=session)
    return dashboard_app


# ---------------------------------------------------------------------------
# GET /agents/{id} — template renders correct selected option
# ---------------------------------------------------------------------------

class TestModelDropdownRendering:
    def _get_page(self, agent: MagicMock, models: list[str] | None = None) -> Response:
        from starlette.testclient import TestClient

        dashboard_app = _setup_detail_mock(agent)
        resolved_models = models if models is not None else _TEST_LOCAL_MODELS
        try:
            with patch("pigents.dashboard.routers.agents.fetch_ollama_models", new=AsyncMock(return_value=resolved_models)):
                client = TestClient(dashboard_app.app, raise_server_exceptions=True)
                return client.get(f"/agents/{agent.id}")
        finally:
            dashboard_app.state.session_factory = None

    def test_local_model_option_selected(self) -> None:
        agent = _make_agent(local_model="qwen2.5:3b")
        resp = self._get_page(agent)
        assert resp.status_code == 200
        assert 'value="qwen2.5:3b" selected' in resp.text

    def test_local_model_none_shows_default_option(self) -> None:
        agent = _make_agent(local_model=None)
        resp = self._get_page(agent)
        assert resp.status_code == 200
        assert "use environment default" in resp.text

    def test_cloud_model_option_selected(self) -> None:
        agent = _make_agent(cloud_model="claude-sonnet-4-6", cloud_provider="anthropic")
        resp = self._get_page(agent)
        assert resp.status_code == 200
        # The option has data-provider between value and selected attributes
        assert 'value="claude-sonnet-4-6"' in resp.text
        assert 'data-provider="anthropic" selected' in resp.text

    def test_cloud_model_none_shows_none_option(self) -> None:
        agent = _make_agent(cloud_model=None)
        resp = self._get_page(agent)
        assert resp.status_code == 200
        # The blank "— none —" option should be selected
        assert 'value="" selected' in resp.text or '— none —' in resp.text

    def test_all_local_model_options_present(self) -> None:
        agent = _make_agent()
        resp = self._get_page(agent, models=_TEST_LOCAL_MODELS)
        assert resp.status_code == 200
        for model in _TEST_LOCAL_MODELS:
            assert model in resp.text, f"Expected {model} in local model dropdown"

    def test_uninstalled_model_not_in_dropdown(self) -> None:
        agent = _make_agent()
        resp = self._get_page(agent, models=["gemma3:1b"])
        assert resp.status_code == 200
        assert "qwen2.5:3b" not in resp.text
        assert "llama3.2:1b" not in resp.text

    def test_current_model_shown_when_not_installed(self) -> None:
        agent = _make_agent(local_model="old-model:7b")
        resp = self._get_page(agent, models=["gemma3:1b"])
        assert resp.status_code == 200
        assert "old-model:7b" in resp.text
        assert "not installed" in resp.text

    def test_all_cloud_model_options_present(self) -> None:
        agent = _make_agent()
        resp = self._get_page(agent)
        assert resp.status_code == 200
        for model in ("claude-haiku-4-5-20251001", "claude-sonnet-4-6", "claude-opus-4-7", "gpt-4o-mini", "gpt-4o"):
            assert model in resp.text, f"Expected {model} in cloud model dropdown"

    def test_anthropic_optgroup_present(self) -> None:
        agent = _make_agent()
        resp = self._get_page(agent)
        assert "Anthropic" in resp.text

    def test_openai_optgroup_present(self) -> None:
        agent = _make_agent()
        resp = self._get_page(agent)
        assert "OpenAI" in resp.text

    def test_hidden_provider_field_has_current_value(self) -> None:
        agent = _make_agent(cloud_model="claude-sonnet-4-6", cloud_provider="anthropic")
        resp = self._get_page(agent)
        assert resp.status_code == 200
        assert 'id="cloud_provider_hidden"' in resp.text
        assert 'value="anthropic"' in resp.text

    def test_provider_js_function_present(self) -> None:
        agent = _make_agent()
        resp = self._get_page(agent)
        assert "updateCloudProvider" in resp.text


# ---------------------------------------------------------------------------
# POST /agents/{id}/edit — saves local_model and cloud_provider to DB
# ---------------------------------------------------------------------------

class TestModelSelectionSave:
    def _post_edit(self, agent_id: uuid.UUID, form_data: dict) -> Response:
        from starlette.testclient import TestClient
        captured: dict = {}
        dashboard_app = _setup_edit_mock(captured)
        try:
            client = TestClient(dashboard_app.app, raise_server_exceptions=True)
            resp = client.post(
                f"/agents/{agent_id}/edit",
                data=form_data,
                follow_redirects=False,
            )
        finally:
            dashboard_app.state.session_factory = None
        return resp, captured

    def test_local_model_saved_to_db(self) -> None:
        agent_id = uuid.uuid4()
        resp, captured = self._post_edit(agent_id, {
            "role": "worker",
            "heartbeat_interval": "60",
            "local_model": "qwen2.5:3b",
            "cloud_model": "",
            "cloud_provider": "",
            "enabled_skills": "",
            "local_context_budget": "",
        })
        assert resp.status_code == 303
        assert captured.get("local_model") == "qwen2.5:3b"

    def test_blank_local_model_saves_none(self) -> None:
        agent_id = uuid.uuid4()
        resp, captured = self._post_edit(agent_id, {
            "role": "worker",
            "heartbeat_interval": "60",
            "local_model": "",
            "cloud_model": "",
            "cloud_provider": "",
            "enabled_skills": "",
            "local_context_budget": "",
        })
        assert resp.status_code == 303
        assert captured.get("local_model") is None

    def test_cloud_model_and_provider_saved(self) -> None:
        agent_id = uuid.uuid4()
        resp, captured = self._post_edit(agent_id, {
            "role": "worker",
            "heartbeat_interval": "60",
            "local_model": "",
            "cloud_model": "claude-sonnet-4-6",
            "cloud_provider": "anthropic",  # derived by JS; submitted as hidden field
            "enabled_skills": "",
            "local_context_budget": "",
        })
        assert resp.status_code == 303
        assert captured.get("cloud_model") == "claude-sonnet-4-6"
        assert captured.get("cloud_provider") == "anthropic"

    def test_openai_cloud_model_and_provider_saved(self) -> None:
        agent_id = uuid.uuid4()
        resp, captured = self._post_edit(agent_id, {
            "role": "worker",
            "heartbeat_interval": "60",
            "local_model": "",
            "cloud_model": "gpt-4o",
            "cloud_provider": "openai",
            "enabled_skills": "",
            "local_context_budget": "",
        })
        assert resp.status_code == 303
        assert captured.get("cloud_model") == "gpt-4o"
        assert captured.get("cloud_provider") == "openai"

    def test_blank_cloud_model_saves_none(self) -> None:
        agent_id = uuid.uuid4()
        resp, captured = self._post_edit(agent_id, {
            "role": "worker",
            "heartbeat_interval": "60",
            "local_model": "",
            "cloud_model": "",
            "cloud_provider": "",
            "enabled_skills": "",
            "local_context_budget": "",
        })
        assert resp.status_code == 303
        assert captured.get("cloud_model") is None
