"""Tasks page, task creation, task detail, retry/cancel (P5-02, T-E02)."""
from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Form, Request, Response
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import select

from pigents.dashboard import deps
from pigents.dashboard.deps import templates
from pigents.db.models import Agent, AuditLog, Task
from pigents.db.notify import emit_notify
from pigents.tasks.board import create_task

router = APIRouter()

PAGE_SIZE = 50


@router.get("/tasks", response_class=HTMLResponse)
async def tasks_page(
    request: Request,
    status: str | None = None,
    agent: str | None = None,
    page: int = 1,
) -> HTMLResponse:
    page = max(1, page)
    offset = (page - 1) * PAGE_SIZE
    factory = deps.get_factory()
    async with factory() as session:
        stmt = (
            select(
                Task.id,
                Task.status,
                Task.payload,
                Task.result,
                Task.error,
                Task.attempts,
                Task.created_at,
                Task.started_at,
                Task.completed_at,
                Agent.name.label("agent_name"),
            )
            .join(Agent, Task.assigned_agent_id == Agent.id, isouter=True)
            .order_by(Task.created_at.desc())
            .limit(PAGE_SIZE + 1)
            .offset(offset)
        )
        if status:
            stmt = stmt.where(Task.status == status)
        if agent:
            stmt = stmt.where(Agent.name == agent)

        result = await session.execute(stmt)
        rows = result.mappings().all()
        has_next = len(rows) > PAGE_SIZE
        tasks = rows[:PAGE_SIZE]

        agents_result = await session.execute(
            select(Agent.id, Agent.name).order_by(Agent.name)
        )
        all_agents = agents_result.mappings().all()

    return templates.TemplateResponse(
        request,
        "tasks.html",
        context={
            "tasks": tasks,
            "all_agents": list(all_agents),
            "filter_status": status,
            "filter_agent": agent,
            "page": page,
            "has_next": has_next,
        },
    )


@router.post("/tasks/create")
async def create_task_endpoint(
    request: Request,
    agent_id: str = Form(...),
    payload_json: str = Form(""),
) -> RedirectResponse:
    try:
        payload = json.loads(payload_json) if payload_json.strip() else {}
    except json.JSONDecodeError:
        payload = {"description": payload_json}

    assigned = uuid.UUID(agent_id)
    factory = deps.get_factory()
    async with factory() as session:
        agent_row = (await session.execute(
            select(Agent).where(Agent.id == assigned)
        )).scalar_one()
        await create_task(
            collective_id=agent_row.collective_id,
            session=session,
            assigned_agent_id=assigned,
            payload=payload,
        )
        await session.commit()
    return RedirectResponse("/tasks", status_code=303)


@router.get("/tasks/{task_id}", response_class=HTMLResponse)
async def task_detail(request: Request, task_id: uuid.UUID) -> HTMLResponse:
    """Full task detail: payload/result/error, attempts, timings, parent/child links (T-E02)."""
    factory = deps.get_factory()
    async with factory() as session:
        row = (await session.execute(
            select(
                Task.id,
                Task.status,
                Task.payload,
                Task.result,
                Task.error,
                Task.attempts,
                Task.max_attempts,
                Task.scheduled_at,
                Task.created_at,
                Task.started_at,
                Task.completed_at,
                Task.parent_task_id,
                Agent.name.label("agent_name"),
            )
            .join(Agent, Task.assigned_agent_id == Agent.id, isouter=True)
            .where(Task.id == task_id)
        )).mappings().first()

        if row is None:
            return templates.TemplateResponse(
                request, "task_detail.html", context={"task": None}, status_code=404
            )

        parent = None
        if row["parent_task_id"] is not None:
            parent = (await session.execute(
                select(Task.id, Task.status).where(Task.id == row["parent_task_id"])
            )).mappings().first()

        subtasks = (await session.execute(
            select(Task.id, Task.status, Task.payload)
            .where(Task.parent_task_id == task_id)
            .order_by(Task.created_at)
        )).mappings().all()

        audit = (await session.execute(
            select(AuditLog.event_type, AuditLog.details, AuditLog.recorded_at)
            .where(AuditLog.details["task_id"].astext == str(task_id))
            .order_by(AuditLog.recorded_at.desc())
            .limit(1)
        )).mappings().first()

    def _pretty(value: Any) -> str | None:
        if value is None:
            return None
        return json.dumps(value, indent=2, default=str, ensure_ascii=False)

    details = dict(audit["details"]) if audit else {}

    return templates.TemplateResponse(
        request,
        "task_detail.html",
        context={
            "task": row,
            "parent": parent,
            "subtasks": list(subtasks),
            "audit": audit,
            "payload_json": _pretty(row["payload"]) or "{}",
            "result_json": _pretty(row["result"]),
            "details": details,
            "timings": details.get("node_timings") or {},
        },
    )


@router.post("/tasks/{task_id}/retry")
async def task_retry(task_id: uuid.UUID) -> Response:
    """Reset a task to pending (attempts=0, clear result/error) and NOTIFY its agent (T-E02)."""
    factory = deps.get_factory()
    async with factory() as session:
        task = (await session.execute(
            select(Task).where(Task.id == task_id)
        )).scalar_one_or_none()
        if task is not None:
            task.status = "pending"
            task.attempts = 0
            task.error = None
            task.result = None
            task.started_at = None
            task.completed_at = None
            if task.assigned_agent_id is not None:
                await emit_notify(task.assigned_agent_id, session)
            await session.commit()
    return Response(status_code=204, headers={"HX-Redirect": f"/tasks/{task_id}"})


@router.post("/tasks/{task_id}/cancel")
async def task_cancel(task_id: uuid.UUID) -> Response:
    """Mark a task failed with a user-cancelled error (T-E02)."""
    factory = deps.get_factory()
    async with factory() as session:
        task = (await session.execute(
            select(Task).where(Task.id == task_id)
        )).scalar_one_or_none()
        if task is not None:
            task.status = "failed"
            task.error = "cancelled by user"
            task.completed_at = datetime.now(UTC)
            await session.commit()
    return Response(status_code=204, headers={"HX-Redirect": f"/tasks/{task_id}"})
