"""Operational endpoints: /healthz liveness/readiness probe (Phase 4)."""
from __future__ import annotations

import asyncio

from fastapi import APIRouter
from fastapi.responses import JSONResponse
from sqlalchemy import text

from pigents.dashboard import deps

router = APIRouter()

_DB_PROBE_TIMEOUT_S = 2.0


@router.get("/healthz")
async def healthz() -> JSONResponse:
    """Unauthenticated health probe for load balancers and container healthchecks.

    200 when the process is up and the database answers ``SELECT 1`` within
    2 s; 503 (with a reason) otherwise. Exempt from the login gate — it leaks
    nothing beyond "the dashboard and its database are alive".
    """
    if deps.state.session_factory is None:
        return JSONResponse(
            {"status": "unhealthy", "database": "not initialised"}, status_code=503
        )
    try:
        async with deps.state.session_factory() as session:
            await asyncio.wait_for(
                session.execute(text("SELECT 1")), timeout=_DB_PROBE_TIMEOUT_S
            )
    except Exception:
        return JSONResponse(
            {"status": "unhealthy", "database": "unreachable"}, status_code=503
        )
    return JSONResponse({"status": "ok", "database": "ok"})
