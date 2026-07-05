"""Agents list, agent detail, config editor, instruction files, memory, bot identities."""
from __future__ import annotations

import json
import os
import uuid
from html import escape as html_escape
from typing import Any

from fastapi import APIRouter, Form, Request, Response
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import delete, or_, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from pigents.agent.instructions import CANONICAL_ORDER, load_instructions
from pigents.agent.instructions import _cache as _instructions_cache
from pigents.dashboard import deps
from pigents.dashboard.deps import templates
from pigents.dashboard.helpers import compute_health
from pigents.dashboard.ollama_probe import fetch_installed_models, fetch_ollama_models
from pigents.db.encryption import MasterKeyMissingError, encrypt
from pigents.db.models import (
    Agent,
    AgentBotIdentity,
    AgentInstructionFile,
    AgentMemory,
    Message,
    Skill,
)

router = APIRouter()

# Fail-closed secrets: without a master key the dashboard refuses to store
# API keys / bot tokens rather than falling back to plaintext.
MASTER_KEY_MISSING_HTML = (
    '<p class="error">Cannot store this secret: <code>PIGENTS_MASTER_KEY</code> '
    "is not configured on the dashboard process. Generate one with "
    "<code>pigents init</code>, set it in the environment of every Pigents "
    "process, and retry. Secrets are never stored unencrypted.</p>"
)


async def _query_agents(
    session: AsyncSession,
) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    """Fetch agents and task count maps. Shared by full page and HTMX fragment."""
    result = await session.execute(
        select(
            Agent.id,
            Agent.name,
            Agent.role,
            Agent.status,
            Agent.last_heartbeat_at,
            Agent.heartbeat_interval,
        ).order_by(Agent.name)
    )
    agents = [
        {**dict(row), "health": compute_health(row.last_heartbeat_at, row.heartbeat_interval)}
        for row in result.mappings().all()
    ]

    task_counts = await session.execute(
        text(
            "SELECT assigned_agent_id, COUNT(*) AS total, "
            "SUM(CASE WHEN status = 'in_progress' THEN 1 ELSE 0 END) AS active "
            "FROM tasks GROUP BY assigned_agent_id"
        )
    )
    counts_by_agent: dict[str, dict[str, Any]] = {
        str(row.assigned_agent_id): {"total": row.total, "active": row.active}
        for row in task_counts
    }
    return agents, counts_by_agent


@router.get("/agents", response_class=HTMLResponse)
async def agents_list_page(request: Request) -> HTMLResponse:
    factory = deps.get_factory()
    async with factory() as session:
        agents, counts = await _query_agents(session)
    return templates.TemplateResponse(
        request, "agents.html", context={"agents": agents, "counts": counts}
    )


@router.get("/api/agents", response_class=HTMLResponse)
async def agents_fragment(request: Request) -> HTMLResponse:
    """HTMX fragment — returns just the <table> for live polling (P5-01)."""
    factory = deps.get_factory()
    async with factory() as session:
        agents, counts = await _query_agents(session)
    return templates.TemplateResponse(
        request, "_agents_table.html", context={"agents": agents, "counts": counts}
    )


# ---------------------------------------------------------------------------
# Agent detail + config editor (P5-03, P5-04, P5-06)
# ---------------------------------------------------------------------------

