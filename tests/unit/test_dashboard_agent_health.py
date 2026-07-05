"""P7-02: Dashboard agent health indicator.

Tests _compute_health logic and the /api/agents HTMX fragment.
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from pigents.dashboard.helpers import compute_health as _compute_health

# ---------------------------------------------------------------------------
# Unit tests — _compute_health (no DB, no HTTP)
# ---------------------------------------------------------------------------


class TestComputeHealth:
    def test_none_heartbeat_is_offline(self) -> None:
        assert _compute_health(None, 60) == "offline"

    def test_recent_heartbeat_is_online(self) -> None:
        # 30s ago with 60s interval → cutoff is 120s → online
        recent = datetime.now(UTC) - timedelta(seconds=30)
        assert _compute_health(recent, 60) == "online"

    def test_stale_heartbeat_is_offline(self) -> None:
        # 200s ago with 60s interval → cutoff is 120s → offline
        stale = datetime.now(UTC) - timedelta(seconds=200)
        assert _compute_health(stale, 60) == "offline"

    def test_just_inside_cutoff_is_online(self) -> None:
        # 1s before the 2x cutoff → online
        just_inside = datetime.now(UTC) - timedelta(seconds=119)
        assert _compute_health(just_inside, 60) == "online"

    def test_just_outside_cutoff_is_offline(self) -> None:
        # 1s past the 2x cutoff → offline
        just_outside = datetime.now(UTC) - timedelta(seconds=121)
        assert _compute_health(just_outside, 60) == "offline"

    def test_short_interval_online(self) -> None:
        # 5s interval → cutoff is 10s; 4s ago → online
        recent = datetime.now(UTC) - timedelta(seconds=4)
        assert _compute_health(recent, 5) == "online"

    def test_short_interval_offline(self) -> None:
        # 5s interval → cutoff is 10s; 15s ago → offline
        stale = datetime.now(UTC) - timedelta(seconds=15)
        assert _compute_health(stale, 5) == "offline"


# ---------------------------------------------------------------------------
# HTTP fragment test — /api/agents renders health badges
# ---------------------------------------------------------------------------


def _make_mock_agent(
    agent_id: str = "aaaaaaaa-0000-0000-0000-000000000001",
    name: str = "dennis",
    role: str = "coordinator",
    status: str = "idle",
    last_heartbeat_at: datetime | None = None,
    heartbeat_interval: int = 60,
    health: str = "online",
) -> dict:
    return {
        "id": agent_id,
        "name": name,
        "role": role,
        "status": status,
        "last_heartbeat_at": last_heartbeat_at,
        "heartbeat_interval": heartbeat_interval,
        "health": health,
    }


@pytest.fixture()
def mock_dashboard():
    """Patch state.session_factory and the agents-router _query_agents so no real DB is needed."""
    import pigents.dashboard.app as dashboard_app

    # Minimal mock factory that satisfies _get_factory() without a real DB
    mock_session = AsyncMock()
    mock_session.__aenter__ = AsyncMock(return_value=mock_session)
    mock_session.__aexit__ = AsyncMock(return_value=False)

    mock_factory = MagicMock(return_value=mock_session)
    dashboard_app.state.session_factory = mock_factory
    yield dashboard_app
    dashboard_app.state.session_factory = None


def test_agents_fragment_online_badge(mock_dashboard) -> None:
    """Online agent renders badge-online in the /api/agents fragment."""
    from starlette.testclient import TestClient

    now = datetime.now(UTC)
    agents = [_make_mock_agent(last_heartbeat_at=now - timedelta(seconds=30), health="online")]
    counts: dict = {}

    with patch("pigents.dashboard.routers.agents._query_agents", new=AsyncMock(return_value=(agents, counts))):
        client = TestClient(mock_dashboard.app, raise_server_exceptions=True)
        resp = client.get("/api/agents")

    assert resp.status_code == 200
    assert "badge-online" in resp.text
    assert "online" in resp.text


def test_agents_fragment_offline_badge(mock_dashboard) -> None:
    """Offline agent (stale heartbeat) renders badge-offline in the /api/agents fragment."""
    from starlette.testclient import TestClient

    stale = datetime.now(UTC) - timedelta(seconds=300)
    agents = [_make_mock_agent(last_heartbeat_at=stale, health="offline")]
    counts: dict = {}

    with patch("pigents.dashboard.routers.agents._query_agents", new=AsyncMock(return_value=(agents, counts))):
        client = TestClient(mock_dashboard.app, raise_server_exceptions=True)
        resp = client.get("/api/agents")

    assert resp.status_code == 200
    assert "badge-offline" in resp.text


def test_agents_fragment_no_heartbeat(mock_dashboard) -> None:
    """Agent with no heartbeat at all renders badge-offline."""
    from starlette.testclient import TestClient

    agents = [_make_mock_agent(last_heartbeat_at=None, health="offline")]
    counts: dict = {}

    with patch("pigents.dashboard.routers.agents._query_agents", new=AsyncMock(return_value=(agents, counts))):
        client = TestClient(mock_dashboard.app, raise_server_exceptions=True)
        resp = client.get("/api/agents")

    assert resp.status_code == 200
    assert "badge-offline" in resp.text


def test_agents_fragment_htmx_trigger_present(mock_dashboard) -> None:
    """The fragment table includes hx-trigger for 30s auto-refresh."""
    from starlette.testclient import TestClient

    agents: list = []
    counts: dict = {}

    with patch("pigents.dashboard.routers.agents._query_agents", new=AsyncMock(return_value=(agents, counts))):
        client = TestClient(mock_dashboard.app, raise_server_exceptions=True)
        resp = client.get("/api/agents")

    assert resp.status_code == 200
    assert "every 30s" in resp.text
    assert 'hx-get="/api/agents"' in resp.text
