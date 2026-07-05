"""Messages page (P8-04 / DSH-04)."""
from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse
from sqlalchemy import select
from sqlalchemy.orm import aliased

from pigents.dashboard import deps
from pigents.dashboard.deps import templates
from pigents.dashboard.routers.tasks import PAGE_SIZE
from pigents.db.models import Agent, Message

router = APIRouter()


@router.get("/messages", response_class=HTMLResponse)
async def messages_page(
    request: Request,
    direction: str | None = None,
    platform: str | None = None,
    page: int = 1,
) -> HTMLResponse:
    page = max(1, page)
    offset = (page - 1) * PAGE_SIZE
    from_agent = aliased(Agent, name="from_agent")
    to_agent = aliased(Agent, name="to_agent")

    factory = deps.get_factory()
    async with factory() as session:
        stmt = (
            select(
                Message.id,
                Message.source,
                Message.direction,
                Message.platform,
                Message.content,
                Message.delivered_at,
                Message.created_at,
                from_agent.name.label("from_agent_name"),
                to_agent.name.label("to_agent_name"),
            )
            .join(from_agent, Message.from_agent_id == from_agent.id, isouter=True)
            .join(to_agent, Message.to_agent_id == to_agent.id, isouter=True)
            .order_by(Message.created_at.desc())
            .limit(PAGE_SIZE + 1)
            .offset(offset)
        )
        if direction:
            stmt = stmt.where(Message.direction == direction)
        if platform:
            stmt = stmt.where(Message.platform == platform)

        result = await session.execute(stmt)
        rows = result.mappings().all()
        has_next = len(rows) > PAGE_SIZE
        msgs = rows[:PAGE_SIZE]

    return templates.TemplateResponse(
        request,
        "messages.html",
        context={
            "messages": msgs,
            "filter_direction": direction,
            "filter_platform": platform,
            "page": page,
            "has_next": has_next,
        },
    )
