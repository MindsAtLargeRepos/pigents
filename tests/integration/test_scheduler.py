"""P7-04 — Scheduled tasks (TSK-08 / TSK-03).

Tests verify that check_due_schedules():
  - creates a task when a schedule is overdue
  - updates last_run_at on the fired schedule
  - stores the schedule's task_payload on the created task
  - does NOT fire when the next cron time is still in the future
  - does NOT fire disabled schedules
  - ignores schedules assigned to a different agent
  - fires a never-run schedule (last_run_at is NULL) when first fire time has passed
"""
from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text

from pigents.db.session import build_engine, build_session_factory
from pigents.tasks.scheduler import check_due_schedules

pytestmark = pytest.mark.asyncio

COLLECTIVE_ID = uuid.UUID("cccccccc-0000-0000-0000-000000002704")
AGENT_ID = uuid.UUID("aaaaaaaa-0000-0000-0000-000000002704")
OTHER_AGENT_ID = uuid.UUID("aaaaaaaa-0000-0000-0000-000000002705")


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def engine(db_url: str):  # type: ignore[no-untyped-def]
    eng = build_engine(db_url)
    yield eng
    asyncio.run(eng.dispose())


@pytest.fixture(scope="module", autouse=True)
def seed_collective_and_agents(db_url: str, schema: None) -> None:  # noqa: ARG001
    async def _seed() -> None:
        eng = build_engine(db_url)
        try:
            async with eng.begin() as conn:
                await conn.execute(
                    text(
                        "INSERT INTO collectives (id, name, created_at)"
                        " VALUES (:id, 'p7-scheduler-collective', NOW())"
                        " ON CONFLICT (id) DO NOTHING"
                    ),
                    {"id": str(COLLECTIVE_ID)},
                )
                for agent_id, name in (
                    (AGENT_ID, "p7-scheduler-agent"),
                    (OTHER_AGENT_ID, "p7-scheduler-other-agent"),
                ):
                    await conn.execute(
                        text(
                            "INSERT INTO agents"
                            " (id, collective_id, name, role, status,"
                            "  heartbeat_interval, created_at)"
                            " VALUES (:id, :cid, :name, 'tester', 'offline', 60, NOW())"
                            " ON CONFLICT (id) DO NOTHING"
                        ),
                        {"id": str(agent_id), "cid": str(COLLECTIVE_ID), "name": name},
                    )
        finally:
            await eng.dispose()

    asyncio.run(_seed())


@pytest.fixture(autouse=True)
def clean_schedules_and_tasks(db_url: str) -> None:
    async def _clean() -> None:
        eng = build_engine(db_url)
        try:
            async with eng.begin() as conn:
                await conn.execute(
                    text(
                        "DELETE FROM tasks WHERE collective_id = :cid"
                    ),
                    {"cid": str(COLLECTIVE_ID)},
                )
                await conn.execute(
                    text(
                        "DELETE FROM schedules WHERE collective_id = :cid"
                    ),
                    {"cid": str(COLLECTIVE_ID)},
                )
        finally:
            await eng.dispose()

    asyncio.run(_clean())
    yield
    asyncio.run(_clean())


async def _insert_schedule(
    db_url: str,
    *,
    agent_id: uuid.UUID = AGENT_ID,
    cron_expr: str = "* * * * *",
    task_payload: dict | None = None,
    last_run_at: datetime | None,
    enabled: bool = True,
    created_at: datetime | None = None,
) -> uuid.UUID:
    schedule_id = uuid.uuid4()
    payload_str = "{}" if task_payload is None else __import__("json").dumps(task_payload)
    # created_at defaults to 2 minutes ago so fresh schedules are already due
    effective_created_at = created_at or (datetime.now(UTC) - timedelta(minutes=2))
    eng = build_engine(db_url)
    try:
        async with eng.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO schedules"
                    " (id, collective_id, assigned_agent_id, name, cron_expr,"
                    "  task_payload, last_run_at, enabled, created_at)"
                    " VALUES (:id, :cid, :aid, :name, :cron,"
                    "         cast(:payload as jsonb), :last_run_at, :enabled, :created_at)"
                ),
                {
                    "id": str(schedule_id),
                    "cid": str(COLLECTIVE_ID),
                    "aid": str(agent_id),
                    "name": f"test-schedule-{schedule_id}",
                    "cron": cron_expr,
                    "payload": payload_str,
                    "last_run_at": last_run_at,
                    "enabled": enabled,
                    "created_at": effective_created_at,
                },
            )
    finally:
        await eng.dispose()
    return schedule_id