@router.get("/agents/{agent_id}", response_class=HTMLResponse)
async def agent_detail_page(request: Request, agent_id: uuid.UUID) -> HTMLResponse:
    factory = deps.get_factory()
    async with factory() as session:
        agent_row = (await session.execute(
            select(Agent).where(Agent.id == agent_id)
        )).scalar_one_or_none()
        if agent_row is None:
            return HTMLResponse("Agent not found", status_code=404)

        memory_rows = (await session.execute(
            select(AgentMemory)
            .where(AgentMemory.agent_id == agent_id)
            .order_by(AgentMemory.namespace, AgentMemory.key)
        )).scalars().all()

        skills_rows = (await session.execute(
            select(Skill.name).order_by(Skill.name)
        )).scalars().all()

        token_row = (await session.execute(
            text(
                "SELECT "
                "  COALESCE(SUM((details->>'tokens_used')::int) "
                "    FILTER (WHERE (details->>'escalate') = 'false'), 0) AS local_tokens, "
                "  COALESCE(SUM((details->>'tokens_used')::int) "
                "    FILTER (WHERE (details->>'escalate') = 'true'), 0) AS cloud_tokens "
                "FROM audit_log "
                "WHERE agent_id = :aid "
                "  AND (details->>'tokens_used') IS NOT NULL"
            ),
            {"aid": str(agent_id)},
        )).mappings().one()

        bot_identity_rows = (await session.execute(
            select(AgentBotIdentity)
            .where(AgentBotIdentity.agent_id == agent_id)
        )).scalars().all()

        bot_identities = {
            row.platform: {
                "has_bot_token": bool(row.bot_token_encrypted),
                "has_app_token": bool(row.app_token_encrypted),
                "enabled": row.enabled,
            }
            for row in bot_identity_rows
        }

        instructions = await load_instructions(agent_id, session)

        chat_messages = (await session.execute(
            select(Message)
            .where(
                Message.platform == "dashboard",
                or_(
                    Message.to_agent_id == agent_id,
                    Message.from_agent_id == agent_id,
                ),
            )
            .order_by(Message.created_at.asc())
            .limit(50)
        )).scalars().all()

    available_local_models = await fetch_ollama_models(agent_row.ollama_host)

    return templates.TemplateResponse(
        request,
        "agent_detail.html",
        context={
            "agent": agent_row,
            "has_api_key": bool(agent_row.cloud_api_key_encrypted),
            "memory": memory_rows,
            "all_skills": list(skills_rows),
            "local_tokens": token_row["local_tokens"],
            "cloud_tokens": token_row["cloud_tokens"],
            "bot_identities": bot_identities,
            "instructions": instructions,
            "instruction_files": list(CANONICAL_ORDER),
            "chat_history": list(chat_messages),
            "available_local_models": available_local_models,
            # T-E04: surface encryption + node-host context to the Config tab.
            "master_key_set": bool(os.environ.get("PIGENTS_MASTER_KEY")),
            "ollama_host": agent_row.ollama_host,
        },
    )


@router.post("/agents/{agent_id}/edit", response_model=None)
async def agent_edit(
    request: Request,
    agent_id: uuid.UUID,
    role: str = Form(""),
    heartbeat_interval: int = Form(60),
    cloud_provider: str = Form(""),
    cloud_model: str = Form(""),
    cloud_api_key: str = Form(""),
    enabled_skills: list[str] = Form([]),
    local_context_budget: str = Form(""),
    local_model: str = Form(""),
    local_max_tokens: str = Form(""),
) -> RedirectResponse | HTMLResponse:
    # T-E04: skills now arrive as one form field per checked checkbox. A legacy
    # comma-separated string (or an empty placeholder field) is still tolerated.
    skills_list = [
        s.strip()
        for raw in enabled_skills
        for s in raw.split(",")
        if s.strip()
    ]
    budget: int | None = int(local_context_budget) if local_context_budget.strip() else None
    max_tokens: int | None = int(local_max_tokens) if local_max_tokens.strip() else None
    factory = deps.get_factory()

    # T-C04: refuse to save a local model that isn't installed on this agent's
    # node — the agent would 404 at warmup and on every task. Skipped when the
    # node can't be reached (None): we can't verify, so we don't block the save.
    if local_model:
        async with factory() as session:
            ollama_host = (await session.execute(
                select(Agent.ollama_host).where(Agent.id == agent_id)
            )).scalar_one_or_none()
        installed = await fetch_installed_models(ollama_host)
        if installed is not None and local_model not in installed:
            return HTMLResponse(
                f'<p class="error">Model <strong>{html_escape(local_model)}</strong> '
                "is not installed "
                f"on this agent's Ollama node ({ollama_host}). Installed models: "
                f'{", ".join(installed) or "none"}. '
                f'<a href="/agents/{agent_id}">Back to agent</a></p>',
                status_code=400,
            )

    async with factory() as session:
        values: dict[str, Any] = {
            "role": role,
            "heartbeat_interval": heartbeat_interval,
            "cloud_provider": cloud_provider or None,
            "cloud_model": cloud_model or None,
            "enabled_skills": skills_list,
            "local_context_budget": budget,
            "local_model": local_model or None,
            "local_max_tokens": max_tokens,
        }
        if cloud_api_key:
            try:
                values["cloud_api_key_encrypted"] = encrypt(cloud_api_key)
            except MasterKeyMissingError:
                return HTMLResponse(MASTER_KEY_MISSING_HTML, status_code=400)
        await session.execute(
            update(Agent).where(Agent.id == agent_id).values(**values)
        )
        await session.commit()
    # T-E04: return to the Config tab the user was editing, not the page top.
    return RedirectResponse(f"/agents/{agent_id}#config", status_code=303)


