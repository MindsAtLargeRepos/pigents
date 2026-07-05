"""Audit log page (P5-05)."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse
from sqlalchemy import select, text

from pigents.dashboard import deps
from pigents.dashboard.deps import templates
from pigents.db.models import Agent, AuditLog

router = APIRouter()


@router.get("/audit", response_class=HTMLResponse)
async def audit_page(
    request: Request,
    agent: str | None = None,
    event_type: str | None = None,
    sort: str | None = None,
) -> HTMLResponse:
    factory = deps.get_factory()
    async with factory() as session:
        order_clause: Any
        if sort == "response_time_ms":
            order_clause = text("(details->>'response_time_ms')::float DESC NULLS LAST")
        else:
            order_clause = AuditLog.recorded_at.desc()
        stmt = (
            select(
                AuditLog.id,
                AuditLog.event_type,
                AuditLog.details,
                AuditLog.recorded_at,
                Agent.name.label("agent_name"),
            )
            .join(Agent, AuditLog.agent_id == Agent.id, isouter=True)
            .order_by(order_clause)
            .limit(500)
        )
        if agent:
            stmt = stmt.where(Agent.name == agent)
        if event_type:
            stmt = stmt.where(AuditLog.event_type == event_type)

        result = await session.execute(stmt)
        entries = result.mappings().all()

        agents_result = await session.execute(select(Agent.name).order_by(Agent.name))
        agent_names = [r[0] for r in agents_result]

        event_types_result = await session.execute(
            text("SELECT DISTINCT event_type FROM audit_log ORDER BY event_type")
        )
        event_types = [r[0] for r in event_types_result]

    return templates.TemplateResponse(
        request,
        "audit.html",
        context={
            "entries": entries,
            "agent_names": agent_names,
            "event_types": event_types,
            "filter_agent": agent,
            "filter_event_type": event_type,
            "sort": sort,
        },
    )
