"""Tests for P12-07: response_time_ms in audit log and dashboard Latency column."""
from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

import pytest

from pigents.agent.graph import write_audit

# ---------------------------------------------------------------------------
# Helpers shared with dashboard tests
# ---------------------------------------------------------------------------


class _FakeResult:
    def __init__(self, rows: list) -> None:
        self._rows = rows

    def mappings(self) -> _FakeMappings:
        return _FakeMappings(self._rows)

    def __iter__(self):
        return iter(self._rows)


class _FakeMappings:
    def __init__(self, rows: list) -> None:
        self._rows = rows

    def all(self) -> list:
        return self._rows


def _make_audit_entry(
    event_type: str = "task_completed",
    response_time_ms: int | None = None,
) -> dict:
    details: dict = {"node_timings": {"execute_local": 5.0}}
    if response_time_ms is not None:
        details["response_time_ms"] = response_time_ms
    return {
        "id": uuid.uuid4(),
        "event_type": event_type,
        "details": details,
        "recorded_at": datetime.now(UTC),
        "agent_name": "mac",
    }


def _audit_get(rows, path="/audit"):
    """Spin up a TestClient for the dashboard audit page with mocked DB."""
    from starlette.testclient import TestClient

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


# ---------------------------------------------------------------------------
# write_audit: response_time_ms in stored details
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_write_audit_includes_response_time_ms():
    """response_time_ms = sum(node_timings.values()) * 1000, rounded to int."""
    captured = {}

    session = AsyncMock()
    session.__aenter__ = AsyncMock(return_value=session)
    session.__aexit__ = AsyncMock(return_value=False)

    async def _execute(stmt, params=None, *args, **kwargs):
        if params and "details" in params:
            captured["details"] = json.loads(params["details"])

    session.execute = _execute

    config = {"configurable": {"session_factory": MagicMock(return_value=session)}}

    state = {
        "agent_id": str(uuid.uuid4()),
        "task_id": str(uuid.uuid4()),
        "node_timings": {
            "load_context": 0.1,
            "escalation_decision": 0.05,
            "execute_local": 5.2,
            "write_result": 0.01,
        },
        "escalate": False,
        "escalation_reason": None,
        "escalation_method": "heuristic_local",
        "tokens_used": 0,
        "error": None,
    }

    await write_audit(state, config)

    assert "response_time_ms" in captured["details"]
    expected = round((0.1 + 0.05 + 5.2 + 0.01) * 1000)
    assert captured["details"]["response_time_ms"] == expected


@pytest.mark.asyncio
async def test_write_audit_response_time_ms_zero_when_no_timings():
    """When node_timings is empty, response_time_ms should be 0."""
    captured = {}

    session = AsyncMock()
    session.__aenter__ = AsyncMock(return_value=session)
    session.__aexit__ = AsyncMock(return_value=False)

    async def _execute(stmt, params=None, *args, **kwargs):
        if params and "details" in params:
            captured["details"] = json.loads(params["details"])

    session.execute = _execute

    config = {"configurable": {"session_factory": MagicMock(return_value=session)}}
    state = {
        "agent_id": str(uuid.uuid4()),
        "task_id": str(uuid.uuid4()),
        "node_timings": {},
        "error": None,
    }

    await write_audit(state, config)

    assert captured["details"]["response_time_ms"] == 0


# ---------------------------------------------------------------------------
# Dashboard: Latency column rendering
# ---------------------------------------------------------------------------


def test_audit_page_has_latency_column_header():
    html = _audit_get([]).text
    assert "Latency" in html


def test_audit_page_renders_response_time_ms_value():
    rows = [_make_audit_entry(response_time_ms=4250)]
    html = _audit_get(rows).text
    assert "4250" in html


def test_audit_page_renders_dash_when_response_time_missing():
    entry = _make_audit_entry()
    entry["details"] = {"node_timings": {}}  # no response_time_ms key
    html = _audit_get([entry]).text
    assert "—" in html


# ---------------------------------------------------------------------------
# Dashboard: sort=response_time_ms
# ---------------------------------------------------------------------------


def test_audit_sort_by_latency_link_present():
    html = _audit_get([]).text
    assert "sort=response_time_ms" in html


def test_audit_sort_by_latency_preserves_hidden_input():
    html = _audit_get([], path="/audit?sort=response_time_ms").text
    assert 'name="sort"' in html
    assert 'value="response_time_ms"' in html
