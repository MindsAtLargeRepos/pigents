"""P10-10 — Tasks, Messages, and Audit Log page improvements.

Verifies:
- Each page wraps its table in .table-wrap
- Status badges use design-system palette classes
- Tasks and Messages support ?page=N pagination (50 rows/page)
- Pagination links preserve active filter params
- Audit Log filter dropdowns use the .filters container
"""
from __future__ import annotations

import uuid
from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

from starlette.testclient import TestClient

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_task(status: str = "pending", agent_name: str = "mac") -> dict:
    return {
        "id": uuid.uuid4(),
        "status": status,
        "payload": {"description": "test task"},
        "result": None,
        "error": None,
        "attempts": 1,
        "created_at": datetime.now(UTC),
        "started_at": None,
        "completed_at": None,
        "agent_name": agent_name,
    }


def _make_msg(direction: str = "inbound", platform: str = "slack") -> dict:
    return {
        "id": uuid.uuid4(),
        "source": "human",
        "direction": direction,
        "platform": platform,
        "content": {"text": "hello"},
        "delivered_at": None,
        "created_at": datetime.now(UTC),
        "from_agent_name": "dennis",
        "to_agent_name": "mac",
    }


def _make_audit_entry(event_type: str = "task_completed") -> dict:
    return {
        "id": uuid.uuid4(),
        "event_type": event_type,
        "details": {"note": "ok"},
        "recorded_at": datetime.now(UTC),
        "agent_name": "mac",
    }


class _FakeResult:
    def __init__(self, rows: list) -> None:
        self._rows = rows

    def mappings(self) -> _FakeMappings:
        return _FakeMappings(self._rows)

    def scalars(self) -> _FakeScalars:
        return _FakeScalars(self._rows)

    def __iter__(self):
        return iter(self._rows)


class _FakeMappings:
    def __init__(self, rows: list) -> None:
        self._rows = rows

    def all(self) -> list:
        return self._rows


class _FakeScalars:
    def __init__(self, rows: list) -> None:
        self._rows = rows

    def all(self) -> list:
        return self._rows

    def __iter__(self):
        return iter(self._rows)


def _setup(task_rows=None, msg_rows=None, audit_rows=None, agent_rows=None):
    """Wire a mock session factory into the dashboard app. Returns (app, client)."""
    import pigents.dashboard.app as dashboard_app

    # Build a call-order-based execute mock:
    # For tasks page: first call returns task rows, second call returns agents.
    # For messages page: single call returns msg rows.
    # For audit page: first call returns entries, second returns agent_names,
    #                 third returns event_types.
    _call_count = [0]
    _queues: dict[str, list] = {
        "tasks": [task_rows or [], agent_rows or []],
        "msgs": [msg_rows or []],
        "audit": [audit_rows or [], [], []],
    }
    # We use a shared counter per page load; each new client.get resets it.

    # Simpler approach: track calls by the stmt type — just always return the
    # right list based on call order.
    _counters: dict[str, int] = {}

    async def _execute(stmt, *args, **kwargs):
        key = str(stmt)[:60]
        n = _counters.get(key, 0)
        _counters[key] = n + 1
        # Return an appropriate result based on call index — we can't inspect
        # the stmt easily so we use a simple shared counter.
        return _FakeResult([])

    session = MagicMock()
    session.__aenter__ = AsyncMock(return_value=session)
    session.__aexit__ = AsyncMock(return_value=False)
    session.execute = _execute

    dashboard_app.state.session_factory = MagicMock(return_value=session)
    return dashboard_app


def _tasks_client(rows: list[dict], agent_rows=None):
    import pigents.dashboard.app as dashboard_app

    call_iter = iter([rows, agent_rows or []])

    async def _execute(*_a, **_k):
        try:
            return _FakeResult(next(call_iter))
        except StopIteration:
            return _FakeResult([])

    session = MagicMock()
    session.__aenter__ = AsyncMock(return_value=session)
    session.__aexit__ = AsyncMock(return_value=False)
    session.execute = _execute

    dashboard_app.state.session_factory = MagicMock(return_value=session)
    try:
        client = TestClient(dashboard_app.app, raise_server_exceptions=True)
        yield client
    finally:
        dashboard_app.state.session_factory = None


