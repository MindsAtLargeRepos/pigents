"""Dashboard chat: send, poll fallback, SSE reply stream, task status (P12, T-E01)."""
from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncGenerator
from html import escape as html_escape

from fastapi import APIRouter, Form, HTTPException
from fastapi.responses import HTMLResponse, StreamingResponse
from sqlalchemy import select

from pigents.dashboard import deps
from pigents.dashboard.sse import broadcaster, sse_frame
from pigents.db.models import Agent, Message, Task
from pigents.messaging.router import route_human_message

router = APIRouter()

_STREAM_KEEPALIVE_S = 15.0  # comment ping interval while waiting, keeps the connection warm


@router.post("/api/agents/{agent_id}/chat")
async def chat_send(
    agent_id: uuid.UUID,
    text: str = Form(...),
) -> dict[str, str]:
    """Accept a dashboard chat message and route it to the agent (P12-02).

    Creates an inbound Message row with platform="dashboard" and fires NOTIFY.
    Returns {"message_id": <uuid>} so the caller can poll for a reply (P12-03).
    """
    factory = deps.get_factory()
    async with factory() as session:
        agent_row = (await session.execute(
            select(Agent).where(Agent.id == agent_id)
        )).scalar_one_or_none()
        if agent_row is None:
            raise HTTPException(status_code=404, detail="Agent not found")

        messages = await route_human_message(
            message_text=text,
            platform="dashboard",
            platform_chat_id=f"dashboard-{agent_id}",
            collective_id=agent_row.collective_id,
            session=session,
            target_agent_id=agent_id,
        )
        await session.commit()

    return {"message_id": str(messages[0].id)}


@router.get("/api/agents/{agent_id}/chat/since", response_class=HTMLResponse)
async def chat_since(
    agent_id: uuid.UUID,
    after: uuid.UUID,
) -> HTMLResponse:
    """Return the next outbound dashboard reply as an HTML fragment (P12-03).

    Returns an empty 200 body when no reply has arrived yet — the JS caller
    checks whether the body is non-empty before stopping its poll loop.
    Returns 404 if the reference message ID is not found.
    """
    factory = deps.get_factory()
    async with factory() as session:
        ref_created_at = (await session.execute(
            select(Message.created_at).where(Message.id == after)
        )).scalar_one_or_none()
        if ref_created_at is None:
            return HTMLResponse("", status_code=404)

        reply = (await session.execute(
            select(Message)
            .where(
                Message.platform == "dashboard",
                Message.from_agent_id == agent_id,
                Message.direction == "outbound",
                Message.platform_chat_id == f"dashboard-{agent_id}",
                Message.created_at > ref_created_at,
            )
            .order_by(Message.created_at.asc())
            .limit(1)
        )).scalar_one_or_none()

        if reply is None:
            return HTMLResponse("")

        agent_name = (await session.execute(
            select(Agent.name).where(Agent.id == agent_id)
        )).scalar_one_or_none() or "Agent"

    content_text = html_escape(
        reply.content.get("text", "") if isinstance(reply.content, dict) else str(reply.content)
    )
    agent_label = html_escape(agent_name)
    time_str = reply.created_at.strftime("%H:%M UTC")
    fragment = (
        '<div style="display:flex;flex-direction:column;align-items:flex-start">'
        '<div class="md-content" style="max-width:72%;padding:var(--space-2) var(--space-3);'
        "border-radius:var(--radius-md);font-size:13px;line-height:1.4;"
        'background:var(--color-surface-raised,#f1f5f9);color:var(--color-text)">'
        f"{content_text}"
        "</div>"
        '<span style="font-size:11px;color:var(--color-muted);margin-top:2px">'
        f"{agent_label}&nbsp;&middot;&nbsp;{time_str}"
        "</span>"
        "</div>"
    )
    return HTMLResponse(fragment)


# ---------------------------------------------------------------------------
# Chat reply stream (T-E01) — Server-Sent Events over the shared LISTEN
# broadcaster (R4): every open stream shares one Postgres connection.
# ---------------------------------------------------------------------------

def _reply_payload(reply: Message, agent_name: str) -> dict[str, str]:
    """Shape an outbound Message into the JSON the chat client renders as markdown."""
    text_val = (
        reply.content.get("text", "")
        if isinstance(reply.content, dict)
        else str(reply.content)
    )
    return {
        "text": text_val,
        "label": agent_name,
        "time": reply.created_at.strftime("%H:%M UTC"),
    }


