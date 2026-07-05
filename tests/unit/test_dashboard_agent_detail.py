"""P10-09 — Agent detail page tabbed redesign + instruction file PATCH endpoint."""
from __future__ import annotations

import uuid
from unittest.mock import AsyncMock, MagicMock

# ---------------------------------------------------------------------------
# Mock helpers
# ---------------------------------------------------------------------------

def _make_agent(agent_id: uuid.UUID | None = None) -> MagicMock:
    a = MagicMock()
    a.id = agent_id or uuid.uuid4()
    a.name = "dennis"
    a.role = "coordinator"
    a.heartbeat_interval = 60
    a.cloud_provider = None
    a.cloud_model = None
    a.cloud_api_key_encrypted = None
    a.enabled_skills = []
    a.local_model = None
    a.local_context_budget = None
    return a


class _ScalarsWrapper:
    def __init__(self, items: list) -> None:
        self._items = items

    def all(self) -> list:
        return self._items

    def scalars(self) -> _ScalarsWrapper:
        return self


class _MappingsResult:
    def __init__(self, rows: list[dict]) -> None:
        self._rows = rows

    def one(self) -> dict:
        return self._rows[0]


class _FakeResult:
    def __init__(self, scalar=None, scalars=None, mapping_row=None) -> None:
        self._scalar = scalar
        self._scalars_items = scalars or []
        self._mapping_row = mapping_row or {"local_tokens": 0, "cloud_tokens": 0}

    def scalar_one_or_none(self):
        return self._scalar

    def scalars(self) -> _ScalarsWrapper:
        return _ScalarsWrapper(self._scalars_items)

    def mappings(self) -> _MappingsResult:
        return _MappingsResult([self._mapping_row])


def _setup_dashboard(agent: MagicMock, instructions: dict[str, str] | None = None):
    import pigents.dashboard.app as app

    mock_session = MagicMock()
    mock_session.__aenter__ = AsyncMock(return_value=mock_session)
    mock_session.__aexit__ = AsyncMock(return_value=False)

    call_count = [0]

    async def _execute(*_a, **_kw):
        i = call_count[0]
        call_count[0] += 1
        if i == 0:
            return _FakeResult(scalar=agent)       # agent lookup
        if i == 1:
            return _FakeResult(scalars=[])         # memory rows
        if i == 2:
            return _FakeResult(scalars=[])         # skills rows
        if i == 3:
            return _FakeResult(mapping_row={"local_tokens": 10, "cloud_tokens": 5})  # token row
        if i == 4:
            return _FakeResult(scalars=[])         # bot identity rows
        if i == 5:
            # instruction files
            rows = []
            for filename, content in (instructions or {}).items():
                row = MagicMock()
                row.filename = filename
                row.content = content
                rows.append(row)
            return _FakeResult(scalars=rows)
        # i == 6 — chat history (P12-01)
        return _FakeResult(scalars=[])

    mock_session.execute = _execute
    app.state.session_factory = MagicMock(return_value=mock_session)
    return app


# ---------------------------------------------------------------------------
# Agent detail page — renders tabs
# ---------------------------------------------------------------------------

