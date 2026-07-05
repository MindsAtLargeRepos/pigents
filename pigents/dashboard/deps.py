"""Shared dashboard wiring: process state, settings cache, auth helpers, templates.

The dashboard is a single process. Every router and middleware reads its
runtime wiring (session factory, raw DSN, cached settings, session epoch,
login rate limiter) from the module-level ``state`` object, which the app
lifespan populates. Unit tests drive routers without lifespan by assigning
``state.session_factory`` directly.
"""
from __future__ import annotations

import logging
from pathlib import Path

from fastapi import Request
from fastapi.templating import Jinja2Templates
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from pigents.dashboard import auth, csrf
from pigents.dashboard.auth import SESSION_COOKIE
from pigents.settings import DashboardSettings

logger = logging.getLogger(__name__)

TEMPLATES_DIR = Path(__file__).parent / "templates"
STATIC_DIR = Path(__file__).parent / "static"


class DashboardState:
    """Mutable per-process wiring, populated by the app lifespan."""

    def __init__(self) -> None:
        self.session_factory: async_sessionmaker[AsyncSession] | None = None
        # Raw (driver-less) DSN used by the shared SSE LISTEN connection
        # (asyncpg can't parse the postgresql+asyncpg:// SQLAlchemy prefix).
        self.raw_dsn: str | None = None
        # DashboardSettings is loaded lazily and cached. A real server fails
        # closed: lifespan constructs the settings strictly and aborts startup
        # on any missing variable. The lazy/None path exists only for unit
        # tests that drive the ASGI app without running lifespan — there, auth
        # behaves as unconfigured.
        self.settings: DashboardSettings | None = None
        self.settings_load_attempted: bool = False
        self.session_epoch = auth.SessionEpoch()
        self.login_limiter = auth.LoginRateLimiter()


state = DashboardState()


def get_factory() -> async_sessionmaker[AsyncSession]:
    assert state.session_factory is not None, "Dashboard not initialised"
    return state.session_factory


def get_settings() -> DashboardSettings | None:
    if not state.settings_load_attempted:
        state.settings_load_attempted = True
        try:
            state.settings = DashboardSettings()  # type: ignore[call-arg]  # env-driven
        except ValidationError:
            state.settings = None
        else:
            if state.settings.insecure_no_auth:
                logger.warning(
                    "PIGENTS_INSECURE_NO_AUTH=true — dashboard authentication and "
                    "CSRF protection are DISABLED. Never expose this instance "
                    "beyond localhost."
                )
    return state.settings


def auth_active() -> bool:
    """True when the login gate (and CSRF protection) is enforced."""
    settings = get_settings()
    return settings is not None and not settings.insecure_no_auth


def csrf_token() -> str:
    settings = get_settings()
    if settings is None:
        return ""
    return csrf.issue_csrf(settings.session_secret)


def reset_auth_state() -> None:
    """Test hook: forget cached settings, epoch, and rate-limit state."""
    state.settings = None
    state.settings_load_attempted = False
    state.session_epoch = auth.SessionEpoch()
    state.login_limiter = auth.LoginRateLimiter()


def client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


async def is_authenticated(request: Request, settings: DashboardSettings) -> bool:
    epoch = await state.session_epoch.get(state.session_factory)
    return auth.verify_session(
        request.cookies.get(SESSION_COOKIE),
        settings.session_secret,
        settings.session_max_age,
        epoch,
    )


templates = Jinja2Templates(directory=str(TEMPLATES_DIR))
templates.env.globals["collective_name"] = "Pigents"
# Exposed to templates: base.html shows Sign-out links only when the gate is
# on, and injects the CSRF token into every page (meta tag + hx-headers).
templates.env.globals["auth_enabled"] = auth_active
templates.env.globals["csrf_token"] = csrf_token
