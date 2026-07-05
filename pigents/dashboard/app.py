"""Dashboard app assembly: lifespan, app factory, uvicorn entrypoint (Phase 4).

Route handlers live in ``pigents/dashboard/routers/``; shared process state
and template wiring in ``deps.py``; CSRF + login-gate middleware in
``middleware.py``; the shared SSE LISTEN broadcaster in ``sse.py``.
"""
from __future__ import annotations

import logging
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker

from pigents.dashboard import sse
from pigents.dashboard.deps import (
    STATIC_DIR as STATIC_DIR,
)
from pigents.dashboard.deps import (
    TEMPLATES_DIR as TEMPLATES_DIR,
)
from pigents.dashboard.deps import (
    state as state,
)
from pigents.dashboard.deps import (
    templates,
)
from pigents.dashboard.middleware import CSRFMiddleware, auth_gate
from pigents.dashboard.routers import all_routers
from pigents.db.notify import _to_raw_dsn
from pigents.db.session import build_engine
from pigents.settings import DashboardSettings

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    # Strict, fail-closed settings load: a missing PIGENTS_SESSION_SECRET or
    # admin hash aborts startup here with pydantic's readable error.
    settings = DashboardSettings()  # type: ignore[call-arg]  # env-driven
    engine = build_engine(settings.database_url)
    state.session_factory = async_sessionmaker(engine, expire_on_commit=False)
    state.raw_dsn = _to_raw_dsn(settings.database_url)
    await sse.broadcaster.start(state.raw_dsn)
    try:
        async with state.session_factory() as session:
            name = (await session.execute(
                text("SELECT name FROM collectives ORDER BY created_at LIMIT 1")
            )).scalar_one_or_none()
        if name:
            templates.env.globals["collective_name"] = name
    except Exception:  # noqa: BLE001 — sidebar label is non-critical
        logger.warning("could not load collective name for sidebar", exc_info=True)
    yield
    await sse.broadcaster.stop()
    await engine.dispose()


def create_app() -> FastAPI:
    """Build the dashboard ASGI app: static files, middleware, all routers."""
    app = FastAPI(title="Pigents Dashboard", lifespan=lifespan)
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")
    # CSRF middleware is added first, the auth gate second, so the gate runs
    # first: unauthenticated requests bounce before any CSRF check.
    app.add_middleware(CSRFMiddleware)
    app.middleware("http")(auth_gate)
    for router in all_routers:
        app.include_router(router)
    return app


app = create_app()


def main() -> None:
    import uvicorn

    # Fail closed before binding a socket: a missing PIGENTS_SESSION_SECRET or
    # admin password hash aborts here with a readable error.
    try:
        settings = DashboardSettings()  # type: ignore[call-arg]  # env-driven
    except ValidationError as exc:
        raise SystemExit(f"Dashboard configuration invalid:\n{exc}") from None
    uvicorn.run(
        "pigents.dashboard.app:app",
        host=settings.dashboard_host,
        port=settings.dashboard_port,
        reload=False,
    )


__all__ = [
    "app",
    "create_app",
    "lifespan",
    "main",
    "state",
    "STATIC_DIR",
    "TEMPLATES_DIR",
]


if __name__ == "__main__":
    main()
