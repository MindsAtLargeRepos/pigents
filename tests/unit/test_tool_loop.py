"""T-B03 — skill results feed back into the model, not the human.

Covers: use_skill appending the tool exchange to tool_messages, routing back
into the initiating executor, the MAX_TOOL_ITERATIONS cap with the forced
final answer, and the full graph producing prose (never raw JSON) as the
outbound reply.
"""
from __future__ import annotations

import json
import uuid
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from pigents.agent.graph import (
    MAX_TOOL_ITERATIONS,
    GraphState,
    _assemble_messages,
    _route_after_execute,
    _route_after_skill,
    build_graph,
    use_skill,
)
from pigents.skills.loader import SkillManifest

SKILL_CALL_JSON = json.dumps(
    {"skill_call": {"skill": "web_search", "input": {"query": "capital of France"}}}
)
PROSE_ANSWER = "Paris is the capital of France."


def _manifest() -> SkillManifest:
    return SkillManifest(
        name="web_search",
        description="Search the web.",
        input_schema={"query": "str"},
        path=Path("skills/web_search.py"),
    )


def _state(**overrides) -> GraphState:
    base = GraphState(
        task_id=str(uuid.uuid4()), agent_id=str(uuid.uuid4()),
        collective_id=str(uuid.uuid4()),
        task_description="What is the capital of France? Look it up.",
        task_type="message",
        system_context="You are Dennis.", agent_memories="",
        conversation_history=[],
        escalate=False, escalation_reason="", escalation_method="heuristic_local",
        llm_result="", tokens_used=0, spawned_tasks=[], skill_call={},
        skill_result="", tool_messages=[], tool_iterations=0, executor="",
        spawn_rejected=0, error="", node_timings={},
    )
    return {**base, **overrides}  # type: ignore[return-value]


def _session_factory() -> MagicMock:
    session = AsyncMock()
    cm = MagicMock()
    cm.__aenter__ = AsyncMock(return_value=session)
    cm.__aexit__ = AsyncMock(return_value=False)
    return MagicMock(return_value=cm)


def _config(**overrides) -> dict:
    configurable = {
        "session_factory": _session_factory(),
        "local_client": MagicMock(),
        "cloud_client": None,
        "collective_id": uuid.uuid4(),
        "task_obj": MagicMock(),
        "agent_name": "dennis",
        "available_skills": {"web_search": _manifest()},
        "force_escalate": False,
    }
    configurable.update(overrides)
    return {"configurable": configurable}


# ---------------------------------------------------------------------------
# Node-level behavior
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_use_skill_feeds_result_back_not_to_human():
    state = _state(
        llm_result=SKILL_CALL_JSON,
        skill_call={"skill": "web_search", "input": {"query": "capital of France"}},
    )

    with patch(
        "pigents.skills.loader.run_skill",
        new=AsyncMock(return_value={"results": ["Paris"]}),
    ):
        delta = await use_skill(state, _config())

    # llm_result is no longer overwritten with raw JSON — the model answers next.
    assert "llm_result" not in delta
    assert delta["tool_iterations"] == 1
    assert delta["skill_call"] == {}
    assert delta["tool_messages"][0] == {"role": "assistant", "content": SKILL_CALL_JSON}
    assert delta["tool_messages"][1]["role"] == "user"
    assert 'Tool result for web_search: {"results": ["Paris"]}' in delta["tool_messages"][1]["content"]


@pytest.mark.asyncio
async def test_use_skill_unknown_skill_feeds_error_back_without_failing_task():
    state = _state(
        llm_result='{"skill_call": {"skill": "nope", "input": {}}}',
        skill_call={"skill": "nope", "input": {}},
    )

    delta = await use_skill(state, _config())

    assert "error" not in delta  # the task must not fail (T-B03 vs old behavior)
    assert delta["tool_iterations"] == 1
    assert "not available" in delta["tool_messages"][1]["content"]


@pytest.mark.asyncio
async def test_use_skill_at_cap_forces_final_answer():
    state = _state(
        llm_result=SKILL_CALL_JSON,
        skill_call={"skill": "web_search", "input": {"query": "x"}},
        tool_iterations=MAX_TOOL_ITERATIONS - 1,
    )

    with patch(
        "pigents.skills.loader.run_skill",
        new=AsyncMock(return_value={"results": []}),
    ):
        delta = await use_skill(state, _config())

    assert delta["tool_iterations"] == MAX_TOOL_ITERATIONS
    assert "Answer the user now without using tools." in delta["tool_messages"][-1]["content"]


