"""P13-01 — GET /schedules returns all rows with correct next-run times."""
from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime

import pytest
from croniter import croniter as Croniter
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool
from starlette.testclient import TestClient

from pigents.db.session import _parse_dsn

COLLECTIVE_ID = uuid.UUID("cccccccc-0000-0000-0000-000000130001")
AGENT_ID = uuid.UUID("aaaaaaaa-0000-0000-0000-000000130001")
SCHEDULE_ID = uuid.UUID("dddddddd-0000-0000-0000-000000130001")
SCHEDULE_DELETE_ID = uuid.UUID("dddddddd-0000-0000-0000-000000130002")
CRON_EXPR = "0 9 * * 1"  # Every Monday at 09:00


def _run(coro):  # type: ignore[no-untyped-def]
    return asyncio.run(coro)


@pytest.fixture(scope="module", autouse=True)
def seed(db_url: str, schema: None) -> None:  # noqa: ARG001
    async def _do_seed() -> None:
        from pigents.db.session import build_engine
        eng = build_engine(db_url)
        try:
            async with eng.begin() as conn:
                await conn.execute(
                    text(
                        "INSERT INTO collectives (id, name, created_at)"
                        " VALUES (:id, 'schedules-ui-collective', NOW())"
                        " ON CONFLICT (id) DO NOTHING"
                    ),
                    {"id": str(COLLECTIVE_ID)},
                )
                await conn.execute(
                    text(
                        "INSERT INTO agents"
                        " (id, collective_id, name, role, status, heartbeat_interval, created_at)"
                        " VALUES (:id, :cid, 'schedules-ui-agent', 'tester', 'offline', 60, NOW())"
                        " ON CONFLICT (id) DO NOTHING"
                    ),
                    {"id": str(AGENT_ID), "cid": str(COLLECTIVE_ID)},
                )
                await conn.execute(
                    text(
                        "INSERT INTO schedules"
                        " (id, collective_id, assigned_agent_id, name, cron_expr,"
                        "  task_payload, enabled, created_at)"
                        " VALUES (:id, :cid, :aid, 'weekly-report', :cron,"
                        "  '{\"description\": \"generate weekly report\"}',"
                        "  TRUE, NOW())"
                        " ON CONFLICT (id) DO NOTHING"
                    ),
                    {
                        "id": str(SCHEDULE_ID),
                        "cid": str(COLLECTIVE_ID),
                        "aid": str(AGENT_ID),
                        "cron": CRON_EXPR,
                    },
                )
                await conn.execute(
                    text(
                        "INSERT INTO schedules"
                        " (id, collective_id, assigned_agent_id, name, cron_expr,"
                        "  task_payload, enabled, created_at)"
                        " VALUES (:id, :cid, :aid, 'to-be-deleted', :cron,"
                        "  '{}', TRUE, NOW())"
                        " ON CONFLICT (id) DO NOTHING"
                    ),
                    {
                        "id": str(SCHEDULE_DELETE_ID),
                        "cid": str(COLLECTIVE_ID),
                        "aid": str(AGENT_ID),
                        "cron": CRON_EXPR,
                    },
                )
        finally:
            await eng.dispose()

    _run(_do_seed())


@pytest.fixture()
def db_client(db_url: str):
    import pigents.dashboard.app as dashboard_app

    url, connect_args = _parse_dsn(db_url)
    engine = create_async_engine(url, poolclass=NullPool, connect_args=connect_args)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    dashboard_app.state.session_factory = factory
    client = TestClient(dashboard_app.app, raise_server_exceptions=True)
    yield client, dashboard_app
    dashboard_app.state.session_factory = None


def test_schedules_page_returns_200(db_client) -> None:
    client, _ = db_client
    resp = client.get("/schedules")
    assert resp.status_code == 200


def test_schedules_page_shows_schedule_row(db_client) -> None:
    client, _ = db_client
    resp = client.get("/schedules")
    assert "weekly-report" in resp.text
    assert "schedules-ui-agent" in resp.text
    assert CRON_EXPR in resp.text


def test_schedules_page_next_run_matches_croniter(db_client) -> None:
    """Next-run time rendered in the page must match croniter.get_next()."""
    client, _ = db_client
    resp = client.get("/schedules")
    assert resp.status_code == 200

    now = datetime.now(UTC)
    cron = Croniter(CRON_EXPR, now)
    expected_next = datetime.fromtimestamp(cron.get_next(), tz=UTC)
    expected_str = expected_next.strftime("%Y-%m-%d %H:%M")

    assert expected_str in resp.text, (
        f"Expected next-run '{expected_str}' to appear in the page"
    )