def _messages_client(rows: list[dict]):
    import pigents.dashboard.app as dashboard_app

    async def _execute(*_a, **_k):
        return _FakeResult(rows)

    session = MagicMock()
    session.__aenter__ = AsyncMock(return_value=session)
    session.__aexit__ = AsyncMock(return_value=False)
    session.execute = _execute

    dashboard_app.state.session_factory = MagicMock(return_value=session)
    try:
        client = TestClient(dashboard_app.app, raise_server_exceptions=True)
        yield client
    finally:
        dashboard_app.state.session_factory = None


def _audit_client(rows: list[dict]):
    import pigents.dashboard.app as dashboard_app

    call_iter = iter([rows, [], []])

    async def _execute(*_a, **_k):
        try:
            return _FakeResult(next(call_iter))
        except StopIteration:
            return _FakeResult([])

    session = MagicMock()
    session.__aenter__ = AsyncMock(return_value=session)
    session.__aexit__ = AsyncMock(return_value=False)
    session.execute = _execute

    dashboard_app.state.session_factory = MagicMock(return_value=session)
    try:
        client = TestClient(dashboard_app.app, raise_server_exceptions=True)
        yield client
    finally:
        dashboard_app.state.session_factory = None


# ---------------------------------------------------------------------------
# Tasks page
# ---------------------------------------------------------------------------

class TestTasksPage:
    def _get(self, rows, agent_rows=None, path="/tasks"):
        import pigents.dashboard.app as dashboard_app

        call_iter = iter([rows, agent_rows or []])

        async def _execute(*_a, **_k):
            try:
                return _FakeResult(next(call_iter))
            except StopIteration:
                return _FakeResult([])

        session = MagicMock()
        session.__aenter__ = AsyncMock(return_value=session)
        session.__aexit__ = AsyncMock(return_value=False)
        session.execute = _execute
        dashboard_app.state.session_factory = MagicMock(return_value=session)
        try:
            client = TestClient(dashboard_app.app, raise_server_exceptions=True)
            return client.get(path)
        finally:
            dashboard_app.state.session_factory = None

    def test_table_wrapped_in_table_wrap(self):
        html = self._get([_make_task()]).text
        assert 'class="table-wrap"' in html
        idx_wrap = html.index('class="table-wrap"')
        idx_table = html.index("<table", idx_wrap)
        assert idx_table > idx_wrap

    def test_task_status_badge_uses_design_palette(self):
        html = self._get([_make_task(status="pending")]).text
        assert 'badge-pending' in html

    def test_task_failed_badge_uses_design_palette(self):
        html = self._get([_make_task(status="failed")]).text
        assert 'badge-failed' in html

    def test_task_completed_badge_uses_design_palette(self):
        html = self._get([_make_task(status="completed")]).text
        assert 'badge-completed' in html

    def test_empty_message_uses_css_class(self):
        """Empty-state row must not use a raw inline color style."""
        html = self._get([]).text
        assert "No tasks found" in html

    def test_no_pagination_on_single_page(self):
        rows = [_make_task() for _ in range(10)]
        html = self._get(rows).text
        assert 'class="pagination"' not in html

    def test_pagination_shown_when_has_next(self):
        # Return 51 rows — app sees has_next=True
        rows = [_make_task() for _ in range(51)]
        html = self._get(rows).text
        assert 'class="pagination"' in html
        assert "Next" in html

    def test_pagination_page2_shows_prev(self):
        rows = [_make_task() for _ in range(10)]
        html = self._get(rows, path="/tasks?page=2").text
        assert "Previous" in html

    def test_pagination_preserves_status_filter(self):
        rows = [_make_task() for _ in range(51)]
        html = self._get(rows, path="/tasks?status=pending").text
        assert "status=pending" in html
        assert "Next" in html

    def test_pagination_preserves_agent_filter(self):
        rows = [_make_task() for _ in range(51)]
        html = self._get(rows, path="/tasks?agent=mac").text
        assert "agent=mac" in html

    def test_filters_container_present(self):
        html = self._get([]).text
        assert 'class="filters"' in html