@router.get("/api/agents/{agent_id}/chat/stream")
async def chat_stream(agent_id: uuid.UUID, after: uuid.UUID) -> StreamingResponse:
    """Stream the next outbound dashboard reply via SSE (T-E01).

    Subscribes to the shared ``pigents_outbound_dashboard`` broadcaster (R4)
    and emits an ``event: reply`` frame the moment the agent's reply lands —
    however long that takes. There is no give-up timeout: the client keeps its
    thinking bubble until the reply arrives or it navigates away. On every
    keepalive tick the database is re-checked too, so a NOTIFY lost while the
    shared LISTEN connection reconnects delays a reply by at most one tick.
    """
    factory = deps.get_factory()
    async with factory() as session:
        ref_created_at = (await session.execute(
            select(Message.created_at).where(Message.id == after)
        )).scalar_one_or_none()
        agent_name = (await session.execute(
            select(Agent.name).where(Agent.id == agent_id)
        )).scalar_one_or_none()

    chat_id = f"dashboard-{agent_id}"

    async def _fetch_reply() -> Message | None:
        async with factory() as session:
            return (await session.execute(
                select(Message)
                .where(
                    Message.platform == "dashboard",
                    Message.from_agent_id == agent_id,
                    Message.direction == "outbound",
                    Message.platform_chat_id == chat_id,
                    Message.created_at > ref_created_at,
                )
                .order_by(Message.created_at.asc())
                .limit(1)
            )).scalar_one_or_none()

    async def _gen() -> AsyncGenerator[str, None]:
        if ref_created_at is None or agent_name is None:
            yield sse_frame("error", {"message": "unknown agent or message id"})
            return

        # Reply may already exist (raced the POST→stream connect) — short-circuit.
        reply = await _fetch_reply()
        if reply is not None:
            yield sse_frame("reply", _reply_payload(reply, agent_name))
            yield sse_frame("done", {})
            return

        if not broadcaster.running:  # not initialised (e.g. unit test without lifespan)
            yield sse_frame("error", {"message": "stream unavailable"})
            return

        with broadcaster.subscribe() as queue:
            # Re-check after subscribing: the reply could have committed in the
            # window between the first fetch and the subscription.
            reply = await _fetch_reply()
            if reply is not None:
                yield sse_frame("reply", _reply_payload(reply, agent_name))
                yield sse_frame("done", {})
                return

            while True:
                try:
                    await asyncio.wait_for(queue.get(), timeout=_STREAM_KEEPALIVE_S)
                except TimeoutError:
                    yield ": keepalive\n\n"
                    # Fall through to the re-check below — covers a NOTIFY
                    # missed while the shared LISTEN connection reconnected.
                else:
                    # Coalesce any backlog — we re-query the DB regardless.
                    while not queue.empty():
                        queue.get_nowait()
                reply = await _fetch_reply()
                if reply is not None:
                    yield sse_frame("reply", _reply_payload(reply, agent_name))
                    yield sse_frame("done", {})
                    return

    return StreamingResponse(
        _gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.get("/api/agents/{agent_id}/chat/status")
async def chat_status(agent_id: uuid.UUID, after: uuid.UUID) -> dict[str, str | None]:
    """Report the lifecycle state of the task spawned by an inbound chat message (T-E01).

    The chat UI polls this to show ``queued → running → done`` under the thinking
    bubble. The task is linked to the message via ``payload->>'message_id'``; before
    the agent's heartbeat picks the message up there is no task yet, which we report
    as ``queued``.
    """
    factory = deps.get_factory()
    async with factory() as session:
        row = (await session.execute(
            select(Task.status)
            .where(
                Task.assigned_agent_id == agent_id,
                Task.payload["message_id"].astext == str(after),
            )
            .order_by(Task.created_at.desc())
            .limit(1)
        )).scalar_one_or_none()

    state_map = {
        None: "queued",
        "pending": "queued",
        "in_progress": "running",
        "completed": "done",
        "failed": "failed",
        "cancelled": "cancelled",
        "blocked": "blocked",
    }
    return {"status": row, "state": state_map.get(row, "queued")}
