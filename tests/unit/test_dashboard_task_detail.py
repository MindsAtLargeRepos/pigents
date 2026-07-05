"""T-E02 — task detail page + Retry/Cancel actions."""
from __future__ import annotations

import uuid
from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

from starlette.testclient import TestClient


class FakeMappings:
    def __init__(self, rows: list[dict]) -> None:
        self._rows = rows

    def all(self) -> list[dict]:
        return self._rows

    def first(self) -> dict | None:
        return self._rows[0] if self._rows else None


class FakeResult:
    """Stand-in for a SQLAlchemy Result supporting the access patterns we use."""

    def __init__(self, rows: list) -> None:
        self._rows = rows

    def mappings(self) -> FakeMappings:
        return FakeMappings(self._rows)

    def scalar_one_or_none(self):
        return self._rows[0] if self._rows else None


def _make_task_row(**overrides) -> dict:
    row = {
        "id": uuid.uuid4(),
        "status": "failed",
        "payload": {"type": "message", "description": "look up the weather"},
        "result": None,
        "error": "Request timed out",
        "attempts": 2,
        "max_attempts": 3,
        "scheduled_at": None,
        "created_at": datetime.now(UTC),
        "started_at": datetime.now(UTC),
        "completed_at": datetime.now(UTC),
        "parent_task_id": None,
        "agent_name": "mac",
    }
    row.update(overrides)
    return row


def _make_audit(task_id: uuid.UUID) -> dict:
    return {
        "event_type": "task_failed",
        "details": {
            "task_id": str(task_id),
            "response_time_ms": 31200,
            "escalation_method": "heuristic_message_cloud",
            "escalation_reason": "long message",
            "tokens_used": 142,
            "tool_iterations": 1,
            "spawn_rejected": 0,
            "node_timings": {"load_context": 0.21, "execute_cloud": 30.9},
        },
        "recorded_at": datetime.now(UTC),
    }


def _setup(results: list[FakeResult]):
    """Wire the dashboard's session factory to return the given results in order."""
    import pigents.dashboard.app as dashboard_app

    mock_session = MagicMock()
    mock_session.__aenter__ = AsyncMock(return_value=mock_session)
    mock_session.__aexit__ = AsyncMock(return_value=False)
    mock_session.execute = AsyncMock(side_effect=results)
    mock_session.commit = AsyncMock()
    mock_factory = MagicMock(return_value=mock_session)
    dashboard_app.state.session_factory = mock_factory
    return dashboard_app, mock_session


class TestTaskDetailPage:
    def test_detail_renders_payload_error_and_timings(self) -> None:
        task = _make_task_row()
        # call order: main row, subtasks, audit  (no parent)
        results = [
            FakeResult([task]),
            FakeResult([]),
            FakeResult([_make_audit(task["id"])]),
        ]
        app, _ = _setup(results)
        try:
            client = TestClient(app.app, raise_server_exceptions=True)
            resp = client.get(f"/tasks/{task['id']}")
        finally:
            app.state.session_factory = None

        assert resp.status_code == 200
        assert "Request timed out" in resp.text          # error shown
        assert "look up the weather" in resp.text         # payload pretty-printed
        assert "heuristic_message_cloud" in resp.text     # audit escalation method
        assert "execute_cloud" in resp.text               # node timing row
        assert "Retry" in resp.text                        # retry always available
        assert "/retry" in resp.text and "/cancel" not in resp.text  # no cancel on a failed task

    def test_cancel_button_shown_for_active_task(self) -> None:
        task = _make_task_row(status="in_progress", error=None)
        results = [FakeResult([task]), FakeResult([]), FakeResult([])]
        app, _ = _setup(results)
        try:
            client = TestClient(app.app, raise_server_exceptions=True)
            resp = client.get(f"/tasks/{task['id']}")
        finally:
            app.state.session_factory = None

        assert resp.status_code == 200
        assert "/cancel" in resp.text

    def test_detail_404_for_missing_task(self) -> None:
        results = [FakeResult([])]  # main row lookup returns nothing
        app, _ = _setup(results)
        try:
            client = TestClient(app.app, raise_server_exceptions=True)
            resp = client.get(f"/tasks/{uuid.uuid4()}")
        finally:
            app.state.session_factory = None

        assert resp.status_code == 404
        assert "Task not found" in resp.text

    def test_detail_links_parent(self) -> None:
        parent_id = uuid.uuid4()
        task = _make_task_row(parent_task_id=parent_id)
        results = [
            FakeResult([task]),                                  # main row
            FakeResult([{"id": parent_id, "status": "completed"}]),  # parent
            FakeResult([]),                                      # subtasks
            FakeResult([]),                                      # audit
        ]
        app, _ = _setup(results)
        try:
            client = TestClient(app.app, raise_server_exceptions=True)
            resp = client.get(f"/tasks/{task['id']}")
        finally:
            app.state.session_factory = None

        assert resp.status_code == 200
        assert f"/tasks/{parent_id}" in resp.text


class TestTaskActions:
    def test_retry_resets_task_and_notifies(self) -> None:
        task = MagicMock()
        task.assigned_agent_id = uuid.uuid4()
        app, session = _setup([FakeResult([task]), FakeResult([])])  # select Task, then emit_notify
        try:
            client = TestClient(app.app, raise_server_exceptions=True)
            resp = client.post(f"/tasks/{uuid.uuid4()}/retry")
        finally:
            app.state.session_factory = None

        assert resp.status_code == 204
        assert resp.headers["HX-Redirect"].startswith("/tasks/")
        assert task.status == "pending"
        assert task.attempts == 0
        assert task.error is None
        assert task.result is None
        session.commit.assert_awaited()

    def test_cancel_marks_failed(self) -> None:
        task = MagicMock()
        app, session = _setup([FakeResult([task])])
        try:
            client = TestClient(app.app, raise_server_exceptions=True)
            resp = client.post(f"/tasks/{uuid.uuid4()}/cancel")
        finally:
            app.state.session_factory = None

        assert resp.status_code == 204
        assert resp.headers["HX-Redirect"].startswith("/tasks/")
        assert task.status == "failed"
        assert task.error == "cancelled by user"
        session.commit.assert_awaited()

    def test_retry_missing_task_is_noop(self) -> None:
        app, session = _setup([FakeResult([])])
        try:
            client = TestClient(app.app, raise_server_exceptions=True)
            resp = client.post(f"/tasks/{uuid.uuid4()}/retry")
        finally:
            app.state.session_factory = None

        assert resp.status_code == 204
        session.commit.assert_not_awaited()
