"""T-E03: Live overview — enriched agent grid + cluster strip.

Covers the formatting helpers, the Ollama reachability cache, and the two new
HTMX fragments (/api/overview/agents and /api/overview/cluster).
"""
from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from pigents.dashboard.helpers import fmt_duration as _fmt_duration
from pigents.dashboard.helpers import fmt_ms as _fmt_ms

# ---------------------------------------------------------------------------
# Unit tests — formatting helpers (no DB, no HTTP)
# ---------------------------------------------------------------------------


class TestFmtDuration:
    def test_none(self) -> None:
        assert _fmt_duration(None) is None

    def test_seconds(self) -> None:
        assert _fmt_duration(45) == "45s"

    def test_minutes_and_seconds(self) -> None:
        assert _fmt_duration(125) == "2m 5s"

    def test_exact_minute(self) -> None:
        assert _fmt_duration(60) == "1m 0s"


class TestFmtMs:
    def test_none(self) -> None:
        assert _fmt_ms(None) is None

    def test_sub_second(self) -> None:
        assert _fmt_ms(850) == "850ms"

    def test_seconds(self) -> None:
        assert _fmt_ms(32100) == "32.1s"


# ---------------------------------------------------------------------------
# Ollama reachability cache
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_ollama_reachable_caches_result() -> None:
    from pigents.dashboard import ollama_probe

    ollama_probe._reach_cache.clear()
    fake_client = MagicMock()
    fake_client.list = AsyncMock(return_value=MagicMock())

    with patch.object(ollama_probe._ollama, "AsyncClient", return_value=fake_client):
        first = await ollama_probe.ollama_reachable("http://node:11434")
        second = await ollama_probe.ollama_reachable("http://node:11434")

    assert first is True
    assert second is True
    # Second call served from cache — list() probed only once.
    assert fake_client.list.await_count == 1


@pytest.mark.asyncio
async def test_ollama_reachable_unreachable_is_false() -> None:
    from pigents.dashboard import ollama_probe

    ollama_probe._reach_cache.clear()
    fake_client = MagicMock()
    fake_client.list = AsyncMock(side_effect=ConnectionError("nope"))

    with patch.object(ollama_probe._ollama, "AsyncClient", return_value=fake_client):
        assert await ollama_probe.ollama_reachable("http://dead:11434") is False


# ---------------------------------------------------------------------------
# HTTP fragment tests
# ---------------------------------------------------------------------------


@pytest.fixture()
def mock_dashboard():
    import pigents.dashboard.app as dashboard_app

    mock_session = AsyncMock()
    mock_session.__aenter__ = AsyncMock(return_value=mock_session)
    mock_session.__aexit__ = AsyncMock(return_value=False)
    dashboard_app.state.session_factory = MagicMock(return_value=mock_session)
    yield dashboard_app
    dashboard_app.state.session_factory = None


def test_overview_agents_fragment_renders_enriched_card(mock_dashboard) -> None:
    from starlette.testclient import TestClient

    agents = [{
        "id": "aaaaaaaa-0000-0000-0000-000000000001",
        "name": "dennis",
        "initials": "DE",
        "health": "busy",
        "heartbeat_delta": "5s ago",
        "current_task": "summarise the backlog",
        "seconds_in_state": "2m 5s",
        "last_response": "32.1s",
        "local_tokens": 1200,
        "cloud_tokens": 340,
    }]

    with patch("pigents.dashboard.routers.overview._query_agent_grid", new=AsyncMock(return_value=agents)):
        client = TestClient(mock_dashboard.app, raise_server_exceptions=True)
        resp = client.get("/api/overview/agents")

    assert resp.status_code == 200
    # Self-refresh wiring
    assert 'hx-get="/api/overview/agents"' in resp.text
    assert "every 10s" in resp.text
    # Enriched fields
    assert "2m 5s" in resp.text
    assert "32.1s" in resp.text
    assert "1200L / 340C" in resp.text
    assert "summarise the backlog" in resp.text
    assert "badge-busy" in resp.text


def test_overview_cluster_fragment_renders_nodes(mock_dashboard) -> None:
    from starlette.testclient import TestClient

    cluster = {
        "pending": 4,
        "in_progress": 2,
        "nodes": [
            {"host": "http://10.0.0.16:11434", "reachable": True},
            {"host": "http://10.0.0.17:11434", "reachable": False},
        ],
    }

    with patch("pigents.dashboard.routers.overview._query_cluster_strip", new=AsyncMock(return_value=cluster)):
        client = TestClient(mock_dashboard.app, raise_server_exceptions=True)
        resp = client.get("/api/overview/cluster")

    assert resp.status_code == 200
    assert 'hx-get="/api/overview/cluster"' in resp.text
    assert "every 30s" in resp.text
    assert "node-up" in resp.text
    assert "node-down" in resp.text
    assert "10.0.0.16:11434" in resp.text