def test_schedules_page_shows_enabled_badge(db_client) -> None:
    client, _ = db_client
    resp = client.get("/schedules")
    assert "enabled" in resp.text


def test_schedules_sidebar_link_present(db_client) -> None:
    client, _ = db_client
    resp = client.get("/schedules")
    assert 'href="/schedules"' in resp.text


# ---------------------------------------------------------------------------
# P13-02 — Create schedule form
# ---------------------------------------------------------------------------

def test_post_schedules_creates_row_and_redirects(db_client) -> None:
    """POST /schedules creates a DB row and redirects back to the list."""
    client, _ = db_client
    resp = client.post(
        "/schedules",
        data={
            "name": "test-create-schedule",
            "agent_id": str(AGENT_ID),
            "cron_expr": "0 6 * * *",
            "task_payload": '{"description": "morning check"}',
            "enabled": "true",
        },
        follow_redirects=True,
    )
    assert resp.status_code == 200
    assert "test-create-schedule" in resp.text


def test_post_schedules_row_appears_on_list(db_client) -> None:
    """Schedule created via POST appears in the /schedules table with correct cron."""
    client, _ = db_client
    client.post(
        "/schedules",
        data={
            "name": "appear-on-list",
            "agent_id": str(AGENT_ID),
            "cron_expr": "30 8 * * 5",
            "task_payload": "",
            "enabled": "true",
        },
        follow_redirects=False,
    )
    resp = client.get("/schedules")
    assert "appear-on-list" in resp.text
    assert "30 8 * * 5" in resp.text


def test_cron_preview_valid_expression(db_client) -> None:
    """GET /api/schedules/cron-preview returns plain-English for a valid expression."""
    client, _ = db_client
    resp = client.get("/api/schedules/cron-preview", params={"cron_expr": "0 9 * * 1"})
    assert resp.status_code == 200
    assert "Monday" in resp.text or "09:00" in resp.text


def test_cron_preview_invalid_expression(db_client) -> None:
    """GET /api/schedules/cron-preview returns an error span for an invalid expression."""
    client, _ = db_client
    resp = client.get("/api/schedules/cron-preview", params={"cron_expr": "not-a-cron"})
    assert resp.status_code == 200
    assert "Invalid" in resp.text or "cron-preview-err" in resp.text


def test_cron_preview_empty_returns_empty(db_client) -> None:
    """GET /api/schedules/cron-preview returns empty body for blank input."""
    client, _ = db_client
    resp = client.get("/api/schedules/cron-preview", params={"cron_expr": ""})
    assert resp.status_code == 200
    assert resp.text.strip() == ""


def test_schedules_form_contains_agent_dropdown(db_client) -> None:
    """Schedules page form includes the seeded agent in the dropdown."""
    client, _ = db_client
    resp = client.get("/schedules")
    assert "schedules-ui-agent" in resp.text
    assert str(AGENT_ID) in resp.text


def test_next_run_calculation_matches_croniter(db_client) -> None:
    """Next-run time matches croniter.get_next() for the newly created schedule (P13-05-e)."""
    client, _ = db_client
    cron_expr = "0 6 * * *"
    now = datetime.now(UTC)
    cron = Croniter(cron_expr, now)
    expected_str = datetime.fromtimestamp(cron.get_next(), tz=UTC).strftime("%Y-%m-%d %H:%M")
    resp = client.get("/schedules")
    assert expected_str in resp.text


# ---------------------------------------------------------------------------
# P13-03 — Inline enable/disable toggle
# ---------------------------------------------------------------------------

def test_toggle_enabled_to_false_returns_disabled_badge(db_client) -> None:
    """PATCH /api/schedules/{id}/enabled with enabled=false returns a disabled badge fragment."""
    client, _ = db_client
    resp = client.patch(
        f"/api/schedules/{SCHEDULE_ID}/enabled",
        data={"enabled": "false"},
    )
    assert resp.status_code == 200
    assert "disabled" in resp.text
    assert "badge-offline" in resp.text
    assert f'id="badge-{SCHEDULE_ID}"' in resp.text