# ---------------------------------------------------------------------------
# Instruction file editor (P10-09)
# ---------------------------------------------------------------------------

_ALLOWED_INSTRUCTION_FILES: frozenset[str] = frozenset(CANONICAL_ORDER)


@router.get("/api/agents/{agent_id}/instructions")
async def instructions_json(agent_id: uuid.UUID) -> dict[str, str]:
    """Return all instruction files for an agent as JSON {filename: content}."""
    factory = deps.get_factory()
    async with factory() as session:
        instructions = await load_instructions(agent_id, session)
    return {filename: instructions.get(filename, "") for filename in CANONICAL_ORDER}


@router.patch("/api/agents/{agent_id}/instructions/{filename}", response_class=HTMLResponse)
async def instruction_file_save(
    agent_id: uuid.UUID,
    filename: str,
    content: str = Form(""),
) -> HTMLResponse:
    if filename not in _ALLOWED_INSTRUCTION_FILES:
        return HTMLResponse("Unknown instruction file", status_code=400)
    factory = deps.get_factory()
    async with factory() as session:
        existing = (await session.execute(
            select(AgentInstructionFile).where(
                AgentInstructionFile.agent_id == agent_id,
                AgentInstructionFile.filename == filename,
            )
        )).scalar_one_or_none()
        if existing:
            existing.content = content
        else:
            session.add(AgentInstructionFile(
                agent_id=agent_id,
                filename=filename,
                content=content,
            ))
        await session.commit()
    _instructions_cache.pop(agent_id, None)
    return HTMLResponse('<span class="badge badge-online">Saved</span>')


# ---------------------------------------------------------------------------
# Per-agent latency stat (P12-08)
# ---------------------------------------------------------------------------

@router.get("/api/agents/{agent_id}/stats/latency", response_class=HTMLResponse)
async def agent_latency_fragment(agent_id: uuid.UUID) -> HTMLResponse:
    """HTML fragment: median response_time_ms across the last 10 completed tasks (P12-08)."""
    factory = deps.get_factory()
    async with factory() as session:
        result = await session.execute(
            text(
                "SELECT PERCENTILE_CONT(0.5) WITHIN GROUP"
                "  (ORDER BY (details->>'response_time_ms')::float) AS median_ms"
                " FROM ("
                "   SELECT details FROM audit_log"
                "   WHERE agent_id = :aid"
                "     AND event_type = 'task_completed'"
                "     AND (details->>'response_time_ms') IS NOT NULL"
                "   ORDER BY recorded_at DESC"
                "   LIMIT 10"
                " ) sub"
            ),
            {"aid": str(agent_id)},
        )
        median_ms = result.scalar_one_or_none()

    if median_ms is None:
        return HTMLResponse("—")
    return HTMLResponse(f"{int(round(median_ms)):,} ms")


# ---------------------------------------------------------------------------
# Bot identity editor (P9-08)
# ---------------------------------------------------------------------------

