"""Schedules page: list, create, cron preview, enable toggle, delete flow (P13)."""
from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from html import escape as html_escape

from cron_descriptor import FormatException as _CronFormatException  # type: ignore[import-untyped]
from cron_descriptor import get_description as _cron_describe
from croniter import croniter as Croniter
from fastapi import APIRouter, Form, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import select

from pigents.dashboard import deps
from pigents.dashboard.deps import templates
from pigents.db.models import Agent, Schedule

router = APIRouter()


@router.get("/schedules", response_class=HTMLResponse)
async def schedules_page(request: Request) -> HTMLResponse:
    factory = deps.get_factory()
    async with factory() as session:
        result = await session.execute(
            select(
                Schedule.id,
                Schedule.name,
                Schedule.cron_expr,
                Schedule.last_run_at,
                Schedule.enabled,
                Schedule.created_at,
                Agent.name.label("agent_name"),
            )
            .join(Agent, Schedule.assigned_agent_id == Agent.id, isouter=True)
            .order_by(Schedule.enabled.desc(), Agent.name.asc(), Schedule.name.asc())
        )
        rows = result.mappings().all()

        agents_result = await session.execute(
            select(Agent.id, Agent.name).order_by(Agent.name)
        )
        all_agents = agents_result.mappings().all()

    now = datetime.now(UTC)
    schedules = []
    for row in rows:
        try:
            cron = Croniter(row["cron_expr"], now)
            next_run: datetime | None = datetime.fromtimestamp(cron.get_next(), tz=UTC)
        except Exception:
            next_run = None
        schedules.append({**dict(row), "next_run": next_run})

    return templates.TemplateResponse(
        request, "schedules.html", context={"schedules": schedules, "all_agents": list(all_agents)}
    )


@router.get("/api/schedules/cron-preview", response_class=HTMLResponse)
async def cron_preview(cron_expr: str = Query("")) -> HTMLResponse:
    """Return a plain-English description of a cron expression (P13-02)."""
    expr = cron_expr.strip()
    if not expr:
        return HTMLResponse("")
    try:
        Croniter(expr)  # validate
        description = _cron_describe(expr)
        return HTMLResponse(f'<span class="cron-preview-ok">{html_escape(description)}</span>')
    except (_CronFormatException, Exception):
        return HTMLResponse('<span class="cron-preview-err">Invalid cron expression</span>')


def _schedule_badge_html(schedule_id: uuid.UUID, enabled: bool) -> str:
    """Return an HTMX-enabled badge span for a schedule's enabled state."""
    badge_class = "badge-online" if enabled else "badge-offline"
    label = "enabled" if enabled else "disabled"
    next_val = "false" if enabled else "true"
    sid = str(schedule_id)
    return (
        f'<span id="badge-{sid}" class="badge {badge_class}" style="cursor:pointer"'
        f' title="Click to toggle"'
        f' hx-patch="/api/schedules/{sid}/enabled"'
        f' hx-vals=\'{{"enabled": {next_val}}}\''
        f' hx-target="#badge-{sid}"'
        f' hx-swap="outerHTML">{label}</span>'
    )


@router.patch("/api/schedules/{schedule_id}/enabled", response_class=HTMLResponse)
async def schedule_toggle_enabled(
    schedule_id: uuid.UUID,
    enabled: bool = Form(...),
) -> HTMLResponse:
    """Toggle a schedule's enabled flag and return the updated badge fragment (P13-03)."""
    factory = deps.get_factory()
    async with factory() as session:
        row = (await session.execute(
            select(Schedule).where(Schedule.id == schedule_id)
        )).scalar_one()
        row.enabled = enabled
        await session.commit()
    return HTMLResponse(_schedule_badge_html(schedule_id, enabled))


def _schedule_delete_btn_html(schedule_id: uuid.UUID) -> str:
    """Return the initial delete button fragment for a schedule row."""
    sid = str(schedule_id)
    return (
        f'<button class="btn btn-sm btn-danger"'
        f' hx-get="/api/schedules/{sid}/confirm-delete"'
        f' hx-target="#del-{sid}"'
        f' hx-swap="innerHTML">Delete</button>'
    )


@router.get("/api/schedules/{schedule_id}/delete-btn", response_class=HTMLResponse)
async def schedule_delete_btn(schedule_id: uuid.UUID) -> HTMLResponse:
    """Return the delete button fragment (used by Cancel in confirm flow)."""
    return HTMLResponse(_schedule_delete_btn_html(schedule_id))


@router.get("/api/schedules/{schedule_id}/confirm-delete", response_class=HTMLResponse)
async def schedule_confirm_delete(schedule_id: uuid.UUID) -> HTMLResponse:
    """Return an inline confirmation fragment with Confirm and Cancel buttons (P13-04)."""
    sid = str(schedule_id)
    html = (
        f'<span style="display:flex;gap:var(--space-2);align-items:center;white-space:nowrap">'
        f'<span style="font-size:13px;color:var(--color-muted)">Are you sure?</span>'
        f'<button class="btn btn-sm btn-danger"'
        f' hx-delete="/schedules/{sid}"'
        f' hx-target="#sched-row-{sid}"'
        f' hx-swap="outerHTML">Confirm</button>'
        f'<button class="btn btn-sm btn-ghost"'
        f' hx-get="/api/schedules/{sid}/delete-btn"'
        f' hx-target="#del-{sid}"'
        f' hx-swap="innerHTML">Cancel</button>'
        f'</span>'
    )
    return HTMLResponse(html)


@router.delete("/schedules/{schedule_id}", response_class=HTMLResponse)
async def schedule_delete(schedule_id: uuid.UUID) -> HTMLResponse:
    """Delete a schedule row and return empty content so HTMX removes the <tr> (P13-04)."""
    factory = deps.get_factory()
    async with factory() as session:
        row = (await session.execute(
            select(Schedule).where(Schedule.id == schedule_id)
        )).scalar_one_or_none()
        if row is not None:
            await session.delete(row)
            await session.commit()
    return HTMLResponse("")


@router.post("/schedules")
async def schedule_create(
    name: str = Form(...),
    agent_id: str = Form(...),
    cron_expr: str = Form(...),
    task_payload: str = Form(""),
    enabled: bool = Form(False),
) -> RedirectResponse:
    """Create a new schedule row and redirect to the list (P13-02)."""
    try:
        Croniter(cron_expr.strip())
    except Exception:
        return RedirectResponse("/schedules", status_code=303)

    try:
        payload = json.loads(task_payload) if task_payload.strip() else {}
    except json.JSONDecodeError:
        payload = {"description": task_payload}

    assigned = uuid.UUID(agent_id)
    factory = deps.get_factory()
    async with factory() as session:
        agent_row = (await session.execute(
            select(Agent).where(Agent.id == assigned)
        )).scalar_one()
        session.add(Schedule(
            collective_id=agent_row.collective_id,
            assigned_agent_id=assigned,
            name=name.strip(),
            cron_expr=cron_expr.strip(),
            task_payload=payload,
            enabled=enabled,
        ))
        await session.commit()
    return RedirectResponse("/schedules", status_code=303)