def test_toggle_enabled_to_true_returns_enabled_badge(db_client) -> None:
    """PATCH /api/schedules/{id}/enabled with enabled=true returns an enabled badge fragment."""
    client, _ = db_client
    resp = client.patch(
        f"/api/schedules/{SCHEDULE_ID}/enabled",
        data={"enabled": "true"},
    )
    assert resp.status_code == 200
    assert "enabled" in resp.text
    assert "badge-online" in resp.text
    assert f'id="badge-{SCHEDULE_ID}"' in resp.text


def test_toggle_persists_to_db(db_client) -> None:
    """PATCH /api/schedules/{id}/enabled persists the new flag to the DB."""
    client, _ = db_client
    client.patch(f"/api/schedules/{SCHEDULE_ID}/enabled", data={"enabled": "false"})
    resp = client.get("/schedules")
    assert resp.status_code == 200
    assert "disabled" in resp.text

    client.patch(f"/api/schedules/{SCHEDULE_ID}/enabled", data={"enabled": "true"})
    resp = client.get("/schedules")
    assert "enabled" in resp.text


def test_badge_contains_htmx_toggle_attributes(db_client) -> None:
    """Schedules page renders badges with hx-patch and hx-target for inline toggling."""
    client, _ = db_client
    resp = client.get("/schedules")
    assert f'hx-patch="/api/schedules/{SCHEDULE_ID}/enabled"' in resp.text
    assert f'hx-target="#badge-{SCHEDULE_ID}"' in resp.text
    assert 'hx-swap="outerHTML"' in resp.text


# ---------------------------------------------------------------------------
# P13-04 — Delete schedule with inline confirmation (P13-05-d)
# ---------------------------------------------------------------------------

def test_confirm_delete_fragment_contains_confirm_and_cancel(db_client) -> None:
    """GET /api/schedules/{id}/confirm-delete returns an inline confirmation fragment."""
    client, _ = db_client
    resp = client.get(f"/api/schedules/{SCHEDULE_DELETE_ID}/confirm-delete")
    assert resp.status_code == 200
    assert "Are you sure?" in resp.text
    assert "Confirm" in resp.text
    assert "Cancel" in resp.text
    assert f'hx-delete="/schedules/{SCHEDULE_DELETE_ID}"' in resp.text
    assert f'hx-target="#sched-row-{SCHEDULE_DELETE_ID}"' in resp.text


def test_delete_btn_fragment_returns_button(db_client) -> None:
    """GET /api/schedules/{id}/delete-btn returns the initial delete button fragment."""
    client, _ = db_client
    resp = client.get(f"/api/schedules/{SCHEDULE_DELETE_ID}/delete-btn")
    assert resp.status_code == 200
    assert "Delete" in resp.text
    assert f'hx-get="/api/schedules/{SCHEDULE_DELETE_ID}/confirm-delete"' in resp.text


def test_delete_schedule_removes_row_from_db(db_client, db_url: str) -> None:
    """DELETE /schedules/{id} removes the row and returns empty 200 (P13-05-d)."""
    from pigents.db.session import build_engine

    client, _ = db_client

    resp = client.delete(f"/schedules/{SCHEDULE_DELETE_ID}")
    assert resp.status_code == 200
    assert resp.text == ""

    async def _check_gone() -> bool:
        eng = build_engine(db_url)
        try:
            async with eng.connect() as conn:
                row = await conn.execute(
                    text("SELECT id FROM schedules WHERE id = :id"),
                    {"id": str(SCHEDULE_DELETE_ID)},
                )
                return row.fetchone() is None
        finally:
            await eng.dispose()

    assert asyncio.run(_check_gone()), "Schedule row should be absent after DELETE"


def test_delete_schedule_row_absent_from_list(db_client) -> None:
    """After DELETE, the schedule no longer appears on the /schedules page."""
    client, _ = db_client
    # Ensure the row is gone (may have been deleted by the previous test)
    client.delete(f"/schedules/{SCHEDULE_DELETE_ID}")
    resp = client.get("/schedules")
    assert resp.status_code == 200
    assert "to-be-deleted" not in resp.text


def test_schedules_page_has_delete_buttons(db_client) -> None:
    """Schedules page renders a Delete button for each row with correct HTMX attributes."""
    client, _ = db_client
    resp = client.get("/schedules")
    assert resp.status_code == 200
    assert f'hx-get="/api/schedules/{SCHEDULE_ID}/confirm-delete"' in resp.text
    assert f'id="del-{SCHEDULE_ID}"' in resp.text
    assert f'id="sched-row-{SCHEDULE_ID}"' in resp.text
