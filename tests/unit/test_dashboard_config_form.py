"""T-E04 — Config form ergonomics.

Skills render as checkboxes (not a comma-separated text field), the Config tab
warns when PIGENTS_MASTER_KEY is unset, the Local Model field names the node it
runs on, and saving returns to the #config tab.
"""
from __future__ import annotations

import uuid
from unittest.mock import AsyncMock, MagicMock, patch

from starlette.testclient import TestClient

from tests.unit.test_model_selection import (
    _build_session,
    _make_agent,
    _setup_edit_mock,
)


def _setup_detail_mock(agent: MagicMock, skills: list[str]):
    import pigents.dashboard.app as dashboard_app

    execute_results = [
        agent,
        [],                                       # AgentMemory rows
        skills,                                   # Skill names
        {"local_tokens": 0, "cloud_tokens": 0},  # audit token stats
        [],                                       # AgentBotIdentity rows
        [],                                       # AgentInstructionFile rows
        [],                                       # chat history
    ]
    session = _build_session(execute_results)
    dashboard_app.state.session_factory = MagicMock(return_value=session)
    return dashboard_app


def _get_page(agent: MagicMock, skills: list[str], master_key: str | None = None):
    import os

    dashboard_app = _setup_detail_mock(agent, skills)
    try:
        with patch("pigents.dashboard.routers.agents.fetch_ollama_models",
                          new=AsyncMock(return_value=[])), \
             patch.dict(os.environ, {}, clear=False):
            if master_key is None:
                os.environ.pop("PIGENTS_MASTER_KEY", None)
            else:
                os.environ["PIGENTS_MASTER_KEY"] = master_key
            client = TestClient(dashboard_app.app, raise_server_exceptions=True)
            return client.get(f"/agents/{agent.id}")
    finally:
        dashboard_app.state.session_factory = None


# ---------------------------------------------------------------------------
# Skills checkboxes
# ---------------------------------------------------------------------------

class TestSkillsCheckboxes:
    def test_skills_rendered_as_checkboxes(self) -> None:
        agent = _make_agent()
        resp = _get_page(agent, ["web_search", "read_memory", "write_memory"])
        assert resp.status_code == 200
        for skill in ("web_search", "read_memory", "write_memory"):
            assert f'type="checkbox" name="enabled_skills" value="{skill}"' in resp.text

    def test_no_free_text_skills_field(self) -> None:
        agent = _make_agent()
        resp = _get_page(agent, ["web_search"])
        assert 'type="text" name="enabled_skills"' not in resp.text

    def test_enabled_skill_is_checked(self) -> None:
        agent = _make_agent()
        agent.enabled_skills = ["web_search"]
        resp = _get_page(agent, ["web_search", "read_memory"])
        norm = " ".join(resp.text.split())
        # web_search is checked, read_memory is not
        assert 'value="web_search" checked>' in norm
        assert 'value="read_memory" checked>' not in norm

    def test_no_skills_registered_message(self) -> None:
        agent = _make_agent()
        resp = _get_page(agent, [])
        assert "No skills are registered" in resp.text


# ---------------------------------------------------------------------------
# Master key warning banner
# ---------------------------------------------------------------------------

class TestMasterKeyBanner:
    def test_banner_shown_when_unset(self) -> None:
        agent = _make_agent()
        resp = _get_page(agent, ["web_search"], master_key=None)
        assert "PIGENTS_MASTER_KEY is not set" in resp.text

    def test_banner_hidden_when_set(self) -> None:
        agent = _make_agent()
        # A valid Fernet key isn't required just to read os.environ truthiness.
        resp = _get_page(agent, ["web_search"], master_key="dummy-key")
        assert "PIGENTS_MASTER_KEY is not set" not in resp.text


# ---------------------------------------------------------------------------
# Local Model node-host help text
# ---------------------------------------------------------------------------

class TestLocalModelHelp:
    def test_node_host_shown(self) -> None:
        agent = _make_agent()
        agent.ollama_host = "http://10.0.0.17:11434"
        resp = _get_page(agent, ["web_search"])
        assert "http://10.0.0.17:11434" in resp.text
        assert "Runs on this agent's Ollama node" in resp.text


# ---------------------------------------------------------------------------
# Saving — checkbox values round-trip, redirect to #config
# ---------------------------------------------------------------------------

class TestConfigSave:
    def _post_edit(self, agent_id: uuid.UUID, form_data) -> tuple:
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

    def test_multiple_checked_skills_saved(self) -> None:
        agent_id = uuid.uuid4()
        # Multiple values under the same key, as a checkbox group submits.
        resp, captured = self._post_edit(agent_id, {
            "role": "worker",
            "heartbeat_interval": "60",
            "enabled_skills": ["web_search", "read_memory"],
        })
        assert resp.status_code == 303
        assert captured.get("enabled_skills") == ["web_search", "read_memory"]

    def test_no_skills_checked_saves_empty(self) -> None:
        agent_id = uuid.uuid4()
        resp, captured = self._post_edit(agent_id, {
            "role": "worker",
            "heartbeat_interval": "60",
        })
        assert resp.status_code == 303
        assert captured.get("enabled_skills") == []

    def test_legacy_comma_string_still_parsed(self) -> None:
        agent_id = uuid.uuid4()
        resp, captured = self._post_edit(agent_id, {
            "role": "worker",
            "heartbeat_interval": "60",
            "enabled_skills": "web_search, read_memory",
        })
        assert resp.status_code == 303
        assert captured.get("enabled_skills") == ["web_search", "read_memory"]

    def test_redirect_returns_to_config_tab(self) -> None:
        agent_id = uuid.uuid4()
        resp, _ = self._post_edit(agent_id, {
            "role": "worker",
            "heartbeat_interval": "60",
        })
        assert resp.status_code == 303
        assert resp.headers["location"] == f"/agents/{agent_id}#config"
