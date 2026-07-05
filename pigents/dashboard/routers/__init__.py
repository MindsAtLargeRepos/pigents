"""Dashboard routers, one module per page/feature area.

``all_routers`` preserves the registration order of the pre-split monolith.
"""
from __future__ import annotations

from fastapi import APIRouter

from pigents.dashboard.routers import (
    agents,
    audit,
    chat,
    messages,
    overview,
    schedules,
    session,
    system,
    tasks,
)

all_routers: list[APIRouter] = [
    session.router,
    overview.router,
    agents.router,
    chat.router,
    tasks.router,
    audit.router,
    messages.router,
    schedules.router,
    system.router,
]
