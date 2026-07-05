from __future__ import annotations

import json
import logging
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from pigents.db.models import Agent, Task
from pigents.db.notify import emit_notify

logger = logging.getLogger(__name__)

# How long before a retry is rescheduled (seconds × attempt count).
RETRY_BACKOFF_SECONDS = 30

# Message tasks older than this are dropped instead of retried (T-C02) — a
# human chat answered 20 minutes late is worse than an apology.
STALE_MESSAGE_SECONDS = 600
STALE_MESSAGE_ERROR = "stale_message_dropped"
STALE_MESSAGE_APOLOGY = (
    "Sorry — I wasn't able to answer your message in time, so I've dropped it. "
    "Please send it again if you still need a reply."
)


async def create_task(
    collective_id: uuid.UUID,
    session: AsyncSession,
    assigned_agent_id: uuid.UUID | None = None,
    created_by_agent_id: uuid.UUID | None = None,
    parent_task_id: uuid.UUID | None = None,
    payload: dict[str, Any] | None = None,
    max_attempts: int = 3,
    scheduled_at: datetime | None = None,
    notify: bool = True,
) -> Task:
    """Insert a new task and NOTIFY the assigned agent (if any).

    If parent_task_id is set and the parent is not yet completed, the task
    starts in 'blocked' state (TSK-06) and will be unblocked by complete_task.
    The NOTIFY fires on commit so the receiving agent wakes immediately
    rather than waiting for its heartbeat interval. Pass notify=False for
    low-priority housekeeping tasks that should ride the next heartbeat
    instead (T-A04).
    """
    status = "pending"
    if parent_task_id is not None:
        parent_result = await session.execute(
            select(Task).where(Task.id == parent_task_id)
        )
        parent = parent_result.scalar_one_or_none()
        if parent is None or parent.status != "completed":
            status = "blocked"

    task = Task(
        collective_id=collective_id,
        assigned_agent_id=assigned_agent_id,
        created_by_agent_id=created_by_agent_id,
        parent_task_id=parent_task_id,
        payload=payload or {},
        max_attempts=max_attempts,
        scheduled_at=scheduled_at,
        status=status,
    )
    session.add(task)

    if notify and status == "pending" and assigned_agent_id is not None:
        await emit_notify(assigned_agent_id, session)

    await session.commit()
    logger.info(
        "Created task %s (status=%s) for agent %s", task.id, status, assigned_agent_id
    )
    return task


async def create_task_for_agent(
    for_agent_name: str,
    collective_id: uuid.UUID,
    session: AsyncSession,
    created_by_agent_id: uuid.UUID | None = None,
    parent_task_id: uuid.UUID | None = None,
    payload: dict[str, Any] | None = None,
    max_attempts: int = 3,
) -> Task:
    """Create a pending task assigned to a named agent (TSK-07).

    Raises ValueError if the agent name is not found in the collective.
    """
    result = await session.execute(
        select(Agent).where(
            Agent.name == for_agent_name,
            Agent.collective_id == collective_id,
        )
    )
    target = result.scalar_one_or_none()
    if target is None:
        raise ValueError(f"No agent named {for_agent_name!r} in collective {collective_id}")

    return await create_task(
        collective_id=collective_id,
        session=session,
        assigned_agent_id=target.id,
        created_by_agent_id=created_by_agent_id,
        parent_task_id=parent_task_id,
        payload=payload,
        max_attempts=max_attempts,
    )


async def checkout_pending_tasks(
    agent_id: uuid.UUID,
    session: AsyncSession,
    limit: int = 5,
) -> list[Task]:
    """Atomically claim up to *limit* pending tasks for *agent_id*.

    Uses SELECT … FOR UPDATE SKIP LOCKED so concurrent agents never double-claim.
    Message tasks are ordered first so human messages are never queued behind
    scheduled or system tasks within the same checkout batch.
    Transitions claimed tasks to in_progress and increments their attempt counter.
    """
    now = datetime.now(UTC)
    stmt = (
        select(Task)
        .where(
            Task.assigned_agent_id == agent_id,
            Task.status == "pending",
            (Task.scheduled_at == None) | (Task.scheduled_at <= now),  # noqa: E711
        )
        .order_by(
            text("CASE WHEN payload->>'type' = 'message' THEN 0 ELSE 1 END"),
            Task.created_at,
        )
        .limit(limit)
        .with_for_update(skip_locked=True)
    )
    result = await session.execute(stmt)
    tasks = list(result.scalars().all())

    for task in tasks:
        task.status = "in_progress"
        task.started_at = now
        task.attempts = (task.attempts or 0) + 1

    if tasks:
        await session.commit()
        logger.info("Checked out %d task(s) for agent %s", len(tasks), agent_id)

    return tasks