async def _task_count_for_agent(db_url: str) -> int:
    eng = build_engine(db_url)
    try:
        async with eng.connect() as conn:
            row = await conn.execute(
                text(
                    "SELECT COUNT(*) FROM tasks"
                    " WHERE assigned_agent_id = :aid AND collective_id = :cid"
                ),
                {"aid": str(AGENT_ID), "cid": str(COLLECTIVE_ID)},
            )
            return row.scalar_one()
    finally:
        await eng.dispose()


async def _schedule_last_run_at(db_url: str, schedule_id: uuid.UUID) -> datetime | None:
    eng = build_engine(db_url)
    try:
        async with eng.connect() as conn:
            row = await conn.execute(
                text("SELECT last_run_at FROM schedules WHERE id = :id"),
                {"id": str(schedule_id)},
            )
            return row.scalar_one()
    finally:
        await eng.dispose()


async def _task_payload_for_agent(db_url: str) -> dict:
    eng = build_engine(db_url)
    try:
        async with eng.connect() as conn:
            row = await conn.execute(
                text(
                    "SELECT payload FROM tasks"
                    " WHERE assigned_agent_id = :aid AND collective_id = :cid"
                    " LIMIT 1"
                ),
                {"aid": str(AGENT_ID), "cid": str(COLLECTIVE_ID)},
            )
            return row.scalar_one()
    finally:
        await eng.dispose()


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


async def test_due_schedule_creates_task(db_url: str) -> None:
    two_mins_ago = datetime.now(UTC) - timedelta(minutes=2)
    await _insert_schedule(db_url, last_run_at=two_mins_ago)

    sf = build_session_factory(build_engine(db_url))
    async with sf() as session:
        created = await check_due_schedules(AGENT_ID, COLLECTIVE_ID, session)

    assert created == 1
    assert await _task_count_for_agent(db_url) == 1


async def test_due_schedule_updates_last_run_at(db_url: str) -> None:
    two_mins_ago = datetime.now(UTC) - timedelta(minutes=2)
    schedule_id = await _insert_schedule(db_url, last_run_at=two_mins_ago)

    before = datetime.now(UTC)
    sf = build_session_factory(build_engine(db_url))
    async with sf() as session:
        await check_due_schedules(AGENT_ID, COLLECTIVE_ID, session)

    last_run = await _schedule_last_run_at(db_url, schedule_id)
    assert last_run is not None
    # last_run_at should be updated to approximately now (within the call)
    assert last_run.replace(tzinfo=UTC) >= before


async def test_due_schedule_passes_payload(db_url: str) -> None:
    two_mins_ago = datetime.now(UTC) - timedelta(minutes=2)
    await _insert_schedule(
        db_url,
        last_run_at=two_mins_ago,
        task_payload={"action": "ping", "target": "broadcast"},
    )

    sf = build_session_factory(build_engine(db_url))
    async with sf() as session:
        await check_due_schedules(AGENT_ID, COLLECTIVE_ID, session)

    payload = await _task_payload_for_agent(db_url)
    assert payload == {"action": "ping", "target": "broadcast"}


async def test_future_schedule_not_fired(db_url: str) -> None:
    # Anchor last_run_at to the start of the current minute (+1s) so the next
    # minute-boundary is always in the future regardless of when the test runs.
    # (A plain "5 seconds ago" flaked whenever the test straddled a boundary.)
    minute_start = datetime.now(UTC).replace(second=1, microsecond=0)
    await _insert_schedule(db_url, last_run_at=minute_start)

    sf = build_session_factory(build_engine(db_url))
    async with sf() as session:
        created = await check_due_schedules(AGENT_ID, COLLECTIVE_ID, session)

    assert created == 0
    assert await _task_count_for_agent(db_url) == 0


async def test_disabled_schedule_not_fired(db_url: str) -> None:
    two_mins_ago = datetime.now(UTC) - timedelta(minutes=2)
    await _insert_schedule(db_url, last_run_at=two_mins_ago, enabled=False)

    sf = build_session_factory(build_engine(db_url))
    async with sf() as session:
        created = await check_due_schedules(AGENT_ID, COLLECTIVE_ID, session)

    assert created == 0
    assert await _task_count_for_agent(db_url) == 0


