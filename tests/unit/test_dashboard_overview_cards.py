"""P10-08 — Overview page redesign: stat cards + agent quick-status grid."""
from __future__ import annotations

import uuid
from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------

def _agent_row(
    *,
    name: str = "dennis",
    status: str = "online",
    last_heartbeat_at: datetime | None = None,
    heartbeat_interval: int = 60,
    current_task_payload: dict | None = None,
    current_task_started_at: datetime | None = None,
    last_response_time_ms: float | None = None,
) -> dict:
    return {
        "id": uuid.uuid4(),
        "name": name,
        "status": status,
        "last_heartbeat_at": last_heartbeat_at,
        "heartbeat_interval": heartbeat_interval,
        "current_task_payload": current_task_payload,
        "current_task_started_at": current_task_started_at,
        "last_response_time_ms": last_response_time_ms,
    }


def _setup_dashboard(rows: list[dict]):
    import pigents.dashboard.app as app

    mock_session = MagicMock()
    mock_session.__aenter__ = AsyncMock(return_value=mock_session)
    mock_session.__aexit__ = AsyncMock(return_value=False)

    async def _execute(*_a, **_kw):
        result = MagicMock()
        result.mappings.return_value.all.return_value = rows
        result.scalar_one.return_value = len(rows)
        result.scalar_one_or_none.return_value = len(rows) or None
        return result

    mock_session.execute = _execute
    app.state.session_factory = MagicMock(return_value=mock_session)
    return app


# ---------------------------------------------------------------------------
# _time_delta helper
# ---------------------------------------------------------------------------

class TestTimeDelta:
    def test_none_returns_never(self):
        from pigents.dashboard.helpers import time_delta as _time_delta
        assert _time_delta(None) == "never"

    def test_seconds_ago(self):
        from datetime import timedelta

        from pigents.dashboard.helpers import time_delta as _time_delta
        dt = datetime.now(UTC) - timedelta(seconds=30)
        assert _time_delta(dt).endswith("s ago")

    def test_minutes_ago(self):
        from datetime import timedelta

        from pigents.dashboard.helpers import time_delta as _time_delta
        dt = datetime.now(UTC) - timedelta(minutes=5)
        assert _time_delta(dt) == "5m ago"

    def test_hours_ago(self):
        from datetime import timedelta

        from pigents.dashboard.helpers import time_delta as _time_delta
        dt = datetime.now(UTC) - timedelta(hours=2)
        assert _time_delta(dt) == "2h ago"

    def test_days_ago(self):
        from datetime import timedelta

        from pigents.dashboard.helpers import time_delta as _time_delta
        dt = datetime.now(UTC) - timedelta(days=3)
        assert _time_delta(dt) == "3d ago"


# ---------------------------------------------------------------------------
# _compute_stat helper
# ---------------------------------------------------------------------------

class TestComputeStat:
    def _make_session(self, scalar_value: int):
        session = MagicMock()
        async def _execute(*_a, **_kw):
            r = MagicMock()
            r.scalar_one.return_value = scalar_value
            return r
        session.execute = _execute
        return session

    def test_unknown_metric_returns_zero(self):
        import asyncio

        from pigents.dashboard.routers.overview import compute_stat as _compute_stat
        session = self._make_session(99)
        result = asyncio.run(_compute_stat(session, "unknown_metric"))
        assert result == 0

    def test_known_metric_returns_value(self):
        import asyncio

        from pigents.dashboard.routers.overview import compute_stat as _compute_stat
        session = self._make_session(7)
        result = asyncio.run(_compute_stat(session, "tasks_pending"))
        assert result == 7


# ---------------------------------------------------------------------------
# GET / — overview page
# ---------------------------------------------------------------------------