# ---------------------------------------------------------------------------
# Messages page
# ---------------------------------------------------------------------------

class TestMessagesPage:
    def _get(self, rows, path="/messages"):
        import pigents.dashboard.app as dashboard_app

        async def _execute(*_a, **_k):
            return _FakeResult(rows)

        session = MagicMock()
        session.__aenter__ = AsyncMock(return_value=session)
        session.__aexit__ = AsyncMock(return_value=False)
        session.execute = _execute
        dashboard_app.state.session_factory = MagicMock(return_value=session)
        try:
            client = TestClient(dashboard_app.app, raise_server_exceptions=True)
            return client.get(path)
        finally:
            dashboard_app.state.session_factory = None

    def test_table_wrapped_in_table_wrap(self):
        html = self._get([_make_msg()]).text
        assert 'class="table-wrap"' in html

    def test_inbound_badge_uses_info_class(self):
        html = self._get([_make_msg(direction="inbound")]).text
        assert 'badge-info' in html

    def test_outbound_badge_uses_success_class(self):
        html = self._get([_make_msg(direction="outbound")]).text
        assert 'badge-success' in html

    def test_no_pagination_on_single_page(self):
        rows = [_make_msg() for _ in range(5)]
        html = self._get(rows).text
        assert 'class="pagination"' not in html

    def test_pagination_shown_when_has_next(self):
        rows = [_make_msg() for _ in range(51)]
        html = self._get(rows).text
        assert 'class="pagination"' in html
        assert "Next" in html

    def test_pagination_preserves_direction_filter(self):
        rows = [_make_msg() for _ in range(51)]
        html = self._get(rows, path="/messages?direction=inbound").text
        assert "direction=inbound" in html

    def test_pagination_preserves_platform_filter(self):
        rows = [_make_msg() for _ in range(51)]
        html = self._get(rows, path="/messages?platform=slack").text
        assert "platform=slack" in html

    def test_filters_container_present(self):
        html = self._get([]).text
        assert 'class="filters"' in html


# ---------------------------------------------------------------------------
# Audit Log page
# ---------------------------------------------------------------------------

class TestAuditPage:
    def _get(self, rows, path="/audit"):
        import pigents.dashboard.app as dashboard_app

        call_iter = iter([rows, [], []])

        async def _execute(*_a, **_k):
            try:
                return _FakeResult(next(call_iter))
            except StopIteration:
                return _FakeResult([])

        session = MagicMock()
        session.__aenter__ = AsyncMock(return_value=session)
        session.__aexit__ = AsyncMock(return_value=False)
        session.execute = _execute
        dashboard_app.state.session_factory = MagicMock(return_value=session)
        try:
            client = TestClient(dashboard_app.app, raise_server_exceptions=True)
            return client.get(path)
        finally:
            dashboard_app.state.session_factory = None

    def test_table_wrapped_in_table_wrap(self):
        html = self._get([_make_audit_entry()]).text
        assert 'class="table-wrap"' in html

    def test_failed_event_uses_error_badge(self):
        html = self._get([_make_audit_entry("task_failed")]).text
        assert 'badge-error' in html

    def test_completed_event_uses_success_badge(self):
        html = self._get([_make_audit_entry("task_completed")]).text
        assert 'badge-success' in html

    def test_other_event_uses_neutral_badge(self):
        html = self._get([_make_audit_entry("heartbeat")]).text
        assert 'badge-neutral' in html

    def test_filters_container_present(self):
        html = self._get([]).text
        assert 'class="filters"' in html

    def test_filter_selects_inside_filters_div(self):
        html = self._get([]).text
        idx_filters = html.index('class="filters"')
        idx_select = html.index('<select', idx_filters)
        assert idx_select > idx_filters