async def checkout_message_tasks(
    agent_id: uuid.UUID,
    session: AsyncSession,
    limit: int = 5,
) -> list[Task]:
    """Atomically claim pending message-type tasks only.

    Called between non-message tasks so that human messages arriving via NOTIFY
    are drained immediately rather than waiting until the next heartbeat cycle.
    """
    now = datetime.now(UTC)
    stmt = (
        select(Task)
        .where(
            Task.assigned_agent_id == agent_id,
            Task.status == "pending",
            text("payload->>'type' = 'message'"),
            (Task.scheduled_at == None) | (Task.scheduled_at <= now),  # noqa: E711
        )
        .order_by(Task.created_at)
        .limit(limit)
        .with_for_update(skip_locked=True)
    )
    result = await session.execute(stmt)
    tasks = list(result.scalars().all())

    for task in tasks:
        task.status = "in_progress"
        task.started_at = now
        task.attempts = (task.attempts or 0) + 1

    if tasks:
        await session.commit()
        logger.info("Checked out %d message task(s) for agent %s", len(tasks), agent_id)

    return tasks


async def complete_task(
    task: Task,
    result: Any,
    session: AsyncSession,
) -> None:
    task.status = "completed"
    task.result = result
    task.completed_at = datetime.now(UTC)

    # Unblock any tasks that were waiting on this one (TSK-06 / P2-09).
    blocked_result = await session.execute(
        select(Task).where(
            Task.parent_task_id == task.id,
            Task.status == "blocked",
        )
    )
    blocked_tasks = list(blocked_result.scalars().all())
    for child in blocked_tasks:
        child.status = "pending"
        if child.assigned_agent_id is not None:
            await emit_notify(child.assigned_agent_id, session)
        logger.info("Unblocked task %s (was waiting on %s)", child.id, task.id)

    await session.commit()
    logger.info("Task %s completed", task.id)


def _is_stale_message(task: Task, now: datetime) -> bool:
    """True when a message task is too old to be worth answering (T-C02)."""
    payload = task.payload if isinstance(task.payload, dict) else {}
    if payload.get("type") != "message":
        return False
    created = task.created_at
    if created is None:
        return False
    if created.tzinfo is None:
        created = created.replace(tzinfo=UTC)
    return (now - created).total_seconds() > STALE_MESSAGE_SECONDS


async def _drop_stale_message(task: Task, session: AsyncSession) -> None:
    """Mark a stale message task failed (no requeue) and apologise to the human.

    Caller is responsible for committing the session.
    """
    task.status = "failed"
    task.error = STALE_MESSAGE_ERROR
    task.completed_at = datetime.now(UTC)
    payload = task.payload if isinstance(task.payload, dict) else {}
    platform = payload.get("platform")
    platform_chat_id = payload.get("platform_chat_id")
    if platform and platform_chat_id and task.assigned_agent_id is not None:
        from pigents.messaging.router import create_outbound_message

        await create_outbound_message(
            content={"text": STALE_MESSAGE_APOLOGY},
            platform=platform,
            platform_chat_id=platform_chat_id,
            collective_id=task.collective_id,
            from_agent_id=task.assigned_agent_id,
            session=session,
            platform_thread_id=payload.get("platform_thread_id"),
        )
    logger.warning(
        "Task %s dropped — stale message (created %s, older than %ds)",
        task.id,
        task.created_at,
        STALE_MESSAGE_SECONDS,
    )


async def fail_task(
    task: Task,
    error: str,
    session: AsyncSession,
) -> None:
    if _is_stale_message(task, datetime.now(UTC)):
        await _drop_stale_message(task, session)
        await session.commit()
        return

    task.error = error
    if task.attempts >= task.max_attempts:
        task.status = "failed"
        task.completed_at = datetime.now(UTC)
        logger.warning("Task %s permanently failed after %d attempt(s)", task.id, task.attempts)
    else:
        task.status = "pending"
        task.scheduled_at = datetime.now(UTC) + timedelta(
            seconds=RETRY_BACKOFF_SECONDS * task.attempts
        )
        logger.info(
            "Task %s failed (attempt %d/%d) — requeued for retry",
            task.id,
            task.attempts,
            task.max_attempts,
        )
        if task.assigned_agent_id is not None:
            await emit_notify(task.assigned_agent_id, session)
    await session.commit()