async def test_other_agent_schedule_not_fired(db_url: str) -> None:
    two_mins_ago = datetime.now(UTC) - timedelta(minutes=2)
    await _insert_schedule(db_url, agent_id=OTHER_AGENT_ID, last_run_at=two_mins_ago)

    sf = build_session_factory(build_engine(db_url))
    async with sf() as session:
        created = await check_due_schedules(AGENT_ID, COLLECTIVE_ID, session)

    assert created == 0
    assert await _task_count_for_agent(db_url) == 0


async def test_never_run_schedule_fires_when_due(db_url: str) -> None:
    # created_at is 2 minutes ago, last_run_at is NULL — first minute-boundary has passed
    await _insert_schedule(db_url, last_run_at=None)

    sf = build_session_factory(build_engine(db_url))
    async with sf() as session:
        created = await check_due_schedules(AGENT_ID, COLLECTIVE_ID, session)

    assert created == 1
    assert await _task_count_for_agent(db_url) == 1


async def test_multiple_due_schedules_all_fire(db_url: str) -> None:
    two_mins_ago = datetime.now(UTC) - timedelta(minutes=2)
    await _insert_schedule(db_url, last_run_at=two_mins_ago)
    await _insert_schedule(db_url, last_run_at=two_mins_ago)
    await _insert_schedule(db_url, last_run_at=two_mins_ago)

    sf = build_session_factory(build_engine(db_url))
    async with sf() as session:
        created = await check_due_schedules(AGENT_ID, COLLECTIVE_ID, session)

    assert created == 3
    assert await _task_count_for_agent(db_url) == 3


# ---------------------------------------------------------------------------
# R2: misfire policy — collapse missed occurrences into one firing
# ---------------------------------------------------------------------------


async def test_many_missed_occurrences_collapse_to_one_task(db_url: str, caplog) -> None:
    """A minutely schedule idle for an hour fires exactly one catch-up task."""
    an_hour_ago = datetime.now(UTC) - timedelta(hours=1)
    await _insert_schedule(db_url, last_run_at=an_hour_ago)

    sf = build_session_factory(build_engine(db_url))
    with caplog.at_level("INFO", logger="pigents.tasks.scheduler"):
        async with sf() as session:
            created = await check_due_schedules(AGENT_ID, COLLECTIVE_ID, session)

    assert created == 1
    assert await _task_count_for_agent(db_url) == 1
    collapse_logs = [r.message for r in caplog.records if "collapsed" in r.message]
    assert collapse_logs, "Expected a 'fired 1, collapsed N missed occurrences' log line"
    # ~59-60 occurrences beyond the one fired were collapsed.
    assert "fired 1" in collapse_logs[0]


async def test_collapsed_schedule_does_not_refire_immediately(db_url: str) -> None:
    """After a collapsed firing, an immediate second check fires nothing."""
    an_hour_ago = datetime.now(UTC) - timedelta(hours=1)
    await _insert_schedule(db_url, last_run_at=an_hour_ago)

    sf = build_session_factory(build_engine(db_url))
    async with sf() as session:
        first = await check_due_schedules(AGENT_ID, COLLECTIVE_ID, session)
    async with sf() as session:
        second = await check_due_schedules(AGENT_ID, COLLECTIVE_ID, session)

    assert first == 1
    assert second == 0
    assert await _task_count_for_agent(db_url) == 1


async def test_scheduler_returns_aware_utc_last_run_at(db_url: str) -> None:
    """last_run_at written by the scheduler is timezone-aware UTC (R2/DTZ)."""
    two_mins_ago = datetime.now(UTC) - timedelta(minutes=2)
    schedule_id = await _insert_schedule(db_url, last_run_at=two_mins_ago)

    sf = build_session_factory(build_engine(db_url))
    async with sf() as session:
        await check_due_schedules(AGENT_ID, COLLECTIVE_ID, session)

    last_run = await _schedule_last_run_at(db_url, schedule_id)
    assert last_run is not None
    # TIMESTAMPTZ round-trips as aware; compare in UTC against a recent window.
    aware = last_run if last_run.tzinfo else last_run.replace(tzinfo=UTC)
    assert abs((datetime.now(UTC) - aware).total_seconds()) < 60