class TestAgentDetailTabLayout:
    def test_config_tab_present(self):
        from starlette.testclient import TestClient
        agent = _make_agent()
        app = _setup_dashboard(agent)
        client = TestClient(app.app, raise_server_exceptions=True)
        resp = client.get(f"/agents/{agent.id}")
        assert resp.status_code == 200
        body = resp.text
        assert 'data-tab="config"' in body
        assert 'data-tab="instructions"' in body
        assert 'data-tab="memory"' in body
        assert 'data-tab="bot"' in body

    def test_tab_panels_present(self):
        from starlette.testclient import TestClient
        agent = _make_agent()
        app = _setup_dashboard(agent)
        client = TestClient(app.app, raise_server_exceptions=True)
        resp = client.get(f"/agents/{agent.id}")
        body = resp.text
        assert 'id="tab-config"' in body
        assert 'id="tab-instructions"' in body
        assert 'id="tab-memory"' in body
        assert 'id="tab-bot"' in body

    def test_instruction_textareas_rendered(self):
        from starlette.testclient import TestClient
        agent = _make_agent()
        app = _setup_dashboard(agent, instructions={"persona.md": "You are Dennis."})
        client = TestClient(app.app, raise_server_exceptions=True)
        resp = client.get(f"/agents/{agent.id}")
        body = resp.text
        assert "persona.md" in body
        assert "You are Dennis." in body
        # All 4 canonical files should appear
        for fname in ("persona.md", "behavior.md", "memory.md", "skills.md"):
            assert fname in body

    def test_htmx_patch_attrs_on_instruction_forms(self):
        from starlette.testclient import TestClient
        agent = _make_agent()
        app = _setup_dashboard(agent)
        client = TestClient(app.app, raise_server_exceptions=True)
        resp = client.get(f"/agents/{agent.id}")
        body = resp.text
        assert "hx-patch=" in body
        assert "/api/agents/" in body
        assert "/instructions/" in body

    def test_hash_tab_js_present(self):
        from starlette.testclient import TestClient
        agent = _make_agent()
        app = _setup_dashboard(agent)
        client = TestClient(app.app, raise_server_exceptions=True)
        resp = client.get(f"/agents/{agent.id}")
        body = resp.text
        assert "activateTab" in body
        assert "location.hash" in body


# ---------------------------------------------------------------------------
# PATCH /api/agents/{id}/instructions/{filename}
# ---------------------------------------------------------------------------

class TestInstructionFilePatch:
    def _make_patch_app(self, existing_content: str | None = None):
        import pigents.dashboard.app as app

        mock_session = MagicMock()
        mock_session.__aenter__ = AsyncMock(return_value=mock_session)
        mock_session.__aexit__ = AsyncMock(return_value=False)
        mock_session.add = MagicMock()
        mock_session.commit = AsyncMock()

        if existing_content is not None:
            existing_row = MagicMock()
            existing_row.content = existing_content
        else:
            existing_row = None

        async def _execute(*_a, **_kw):
            result = MagicMock()
            result.scalar_one_or_none.return_value = existing_row
            return result

        mock_session.execute = _execute
        app.state.session_factory = MagicMock(return_value=mock_session)
        return app, mock_session

    def test_patch_creates_new_file(self):
        from starlette.testclient import TestClient
        agent_id = uuid.uuid4()
        app, session = self._make_patch_app(existing_content=None)
        client = TestClient(app.app, raise_server_exceptions=True)
        resp = client.patch(
            f"/api/agents/{agent_id}/instructions/persona.md",
            data={"content": "You are Dennis, a coordinator."},
        )
        assert resp.status_code == 200
        assert "Saved" in resp.text
        session.add.assert_called_once()
        session.commit.assert_awaited_once()

    def test_patch_updates_existing_file(self):
        from starlette.testclient import TestClient
        agent_id = uuid.uuid4()
        app, session = self._make_patch_app(existing_content="Old content.")
        client = TestClient(app.app, raise_server_exceptions=True)
        resp = client.patch(
            f"/api/agents/{agent_id}/instructions/behavior.md",
            data={"content": "New behavior."},
        )
        assert resp.status_code == 200
        assert "Saved" in resp.text
        session.add.assert_not_called()
        session.commit.assert_awaited_once()

    def test_patch_rejects_unknown_filename(self):
        from starlette.testclient import TestClient
        agent_id = uuid.uuid4()
        app, _ = self._make_patch_app()
        client = TestClient(app.app, raise_server_exceptions=True)
        resp = client.patch(
            f"/api/agents/{agent_id}/instructions/../../etc/passwd",
            data={"content": "malicious"},
        )
        assert resp.status_code in (400, 404)  # path normalized away or rejected

    def test_patch_returns_saved_badge(self):
        from starlette.testclient import TestClient
        agent_id = uuid.uuid4()
        app, _ = self._make_patch_app(existing_content=None)
        client = TestClient(app.app, raise_server_exceptions=True)
        resp = client.patch(
            f"/api/agents/{agent_id}/instructions/skills.md",
            data={"content": "web_search"},
        )
        assert resp.status_code == 200
        assert "badge" in resp.text
        assert "Saved" in resp.text