class TestOverviewPage:
    def test_overview_returns_200(self):
        from starlette.testclient import TestClient
        dashboard = _setup_dashboard([])
        try:
            client = TestClient(dashboard.app, raise_server_exceptions=True)
            resp = client.get("/")
        finally:
            dashboard.state.session_factory = None
        assert resp.status_code == 200

    def test_overview_shows_stat_card_labels(self):
        from starlette.testclient import TestClient
        dashboard = _setup_dashboard([])
        try:
            client = TestClient(dashboard.app, raise_server_exceptions=True)
            resp = client.get("/")
        finally:
            dashboard.state.session_factory = None
        html = resp.text
        assert "Agents Online" in html
        assert "Agents Offline" in html
        assert "Tasks Pending" in html
        assert "Tasks In Progress" in html
        assert "Completed Today" in html
        assert "Failed Today" in html

    def test_overview_stat_cards_use_htmx_polling(self):
        from starlette.testclient import TestClient
        dashboard = _setup_dashboard([])
        try:
            client = TestClient(dashboard.app, raise_server_exceptions=True)
            resp = client.get("/")
        finally:
            dashboard.state.session_factory = None
        html = resp.text
        assert 'hx-get="/api/stats/agents_online"' in html
        assert 'every 30s' in html

    def test_overview_shows_agent_name(self):
        from starlette.testclient import TestClient
        rows = [_agent_row(name="charlie")]
        dashboard = _setup_dashboard(rows)
        try:
            client = TestClient(dashboard.app, raise_server_exceptions=True)
            resp = client.get("/")
        finally:
            dashboard.state.session_factory = None
        assert "charlie" in resp.text

    def test_overview_agent_card_links_to_detail(self):
        from starlette.testclient import TestClient
        agent_id = uuid.uuid4()
        rows = [{
            "id": agent_id,
            "name": "mac",
            "status": "online",
            "last_heartbeat_at": None,
            "heartbeat_interval": 60,
            "current_task_payload": None,
            "current_task_started_at": None,
            "last_response_time_ms": None,
        }]
        dashboard = _setup_dashboard(rows)
        try:
            client = TestClient(dashboard.app, raise_server_exceptions=True)
            resp = client.get("/")
        finally:
            dashboard.state.session_factory = None
        assert f'/agents/{agent_id}' in resp.text

    def test_overview_shows_idle_when_no_task(self):
        from starlette.testclient import TestClient
        rows = [_agent_row(name="mac", status="online", current_task_payload=None)]
        dashboard = _setup_dashboard(rows)
        try:
            client = TestClient(dashboard.app, raise_server_exceptions=True)
            resp = client.get("/")
        finally:
            dashboard.state.session_factory = None
        assert "Idle" in resp.text

    def test_overview_shows_task_description(self):
        from starlette.testclient import TestClient
        rows = [_agent_row(name="mac", current_task_payload={"description": "summarise logs"})]
        dashboard = _setup_dashboard(rows)
        try:
            client = TestClient(dashboard.app, raise_server_exceptions=True)
            resp = client.get("/")
        finally:
            dashboard.state.session_factory = None
        assert "summarise logs" in resp.text

    def test_overview_empty_agent_list(self):
        from starlette.testclient import TestClient
        dashboard = _setup_dashboard([])
        try:
            client = TestClient(dashboard.app, raise_server_exceptions=True)
            resp = client.get("/")
        finally:
            dashboard.state.session_factory = None
        assert resp.status_code == 200
        assert "No agents registered yet" in resp.text

    def test_overview_busy_agent_shows_task_and_badge(self):
        from datetime import timedelta

        from starlette.testclient import TestClient
        heartbeat = datetime.now(UTC) - timedelta(seconds=10)
        rows = [_agent_row(
            name="mac",
            status="busy",
            last_heartbeat_at=heartbeat,
            heartbeat_interval=60,
            current_task_payload={"description": "analysing logs"},
        )]
        dashboard = _setup_dashboard(rows)
        try:
            client = TestClient(dashboard.app, raise_server_exceptions=True)
            resp = client.get("/")
        finally:
            dashboard.state.session_factory = None
        assert "analysing logs" in resp.text
        assert "badge-busy" in resp.text

    def test_overview_online_agent_shows_idle_and_badge(self):
        from datetime import timedelta

        from starlette.testclient import TestClient
        heartbeat = datetime.now(UTC) - timedelta(seconds=10)
        rows = [_agent_row(
            name="charlie",
            status="online",
            last_heartbeat_at=heartbeat,
            heartbeat_interval=60,
            current_task_payload=None,
        )]
        dashboard = _setup_dashboard(rows)
        try:
            client = TestClient(dashboard.app, raise_server_exceptions=True)
            resp = client.get("/")
        finally:
            dashboard.state.session_factory = None
        assert "Idle" in resp.text
        assert "badge-online" in resp.text

    def test_overview_stale_heartbeat_overrides_db_status_to_offline(self):
        from datetime import timedelta

        from starlette.testclient import TestClient
        old_heartbeat = datetime.now(UTC) - timedelta(minutes=10)
        rows = [_agent_row(
            name="dennis",
            status="busy",
            last_heartbeat_at=old_heartbeat,
            heartbeat_interval=60,
            current_task_payload={"description": "some task"},
        )]
        dashboard = _setup_dashboard(rows)
        try:
            client = TestClient(dashboard.app, raise_server_exceptions=True)
            resp = client.get("/")
        finally:
            dashboard.state.session_factory = None
        assert "badge-offline" in resp.text

    def test_overview_busy_task_description_truncated_to_60_chars(self):
        from datetime import timedelta

        from starlette.testclient import TestClient
        heartbeat = datetime.now(UTC) - timedelta(seconds=5)
        long_desc = "A" * 80
        rows = [_agent_row(
            name="mac",
            status="busy",
            last_heartbeat_at=heartbeat,
            heartbeat_interval=60,
            current_task_payload={"description": long_desc},
        )]
        dashboard = _setup_dashboard(rows)
        try:
            client = TestClient(dashboard.app, raise_server_exceptions=True)
            resp = client.get("/")
        finally:
            dashboard.state.session_factory = None
        assert "A" * 60 in resp.text
        assert "A" * 61 not in resp.text


