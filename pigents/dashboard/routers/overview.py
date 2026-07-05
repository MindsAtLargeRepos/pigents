"""Overview page: agent grid, cluster strip, stat cards, top-bar clock."""
from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from pigents.dashboard import deps
from pigents.dashboard.deps import templates
from pigents.dashboard.helpers import compute_health, fmt_duration, fmt_ms, time_delta
from pigents.dashboard.ollama_probe import ollama_reachable
from pigents.db.models import Agent

router = APIRouter()


async def compute_stat(session: AsyncSession, metric: str) -> int:
    """Return the integer value for a dashboard stat card metric."""
    queries: dict[str, str] = {
        "agents_online": (
            "SELECT COUNT(*) FROM agents "
            "WHERE last_heartbeat_at IS NOT NULL "
            "AND last_heartbeat_at >= now() - (heartbeat_interval * 2 || ' seconds')::interval"
        ),
        "agents_offline": (
            "SELECT COUNT(*) FROM agents "
            "WHERE last_heartbeat_at IS NULL "
            "OR last_heartbeat_at < now() - (heartbeat_interval * 2 || ' seconds')::interval"
        ),
        "tasks_pending":    "SELECT COUNT(*) FROM tasks WHERE status = 'pending'",
        "tasks_in_progress": "SELECT COUNT(*) FROM tasks WHERE status = 'in_progress'",
        "tasks_completed_today": (
            "SELECT COUNT(*) FROM tasks WHERE status = 'completed' "
            "AND completed_at >= CURRENT_DATE"
        ),
        "tasks_failed_today": (
            "SELECT COUNT(*) FROM tasks WHERE status = 'failed' "
            "AND completed_at >= CURRENT_DATE"
        ),
    }
    sql = queries.get(metric)
    if sql is None:
        return 0
    result = await session.execute(text(sql))
    return int(result.scalar_one() or 0)


async def _query_agent_grid(session: AsyncSession) -> list[dict[str, Any]]:
    """Fetch per-agent live status for the overview grid (T-E03).

    Each row carries the current in-progress task label, how long it has been in
    that state (so a wedged agent on a 150 s generation is visible, not just
    'online'), the last completed task's response time, and the lifetime
    local/cloud token split.
    """
    result = await session.execute(text("""
        SELECT
            a.id,
            a.name,
            a.status,
            a.last_heartbeat_at,
            a.heartbeat_interval,
            t.payload AS current_task_payload,
            t.started_at AS current_task_started_at,
            lr.response_time_ms AS last_response_time_ms
        FROM agents a
        LEFT JOIN LATERAL (
            SELECT payload, started_at FROM tasks
            WHERE assigned_agent_id = a.id AND status = 'in_progress'
            ORDER BY started_at DESC NULLS LAST
            LIMIT 1
        ) t ON true
        LEFT JOIN LATERAL (
            SELECT (details->>'response_time_ms')::float AS response_time_ms
            FROM audit_log
            WHERE agent_id = a.id
              AND (details->>'response_time_ms') IS NOT NULL
            ORDER BY created_at DESC
            LIMIT 1
        ) lr ON true
        ORDER BY a.name
    """))
    grid_rows = result.mappings().all()

    token_result = await session.execute(text("""
        SELECT agent_id,
          COALESCE(SUM((details->>'tokens_used')::int)
            FILTER (WHERE (details->>'escalate') = 'false'), 0) AS local_tokens,
          COALESCE(SUM((details->>'tokens_used')::int)
            FILTER (WHERE (details->>'escalate') = 'true'), 0) AS cloud_tokens
        FROM audit_log
        WHERE (details->>'tokens_used') IS NOT NULL
        GROUP BY agent_id
    """))
    tokens_by_agent = {
        str(r.agent_id): (int(r.local_tokens or 0), int(r.cloud_tokens or 0))
        for r in token_result
    }

    now = datetime.now(UTC)
    agents = []
    for row in grid_rows:
        heartbeat_health = compute_health(row["last_heartbeat_at"], row["heartbeat_interval"])
        health = "offline" if heartbeat_health == "offline" else row["status"]
        payload = row["current_task_payload"]
        if payload:
            if isinstance(payload, dict):
                raw = payload.get("description") or payload.get("type") or "in progress"
                current_task: str | None = raw[:60]
            else:
                current_task = str(payload)[:60]
        else:
            current_task = None

        started = row["current_task_started_at"]
        seconds_in_state = (
            int((now - started).total_seconds()) if started is not None else None
        )
        local_tokens, cloud_tokens = tokens_by_agent.get(str(row["id"]), (0, 0))

        agents.append({
            "id": row["id"],
            "name": row["name"],
            "initials": row["name"][:2].upper(),
            "health": health,
            "heartbeat_delta": time_delta(row["last_heartbeat_at"]),
            "current_task": current_task,
            "seconds_in_state": fmt_duration(seconds_in_state),
            "last_response": fmt_ms(row["last_response_time_ms"]),
            "local_tokens": local_tokens,
            "cloud_tokens": cloud_tokens,
        })
    return agents


async def _query_cluster_strip(session: AsyncSession) -> dict[str, Any]:
    """Cluster-wide health for the overview strip (T-E03): task backlog + node reachability."""
    pending = await compute_stat(session, "tasks_pending")
    in_progress = await compute_stat(session, "tasks_in_progress")
    host_rows = (await session.execute(
        select(Agent.ollama_host).where(Agent.ollama_host.isnot(None)).distinct()
    )).scalars().all()
    hosts = sorted({h for h in host_rows if h is not None})
    reachable = await asyncio.gather(*(ollama_reachable(h) for h in hosts))
    nodes = [{"host": h, "reachable": ok} for h, ok in zip(hosts, reachable)]
    return {"pending": pending, "in_progress": in_progress, "nodes": nodes}


@router.get("/", response_class=HTMLResponse)
async def overview_page(request: Request) -> HTMLResponse:
    factory = deps.get_factory()
    async with factory() as session:
        agents = await _query_agent_grid(session)
        cluster = await _query_cluster_strip(session)
    return templates.TemplateResponse(
        request, "overview.html", context={"agents": agents, "cluster": cluster}
    )


@router.get("/api/overview/agents", response_class=HTMLResponse)
async def overview_agents_fragment(request: Request) -> HTMLResponse:
    """HTMX fragment — the live agent grid (T-E03; polled every 10s)."""
    factory = deps.get_factory()
    async with factory() as session:
        agents = await _query_agent_grid(session)
    return templates.TemplateResponse(request, "_agent_grid.html", context={"agents": agents})


@router.get("/api/overview/cluster", response_class=HTMLResponse)
async def overview_cluster_fragment(request: Request) -> HTMLResponse:
    """HTMX fragment — the cluster strip (T-E03; polled every 30s, reachability cached 30s)."""
    factory = deps.get_factory()
    async with factory() as session:
        cluster = await _query_cluster_strip(session)
    return templates.TemplateResponse(request, "_cluster_strip.html", context={"cluster": cluster})


@router.get("/api/time", response_class=HTMLResponse)
async def time_fragment() -> HTMLResponse:
    """HTML fragment for the top-bar clock (P10-07; polled every 60s)."""
    now = datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC")
    return HTMLResponse(now)


@router.get("/api/stats/{metric}", response_class=HTMLResponse)
async def stats_fragment(metric: str) -> HTMLResponse:
    """HTML fragment for stat cards — returns an integer as plain text."""
    factory = deps.get_factory()
    async with factory() as session:
        value = await compute_stat(session, metric)
    return HTMLResponse(str(value))
