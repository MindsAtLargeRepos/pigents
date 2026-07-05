"""T-C05 — retention housekeeping for append-only tables.

A type=housekeeping task routes straight from load_context to run_housekeeping
(no LLM call) and deletes: heartbeat_log > 7 days, audit_log > 90 days,
delivered messages > 30 days.
"""
from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text

from pigents.agent.graph import GraphState, _route_after_load, run_housekeeping
from pigents.db.session import build_engine, build_session_factory

from .conftest import AGENT_A_ID, TEST_COLLECTIVE_ID


def _state(task_type: str = "housekeeping") -> GraphState:
    base = GraphState(
        task_id=str(uuid.uuid4()), agent_id=str(AGENT_A_ID),
        collective_id=str(TEST_COLLECTIVE_ID),
        task_description="Daily DB retention cleanup", task_type=task_type,
        system_context="", agent_memories="", conversation_history=[],
        escalate=False, escalation_reason="", escalation_method="",
        llm_result="", tokens_used=0, spawned_tasks=[], skill_call={},
        skill_result="", error="", node_timings={},
    )
    return base


def test_route_after_load_sends_housekeeping_to_cleanup_node():
    assert _route_after_load(_state()) == "run_housekeeping"
    assert _route_after_load(_state(task_type="message")) == "escalation_decision"


async def _seed_rows(engine) -> dict[str, uuid.UUID]:
    """Insert one expired and one fresh row per retention-managed table."""
    now = datetime.now(UTC)
    ids = {
        "old_msg": uuid.uuid4(),
        "new_msg": uuid.uuid4(),
        "undelivered_old_msg": uuid.uuid4(),
        "task": uuid.uuid4(),
    }
    async with engine.begin() as conn:
        for age_days in (8, 1):
            await conn.execute(
                text(
                    "INSERT INTO heartbeat_log (agent_id, status, tasks_processed, recorded_at)"
                    " VALUES (:aid, 'ok', 0, :at)"
                ),
                {"aid": str(AGENT_A_ID), "at": now - timedelta(days=age_days)},
            )
        for age_days in (91, 1):
            await conn.execute(
                text(
                    "INSERT INTO audit_log (agent_id, event_type, details, recorded_at)"
                    " VALUES (:aid, 'task_completed', :details, :at)"
                ),
                {
                    "aid": str(AGENT_A_ID),
                    "details": json.dumps({}),
                    "at": now - timedelta(days=age_days),
                },
            )
        for key, delivered_age in (("old_msg", 31), ("new_msg", 1), ("undelivered_old_msg", None)):
            await conn.execute(
                text(
                    "INSERT INTO messages (id, collective_id, from_agent_id, direction, source,"
                    " platform, platform_chat_id, content, delivered_at, created_at)"
                    " VALUES (:id, :cid, :aid, 'outbound', 'agent', 'dashboard', 'c1',"
                    " cast(:content as jsonb), :delivered, :created)"
                ),
                {
                    "id": str(ids[key]),
                    "cid": str(TEST_COLLECTIVE_ID),
                    "aid": str(AGENT_A_ID),
                    "content": json.dumps({"text": "hi"}),
                    "delivered": (
                        now - timedelta(days=delivered_age) if delivered_age else None
                    ),
                    "created": now - timedelta(days=40),
                },
            )
        await conn.execute(
            text(
                "INSERT INTO tasks (id, collective_id, assigned_agent_id, status, payload, created_at)"
                " VALUES (:id, :cid, :aid, 'completed', '{}', :at)"
            ),
            {"id": str(ids["task"]), "cid": str(TEST_COLLECTIVE_ID), "aid": str(AGENT_A_ID), "at": now},
        )
    return ids


async def _count(engine, sql: str) -> int:
    async with engine.connect() as conn:
        return (await conn.execute(text(sql))).scalar() or 0


@pytest.mark.asyncio
async def test_run_housekeeping_deletes_only_expired_rows(db_url, schema, seeded_agents, reset_db):  # noqa: ARG001
    engine = build_engine(db_url)
    sf = build_session_factory(engine)
    try:
        ids = await _seed_rows(engine)

        result = await run_housekeeping(_state(), {"configurable": {"session_factory": sf}})

        assert not result.get("error")
        # No LLM was involved: the only timing recorded is the cleanup node itself.
        assert set(result["node_timings"]) == {"run_housekeeping"}
        assert result["llm_result"].startswith("housekeeping: deleted")

        assert await _count(engine, "SELECT COUNT(*) FROM heartbeat_log") == 1
        assert await _count(engine, "SELECT COUNT(*) FROM audit_log") == 1
        remaining_msgs = await _count(engine, "SELECT COUNT(*) FROM messages")
        # Old delivered message purged; fresh delivered and undelivered-old kept.
        assert remaining_msgs == 2
        undelivered_kept = await _count(
            engine,
            f"SELECT COUNT(*) FROM messages WHERE id = '{ids['undelivered_old_msg']}'",
        )
        assert undelivered_kept == 1
    finally:
        await engine.dispose()