@router.post("/agents/{agent_id}/bot-identity")
async def bot_identity_edit(
    request: Request,
    agent_id: uuid.UUID,
    platform: str = Form(...),
    bot_token: str = Form(""),
    app_token: str = Form(""),
    enabled: bool = Form(False),
) -> Response:
    try:
        encrypted_bot = encrypt(bot_token) if bot_token else None
        encrypted_app = encrypt(app_token) if app_token else None
    except MasterKeyMissingError:
        return HTMLResponse(MASTER_KEY_MISSING_HTML, status_code=400)

    factory = deps.get_factory()
    async with factory() as session:
        existing = (await session.execute(
            select(AgentBotIdentity)
            .where(AgentBotIdentity.agent_id == agent_id)
            .where(AgentBotIdentity.platform == platform)
        )).scalar_one_or_none()

        if existing is None:
            if not encrypted_bot:
                return RedirectResponse(f"/agents/{agent_id}", status_code=303)
            session.add(AgentBotIdentity(
                agent_id=agent_id,
                platform=platform,
                bot_token_encrypted=encrypted_bot,
                app_token_encrypted=encrypted_app,
                enabled=enabled,
            ))
        else:
            values: dict[str, Any] = {"enabled": enabled}
            if encrypted_bot:
                values["bot_token_encrypted"] = encrypted_bot
            if encrypted_app:
                values["app_token_encrypted"] = encrypted_app
            await session.execute(
                update(AgentBotIdentity)
                .where(AgentBotIdentity.agent_id == agent_id)
                .where(AgentBotIdentity.platform == platform)
                .values(**values)
            )
        await session.commit()
    return RedirectResponse(f"/agents/{agent_id}", status_code=303)


@router.post("/agents/{agent_id}/bot-identity/delete")
async def bot_identity_delete(
    request: Request,
    agent_id: uuid.UUID,
    platform: str = Form(...),
) -> RedirectResponse:
    factory = deps.get_factory()
    async with factory() as session:
        await session.execute(
            delete(AgentBotIdentity)
            .where(AgentBotIdentity.agent_id == agent_id)
            .where(AgentBotIdentity.platform == platform)
        )
        await session.commit()
    return RedirectResponse(f"/agents/{agent_id}", status_code=303)


# ---------------------------------------------------------------------------
# Memory viewer inline edit (P5-04)
# ---------------------------------------------------------------------------

async def _fetch_memory(session: AsyncSession, memory_id: uuid.UUID) -> AgentMemory | None:
    return (await session.execute(
        select(AgentMemory).where(AgentMemory.id == memory_id)
    )).scalar_one_or_none()


@router.get("/agents/{agent_id}/memory/{memory_id}/edit-row", response_class=HTMLResponse)
async def memory_edit_row(
    request: Request, agent_id: uuid.UUID, memory_id: uuid.UUID
) -> HTMLResponse:
    factory = deps.get_factory()
    async with factory() as session:
        m = await _fetch_memory(session, memory_id)
    if m is None:
        return HTMLResponse("Not found", status_code=404)
    return templates.TemplateResponse(
        request, "_memory_edit_row.html", context={"m": m, "agent_id": agent_id}
    )


@router.get("/agents/{agent_id}/memory/{memory_id}/row", response_class=HTMLResponse)
async def memory_row(
    request: Request, agent_id: uuid.UUID, memory_id: uuid.UUID
) -> HTMLResponse:
    factory = deps.get_factory()
    async with factory() as session:
        m = await _fetch_memory(session, memory_id)
    if m is None:
        return HTMLResponse("Not found", status_code=404)
    return templates.TemplateResponse(
        request, "_memory_row.html", context={"m": m, "agent_id": agent_id}
    )


@router.post("/agents/{agent_id}/memory/{memory_id}/edit", response_class=HTMLResponse)
async def memory_edit(
    request: Request,
    agent_id: uuid.UUID,
    memory_id: uuid.UUID,
    value: str = Form(""),
) -> HTMLResponse:
    try:
        parsed_value = json.loads(value)
    except json.JSONDecodeError:
        parsed_value = value  # store as plain string if not valid JSON

    factory = deps.get_factory()
    async with factory() as session:
        await session.execute(
            update(AgentMemory)
            .where(AgentMemory.id == memory_id)
            .values(value=parsed_value)
        )
        await session.commit()
        m = await _fetch_memory(session, memory_id)
    return templates.TemplateResponse(
        request, "_memory_row.html", context={"m": m, "agent_id": agent_id}
    )
