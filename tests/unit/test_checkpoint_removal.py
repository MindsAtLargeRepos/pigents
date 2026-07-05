"""T-C01 — checkpointing removed: bookkeeping can never fail a task.

write_checkpoint ran up to 3× per task with its own commit; FK violations
(task deleted between checkout and checkpoint) failed otherwise-healthy work,
and nothing ever read task_sessions.graph_state back. The executors must no
longer touch the database at all — a DB outage mid-inference cannot poison
the LLM result.
"""
from __future__ import annotations

import uuid
from unittest.mock import AsyncMock, MagicMock

import pytest

from pigents.agent.graph import GraphState, execute_cloud, execute_local
from pigents.tasks import board


def _state(**overrides) -> GraphState:
    base = GraphState(
        task_id=str(uuid.uuid4()), agent_id=str(uuid.uuid4()),
        collective_id=str(uuid.uuid4()),
        task_description="What is my name?", task_type="message",
        system_context="You are Dennis.", agent_memories="",
        conversation_history=[],
        escalate=False, escalation_reason="", escalation_method="heuristic_local",
        llm_result="", tokens_used=0, spawned_tasks=[], skill_call={},
        skill_result="", error="", node_timings={},
    )
    return {**base, **overrides}  # type: ignore[return-value]


def _exploding_factory() -> MagicMock:
    """A session factory that fails the test if any node opens a session."""
    return MagicMock(side_effect=AssertionError("executor must not touch the DB"))


def test_write_checkpoint_is_gone():
    assert not hasattr(board, "write_checkpoint")


@pytest.mark.asyncio
async def test_execute_local_never_opens_a_db_session():
    local = MagicMock()
    local.chat = AsyncMock(return_value=("answer", 10))
    config = {
        "configurable": {
            "local_client": local,
            "cloud_client": None,
            "session_factory": _exploding_factory(),
        }
    }

    result = await execute_local(_state(), config)

    assert result["llm_result"] == "answer"
    assert not result.get("error")


@pytest.mark.asyncio
async def test_execute_cloud_never_opens_a_db_session():
    cloud = MagicMock()
    cloud.chat = AsyncMock(return_value=("cloud answer", 20))
    config = {
        "configurable": {
            "local_client": MagicMock(),
            "cloud_client": cloud,
            "session_factory": _exploding_factory(),
            "force_escalate": False,
        }
    }

    result = await execute_cloud(_state(escalation_method="heuristic_cloud"), config)

    assert result["llm_result"] == "cloud answer"
    assert not result.get("error")