def test_assemble_messages_appends_tool_exchange_after_task():
    state = _state(
        tool_messages=[
            {"role": "assistant", "content": SKILL_CALL_JSON},
            {"role": "user", "content": "Tool result for web_search: {}"},
        ],
    )
    messages = _assemble_messages(state)
    assert messages[-3]["content"] == state["task_description"]
    assert messages[-2] == {"role": "assistant", "content": SKILL_CALL_JSON}
    assert messages[-1]["role"] == "user"


def test_routing_loops_back_to_initiating_executor():
    assert _route_after_skill(_state(executor="execute_local")) == "execute_local"
    assert _route_after_skill(_state(executor="execute_cloud")) == "execute_cloud"


def test_routing_respects_iteration_cap():
    call = {"skill": "web_search", "input": {}}
    assert _route_after_execute(_state(skill_call=call)) == "use_skill"
    assert (
        _route_after_execute(_state(skill_call=call, tool_iterations=MAX_TOOL_ITERATIONS))
        == "write_result"
    )
    assert _route_after_execute(_state(skill_call=call, error="boom")) == "write_result"
    assert _route_after_execute(_state()) == "write_result"


# ---------------------------------------------------------------------------
# Full graph: skill_call then prose → human receives the prose
# ---------------------------------------------------------------------------


def _graph_fixtures(chat_responses: list[tuple[str, int]]):
    task = MagicMock()
    task.id = uuid.uuid4()
    task.payload = {
        "type": "message",
        "description": "What is the capital of France? Look it up.",
        "platform": "dashboard",
        "platform_chat_id": "chat-1",
    }

    local = MagicMock()
    local.chat = AsyncMock(side_effect=chat_responses)

    session = AsyncMock()
    session.merge = AsyncMock(return_value=task)
    cm = MagicMock()
    cm.__aenter__ = AsyncMock(return_value=session)
    cm.__aexit__ = AsyncMock(return_value=False)
    factory = MagicMock(return_value=cm)

    config = _config(session_factory=factory, local_client=local, task_obj=task)
    return task, local, config


@pytest.mark.asyncio
async def test_graph_tool_loop_returns_prose_to_human():
    task, local, config = _graph_fixtures(
        [(SKILL_CALL_JSON, 10), (PROSE_ANSWER, 8)]
    )
    run_skill = AsyncMock(return_value={"results": ["Paris is the capital of France"]})
    outbound = AsyncMock()

    with patch("pigents.skills.loader.run_skill", new=run_skill), \
         patch("pigents.agent.graph.complete_task", new=AsyncMock()) as complete, \
         patch("pigents.agent.graph.create_task", new=AsyncMock()), \
         patch("pigents.messaging.router.create_outbound_message", new=outbound):
        final = await build_graph().ainvoke(_state(), config=config)

    assert final["llm_result"] == PROSE_ANSWER
    assert final["tool_iterations"] == 1
    assert not final.get("error")

    # Second inference saw the tool result.
    second_messages = local.chat.call_args_list[1].args[0]
    assert any("Tool result for web_search" in m["content"] for m in second_messages)

    # Human-facing outputs carry the prose, never the raw JSON.
    assert complete.call_args.args[1] == {"output": PROSE_ANSWER}
    assert outbound.call_args.kwargs["content"] == {"text": PROSE_ANSWER}


@pytest.mark.asyncio
async def test_graph_tool_loop_capped_at_two_iterations():
    """A model that keeps emitting skill calls gets exactly 2 skill runs, 3 inferences."""
    task, local, config = _graph_fixtures(
        [(SKILL_CALL_JSON, 10), (SKILL_CALL_JSON, 10), (SKILL_CALL_JSON, 10)]
    )
    run_skill = AsyncMock(return_value={"results": []})

    with patch("pigents.skills.loader.run_skill", new=run_skill), \
         patch("pigents.agent.graph.complete_task", new=AsyncMock()), \
         patch("pigents.agent.graph.create_task", new=AsyncMock()), \
         patch("pigents.messaging.router.create_outbound_message", new=AsyncMock()):
        final = await build_graph().ainvoke(_state(), config=config)

    assert run_skill.await_count == MAX_TOOL_ITERATIONS
    assert local.chat.await_count == MAX_TOOL_ITERATIONS + 1
    assert final["tool_iterations"] == MAX_TOOL_ITERATIONS

    third_messages = local.chat.call_args_list[2].args[0]
    assert "Answer the user now without using tools." in third_messages[-1]["content"]
