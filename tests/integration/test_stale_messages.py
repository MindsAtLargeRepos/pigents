"""T-C02 — staleness policy for message tasks.

A failed or timed-out message task older than STALE_MESSAGE_SECONDS is dropped
(no requeue) with error stale_message_dropped, and the human receives a
one-line apology instead of an answer to a 20-minute-old question (or three
answers from three retries).
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from pigents.db.models import Message, Task
from pigents.db.session import build_engine, build_session_factory
from pigents.tasks.board import (
    STALE_MESSAGE_ERROR,
    fail_task,
    recover_timed_out_tasks,
)

from .conftest import AGENT_A_ID, TEST_COLLECTIVE_ID

_PLATFORM = "dashboard"
_CHAT_ID = "chat-stale-test"


def _message_payload() -> dict:
    return {
        "type": "message",
        "description": "What time is it?",
        "platform": _PLATFORM,
        "platform_chat_id": _CHAT_ID,
    }


def _make_task(
    *,
    payload: dict,
    age_minutes: float,
    status: str = "in_progress",
    attempts: int = 1,
    max_attempts: int = 3,
) -> Task:
    now = datetime.now(UTC)
    return Task(
        collective_id=TEST_COLLECTIVE_ID,
        assigned_agent_id=AGENT_A_ID,
        payload=payload,
        status=status,
        attempts=attempts,
        max_attempts=max_attempts,
        created_at=now - timedelta(minutes=age_minutes),
        started_at=now - timedelta(minutes=age_minutes),
    )


async def _fetch_apologies(session) -> list[Message]:
    result = await session.execute(
        select(Message).where(
            Message.direction == "outbound",
            Message.platform == _PLATFORM,
            Message.platform_chat_id == _CHAT_ID,
        )
    )
    return list(result.scalars().all())


@pytest.mark.asyncio
async def test_fail_task_drops_stale_message_with_apology(db_url, schema, seeded_agents, reset_db):  # noqa: ARG001
    engine = build_engine(db_url)
    sf = build_session_factory(engine)
    try:
        async with sf() as session:
            task = _make_task(payload=_message_payload(), age_minutes=20)
            session.add(task)
            await session.commit()

            await fail_task(task, "LLM timed out", session)

            assert task.status == "failed"
            assert task.error == STALE_MESSAGE_ERROR
            assert task.completed_at is not None

            apologies = await _fetch_apologies(session)
            assert len(apologies) == 1
            assert "sorry" in apologies[0].content["text"].lower()
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_fail_task_still_retries_fresh_message(db_url, schema, seeded_agents, reset_db):  # noqa: ARG001
    engine = build_engine(db_url)
    sf = build_session_factory(engine)
    try:
        async with sf() as session:
            task = _make_task(payload=_message_payload(), age_minutes=1)
            session.add(task)
            await session.commit()

            await fail_task(task, "LLM timed out", session)

            assert task.status == "pending"
            assert task.error == "LLM timed out"
            assert await _fetch_apologies(session) == []
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_recover_timed_out_drops_stale_message(db_url, schema, seeded_agents, reset_db):  # noqa: ARG001
    """Simulated timeout on an old message task → no retry, apology delivered."""
    engine = build_engine(db_url)
    sf = build_session_factory(engine)
    try:
        async with sf() as session:
            task = _make_task(payload=_message_payload(), age_minutes=20, attempts=1)
            session.add(task)
            await session.commit()
            task_id = task.id

            recovered = await recover_timed_out_tasks(AGENT_A_ID, timeout_seconds=600, session=session)
            assert recovered == 1

        async with sf() as session:
            row = (await session.execute(select(Task).where(Task.id == task_id))).scalar_one()
            assert row.status == "failed"
            assert row.error == STALE_MESSAGE_ERROR
            assert len(await _fetch_apologies(session)) == 1
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_recover_timed_out_still_requeues_stale_non_message(db_url, schema, seeded_agents, reset_db):  # noqa: ARG001
    """Staleness only applies to human messages — background tasks keep retrying."""
    engine = build_engine(db_url)
    sf = build_session_factory(engine)
    try:
        async with sf() as session:
            task = _make_task(
                payload={"type": "scheduled", "description": "weekly report"},
                age_minutes=20,
                attempts=1,
            )
            session.add(task)
            await session.commit()
            task_id = task.id

            await recover_timed_out_tasks(AGENT_A_ID, timeout_seconds=600, session=session)

        async with sf() as session:
            row = (await session.execute(select(Task).where(Task.id == task_id))).scalar_one()
            assert row.status == "pending"
            assert await _fetch_apologies(session) == []
    finally:
        await engine.dispose()
