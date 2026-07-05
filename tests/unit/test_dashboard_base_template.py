"""P10-07 — sidebar layout in base.html + /api/time clock fragment."""
from __future__ import annotations

import re
from unittest.mock import AsyncMock, MagicMock

from starlette.testclient import TestClient


class _FakeResult:
    def __init__(self, rows: list) -> None:
        self._rows = rows

    def mappings(self):  # noqa: ANN202
        class _M:
            def __init__(self, rows): self._rows = rows
            def all(self): return self._rows
        return _M(self._rows)


def _render_page(path: str = "/messages") -> str:
    """Render a full page (sidebar chrome comes from base.html) with a mocked DB."""
    import pigents.dashboard.app as dashboard_app

    session = MagicMock()
    session.__aenter__ = AsyncMock(return_value=session)
    session.__aexit__ = AsyncMock(return_value=False)

    async def _execute(*_a, **_k):
        return _FakeResult([])

    session.execute = _execute
    dashboard_app.state.session_factory = MagicMock(return_value=session)
    try:
        client = TestClient(dashboard_app.app, raise_server_exceptions=True)
        return client.get(path).text
    finally:
        dashboard_app.state.session_factory = None


def test_links_stylesheet() -> None:
    assert '/static/css/pigents.css' in _render_page()


def test_sidebar_has_all_nav_links() -> None:
    html = _render_page()
    for label in ("Overview", "Agents", "Tasks", "Messages", "Audit Log"):
        assert f">{label}</a>" in html, f"missing nav link {label}"
    for href in ('href="/"', 'href="/tasks"', 'href="/messages"', 'href="/audit"'):
        assert href in html


def test_sidebar_brand_and_footer() -> None:
    html = _render_page()
    assert 'class="brand"' in html
    assert 'class="sidebar-footer"' in html
    # collective_name global defaults to "Pigents" when DB lookup hasn't run
    assert "Pigents" in html


def test_topbar_clock_polls_api_time() -> None:
    html = _render_page()
    assert 'class="topbar"' in html
    assert 'hx-get="/api/time"' in html
    assert 'every 60s' in html


def test_api_time_returns_utc_fragment() -> None:
    import pigents.dashboard.app as dashboard_app

    client = TestClient(dashboard_app.app, raise_server_exceptions=True)
    resp = client.get("/api/time")
    assert resp.status_code == 200
    assert re.match(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2} UTC", resp.text.strip())