# ---------------------------------------------------------------------------
# GET /api/stats/{metric}
# ---------------------------------------------------------------------------

class TestStatsFragment:
    def _setup_stat(self, scalar_value: int):
        import pigents.dashboard.app as app

        mock_session = MagicMock()
        mock_session.__aenter__ = AsyncMock(return_value=mock_session)
        mock_session.__aexit__ = AsyncMock(return_value=False)

        async def _execute(*_a, **_kw):
            r = MagicMock()
            r.scalar_one.return_value = scalar_value
            return r

        mock_session.execute = _execute
        app.state.session_factory = MagicMock(return_value=mock_session)
        return app

    def test_stat_returns_200(self):
        from starlette.testclient import TestClient
        dashboard = self._setup_stat(3)
        try:
            client = TestClient(dashboard.app, raise_server_exceptions=True)
            resp = client.get("/api/stats/tasks_pending")
        finally:
            dashboard.state.session_factory = None
        assert resp.status_code == 200

    def test_stat_returns_integer_text(self):
        from starlette.testclient import TestClient
        dashboard = self._setup_stat(5)
        try:
            client = TestClient(dashboard.app, raise_server_exceptions=True)
            resp = client.get("/api/stats/tasks_pending")
        finally:
            dashboard.state.session_factory = None
        assert resp.text.strip() == "5"

    def test_stat_unknown_metric_returns_zero(self):
        from starlette.testclient import TestClient
        dashboard = self._setup_stat(99)
        try:
            client = TestClient(dashboard.app, raise_server_exceptions=True)
            resp = client.get("/api/stats/nonexistent_metric")
        finally:
            dashboard.state.session_factory = None
        assert resp.status_code == 200
        assert resp.text.strip() == "0"

    def test_all_valid_metrics_return_200(self):
        from starlette.testclient import TestClient
        metrics = [
            "agents_online", "agents_offline",
            "tasks_pending", "tasks_in_progress",
            "tasks_completed_today", "tasks_failed_today",
        ]
        dashboard = self._setup_stat(0)
        try:
            client = TestClient(dashboard.app, raise_server_exceptions=True)
            for m in metrics:
                resp = client.get(f"/api/stats/{m}")
                assert resp.status_code == 200, f"Failed for metric: {m}"
        finally:
            dashboard.state.session_factory = None


# ---------------------------------------------------------------------------
# GET /agents — agents list page still exists
# ---------------------------------------------------------------------------

class TestAgentsListPage:
    def test_agents_list_returns_200(self):
        from starlette.testclient import TestClient

        import pigents.dashboard.app as app

        mock_session = MagicMock()
        mock_session.__aenter__ = AsyncMock(return_value=mock_session)
        mock_session.__aexit__ = AsyncMock(return_value=False)

        async def _execute(*_a, **_kw):
            result = MagicMock()
            result.mappings.return_value.all.return_value = []
            result.scalar_one.return_value = 0
            return result

        mock_session.execute = _execute
        app.state.session_factory = MagicMock(return_value=mock_session)
        try:
            client = TestClient(app.app, raise_server_exceptions=True)
            resp = client.get("/agents")
        finally:
            app.state.session_factory = None
        assert resp.status_code == 200
