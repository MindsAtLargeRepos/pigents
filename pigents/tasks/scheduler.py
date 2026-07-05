"""Cron-schedule dispatcher (TSK-08 / TSK-03).

On each heartbeat cycle the agent calls check_due_schedules(), which:
  1. Loads all enabled schedules assigned to this agent.
  2. For each one, uses croniter to compute the next fire time after last_run_at
     (or created_at when the schedule has never run).
  3. If that time is at or before now, creates **one** task and updates
     last_run_at.

All datetimes are timezone-aware UTC on TIMESTAMPTZ columns (R2) — croniter is
fed aware datetimes and returns aware ones, so DST/naive-comparison bugs are
structurally impossible (ruff's DTZ rules enforce this).

Misfire policy: **collapse** (R2). If an agent was down (or busy) across
several cron occurrences, exactly one task fires for all of them — a Pi-class
node must never wake to a thundering herd of catch-up tasks. The collapsed
count is logged.
"""
from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime

from croniter import croniter
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from pigents.db.models import Schedule
from pigents.tasks.board import create_task

logger = logging.getLogger(__name__)

# Upper bound on counting missed occurrences per schedule — a minutely cron
# that slept for a month would otherwise iterate ~43k times for a log line.
_MAX_MISSED_SCAN = 1000


def _aware_utc(value: datetime) -> datetime:
    """Interpret a naive datetime as UTC (TIMESTAMPTZ rows come back aware)."""
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


async def check_due_schedules(
    agent_id: uuid.UUID,
    collective_id: uuid.UUID,
    session: AsyncSession,
) -> int:
    """Spawn tasks for cron schedules assigned to this agent that are overdue.

    Fires at most one task per schedule per call (misfire policy: collapse).
    Returns the number of tasks created.
    """
    now = datetime.now(UTC)

    result = await session.execute(
        select(Schedule).where(
            Schedule.assigned_agent_id == agent_id,
            Schedule.enabled.is_(True),
        )
    )
    schedules = list(result.scalars().all())

    created = 0
    for schedule in schedules:
        base = _aware_utc(schedule.last_run_at or schedule.created_at)

        itr = croniter(schedule.cron_expr, base)
        next_fire = itr.get_next(datetime)
        if next_fire > now:
            continue

        # Count the occurrences being collapsed into this single firing.
        missed = 0
        while missed < _MAX_MISSED_SCAN and itr.get_next(datetime) <= now:
            missed += 1

        # Set last_run_at before create_task so it's flushed in the same commit.
        schedule.last_run_at = now
        await create_task(
            collective_id=collective_id,
            session=session,
            assigned_agent_id=agent_id,
            payload=dict(schedule.task_payload or {}),
        )
        created += 1
        logger.info(
            "Schedule %r: fired 1, collapsed %s missed occurrences (due since %s)",
            schedule.name,
            f"{_MAX_MISSED_SCAN}+" if missed >= _MAX_MISSED_SCAN else missed,
            next_fire.isoformat(),
        )

    return created
