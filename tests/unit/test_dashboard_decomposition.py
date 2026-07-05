"""Phase 4 — dashboard decomposition: app factory wiring and htmx 2.0.x vendoring."""
from __future__ import annotations

import re
from pathlib import Path

import pigents.dashboard.app as dashboard_app


def test_create_app_registers_all_page_routes() -> None:
    app = dashboard_app.create_app()
    # Router inclusion is lazy in this FastAPI version — the OpenAPI schema
    # forces materialisation of every registered route.
    paths = set(app.openapi()["paths"])
    for expected in (
        "/", "/login", "/agents", "/agents/{agent_id}", "/tasks", "/tasks/{task_id}",
        "/messages", "/audit", "/schedules", "/healthz",
        "/api/agents/{agent_id}/chat/stream",
    ):
        assert expected in paths, f"missing route {expected}"


def test_create_app_returns_new_instance() -> None:
    assert dashboard_app.create_app() is not dashboard_app.app


def test_vendored_htmx_is_2_0_x() -> None:
    js = (Path(dashboard_app.STATIC_DIR) / "js" / "htmx.min.js").read_text()
    match = re.search(r'version:"(\d+)\.(\d+)\.\d+"', js)
    assert match is not None, "htmx bundle has no version marker"
    assert (match.group(1), match.group(2)) == ("2", "0")
