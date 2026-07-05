"""P8-05 — GET /messages returns 200 and lists Message rows (DSH-04)."""
from __future__ import annotations

import uuid
from datetime import UTC, datetime
from types import ModuleType
from unittest.mock import AsyncMock, MagicMock


def _make_msg(
    *,
    direction: str = "inbound",
    platform: str | None = "slack",
    from_name: str | None = "dennis",
    to_name: str | None = "mac",
    text: str = "hello world",
    delivered_at: datetime | None = None,
) -> dict:
    return {
        "id": uuid.uuid4(),
        "source": "human" if direction == "inbound" else "agent",
        "direction": direction,
        "platform": platform,
        "content": {"text": text},
        "delivered_at": delivered_at,
        "created_at": datetime.now(UTC),
        "from_agent_name": from_name,
        "to_agent_name": to_name,
    }


class FakeMappings:
    """Minimal stand-in for SQLAlchemy MappingResult."""

    def __init__(self, rows: list[dict]) -> None:
        self._rows = rows

    def all(self) -> list[dict]:
        return self._rows


class FakeResult:
    def __init__(self, rows: list[dict]) -> None:
        self._rows = rows

    def mappings(self) -> FakeMappings:
        return FakeMappings(self._rows)


def _mock_execute_factory(rows: list[dict]):  # type: ignore[type-arg]
    async def _execute(*_args, **_kwargs) -> FakeResult:
        return FakeResult(rows)
    return _execute


class TestMessagesPage:
    def _setup_dashboard(self, rows: list[dict]) -> ModuleType:
        import pigents.dashboard.app as dashboard_app

        mock_session = MagicMock()
        mock_session.__aenter__ = AsyncMock(return_value=mock_session)
        mock_session.__aexit__ = AsyncMock(return_value=False)
        mock_session.execute = _mock_execute_factory(rows)

        mock_factory = MagicMock(return_value=mock_session)
        dashboard_app.state.session_factory = mock_factory
        return dashboard_app

    def test_messages_page_returns_200(self) -> None:
        from starlette.testclient import TestClient

        rows = [_make_msg()]
        dashboard_app = self._setup_dashboard(rows)
        try:
            client = TestClient(dashboard_app.app, raise_server_exceptions=True)
            resp = client.get("/messages")
        finally:
            dashboard_app.state.session_factory = None

        assert resp.status_code == 200

    def test_messages_page_shows_message_text(self) -> None:
        from starlette.testclient import TestClient

        rows = [_make_msg(text="test message content")]
        dashboard_app = self._setup_dashboard(rows)
        try:
            client = TestClient(dashboard_app.app, raise_server_exceptions=True)
            resp = client.get("/messages")
        finally:
            dashboard_app.state.session_factory = None

        assert "test message content" in resp.text

    def test_messages_page_shows_agent_names(self) -> None:
        from starlette.testclient import TestClient

        rows = [_make_msg(from_name="dennis", to_name="mac")]
        dashboard_app = self._setup_dashboard(rows)
        try:
            client = TestClient(dashboard_app.app, raise_server_exceptions=True)
            resp = client.get("/messages")
        finally:
            dashboard_app.state.session_factory = None

        assert "dennis" in resp.text
        assert "mac" in resp.text

    def test_messages_page_empty(self) -> None:
        from starlette.testclient import TestClient

        dashboard_app = self._setup_dashboard([])
        try:
            client = TestClient(dashboard_app.app, raise_server_exceptions=True)
            resp = client.get("/messages")
        finally:
            dashboard_app.state.session_factory = None

        assert resp.status_code == 200
        assert "No messages found" in resp.text

    def test_messages_page_direction_filter_param(self) -> None:
        """Filter params are accepted without error."""
        from starlette.testclient import TestClient

        rows = [_make_msg(direction="outbound")]
        dashboard_app = self._setup_dashboard(rows)
        try:
            client = TestClient(dashboard_app.app, raise_server_exceptions=True)
            resp = client.get("/messages?direction=outbound")
        finally:
            dashboard_app.state.session_factory = None

        assert resp.status_code == 200

    def test_messages_page_platform_filter_param(self) -> None:
        """Platform filter param is accepted without error."""
        from starlette.testclient import TestClient

        rows = [_make_msg(platform="slack")]
        dashboard_app = self._setup_dashboard(rows)
        try:
            client = TestClient(dashboard_app.app, raise_server_exceptions=True)
            resp = client.get("/messages?platform=slack")
        finally:
            dashboard_app.state.session_factory = None

        assert resp.status_code == 200

    def test_messages_nav_link_present(self) -> None:
        """The nav bar must contain a link to /messages."""
        from starlette.testclient import TestClient

        dashboard_app = self._setup_dashboard([])
        try:
            client = TestClient(dashboard_app.app, raise_server_exceptions=True)
            resp = client.get("/messages")
        finally:
            dashboard_app.state.session_factory = None

        assert 'href="/messages"' in resp.text