async def recover_timed_out_tasks(
    agent_id: uuid.UUID,
    timeout_seconds: int,
    session: AsyncSession,
    exclude_ids: set[uuid.UUID] | None = None,
) -> int:
    """Find in_progress tasks for this agent stuck beyond timeout_seconds and recover them.

    Returns the number of tasks recovered.
    Tasks with remaining attempts are requeued as pending; exhausted tasks are marked failed.
    An audit_log entry is written for each recovered task (REL-02).

    *exclude_ids* holds tasks this process is actively executing right now (R5):
    with the heartbeat running concurrently with the worker, an in-flight task
    must not be recovered out from under its own executor.
    """
    cutoff = datetime.now(UTC) - timedelta(seconds=timeout_seconds)
    stmt = select(Task).where(
        Task.assigned_agent_id == agent_id,
        Task.status == "in_progress",
        Task.started_at <= cutoff,
    )
    if exclude_ids:
        stmt = stmt.where(Task.id.notin_(exclude_ids))
    result = await session.execute(stmt)
    stuck = list(result.scalars().all())
    if not stuck:
        return 0

    now = datetime.now(UTC)
    for task in stuck:
        if _is_stale_message(task, now):
            await _drop_stale_message(task, session)
            outcome = "stale_dropped"
        elif task.attempts >= task.max_attempts:
            task.status = "failed"
            task.error = (
                f"Timed out after {timeout_seconds}s "
                f"(attempt {task.attempts}/{task.max_attempts})"
            )
            task.completed_at = now
            outcome = "failed"
            logger.warning(
                "Task %s timed out — marked failed (attempts exhausted: %d/%d)",
                task.id,
                task.attempts,
                task.max_attempts,
            )
        else:
            task.status = "pending"
            task.started_at = None
            task.scheduled_at = None
            outcome = "requeued"
            logger.warning(
                "Task %s timed out — requeued as pending (attempt %d/%d)",
                task.id,
                task.attempts,
                task.max_attempts,
            )
            if task.assigned_agent_id is not None:
                await emit_notify(task.assigned_agent_id, session)

        await session.execute(
            text(
                "INSERT INTO audit_log (agent_id, event_type, details, recorded_at) "
                "VALUES (:agent_id, 'task_timeout_recovery', :details, :now)"
            ),
            {
                "agent_id": str(agent_id),
                "details": json.dumps(
                    {
                        "task_id": str(task.id),
                        "outcome": outcome,
                        "attempts": task.attempts,
                        "max_attempts": task.max_attempts,
                        "timeout_seconds": timeout_seconds,
                    }
                ),
                "now": now,
            },
        )

    await session.commit()
    logger.info("Timeout recovery: processed %d stuck task(s)", len(stuck))
    return len(stuck)


async def requeue_unrun_tasks(
    tasks: list[Task],
    session: AsyncSession,
) -> None:
    """Return checked-out-but-never-executed tasks to pending (T-A04).

    Used when the heartbeat loop defers low-priority tasks (memory_extraction)
    because message tasks arrived in the same cycle. The checkout attempt is
    rolled back so deferral never burns a retry.
    """
    for task in tasks:
        task.status = "pending"
        task.started_at = None
        task.attempts = max((task.attempts or 1) - 1, 0)
    if tasks:
        await session.commit()
        logger.debug("Requeued %d deferred task(s)", len(tasks))


async def detect_orphaned_tasks(
    agent_id: uuid.UUID,
    session: AsyncSession,
) -> list[Task]:
    """Return tasks that are stuck in in_progress for this agent (orphaned on prior restart)."""
    result = await session.execute(
        select(Task).where(
            Task.assigned_agent_id == agent_id,
            Task.status == "in_progress",
        )
    )
    return list(result.scalars().all())


async def requeue_or_resume_orphaned(
    tasks: list[Task],
    session: AsyncSession,
) -> None:
    """On agent restart, requeue orphaned in_progress tasks as pending so they are retried."""
    for task in tasks:
        if task.attempts >= task.max_attempts:
            task.status = "failed"
            task.error = "Agent restarted mid-execution — max attempts reached"
            task.completed_at = datetime.now(UTC)
            logger.warning("Orphaned task %s marked failed (max attempts reached)", task.id)
        else:
            task.status = "pending"
            task.scheduled_at = None
            logger.info("Orphaned task %s requeued as pending", task.id)
    if tasks:
        await session.commit()
