"""P10-06 — the design-system stylesheet is mounted and self-contained."""
from __future__ import annotations

from starlette.testclient import TestClient


def _client() -> TestClient:
    import pigents.dashboard.app as dashboard_app

    return TestClient(dashboard_app.app, raise_server_exceptions=True)


def test_stylesheet_is_served() -> None:
    resp = _client().get("/static/css/pigents.css")
    assert resp.status_code == 200
    assert "text/css" in resp.headers["content-type"]


def test_defines_design_tokens() -> None:
    css = _client().get("/static/css/pigents.css").text
    for token in (
        "--color-primary",
        "--color-success",
        "--color-warning",
        "--color-error",
        "--font-sans",
        "--space-4",
        "--radius-lg",
        "--shadow-md",
    ):
        assert token in css, f"missing design token {token}"


def test_defines_layout_primitives() -> None:
    css = _client().get("/static/css/pigents.css").text
    for selector in (
        ".layout",
        ".sidebar",
        ".main",
        ".card",
        ".stat-card",
        ".badge",
        ".table-wrap",
        ".tabs",
        ".tab-panel",
    ):
        assert selector in css, f"missing layout primitive {selector}"


def test_no_external_css_framework() -> None:
    """The file must be self-contained — no @import of a remote stylesheet."""
    css = _client().get("/static/css/pigents.css").text
    assert "@import" not in css
    assert "http://" not in css and "https://" not in css
