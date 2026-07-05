"""P10-03 — system_context prompt assembly in the LangGraph execute nodes.

Covers the graph integration point: the assembled instruction-file context
becomes the chat system message when present (T-A01), and the task description
is sent as a bare user message when no context was assembled.
"""
from __future__ import annotations

from pigents.agent.graph import GraphState, _assemble_messages


def _state(task_description: str, system_context: str | None) -> GraphState:
    return GraphState(  # type: ignore[typeddict-item]
        task_id="t",
        agent_id="a",
        collective_id="c",
        task_description=task_description,
        system_context=system_context,  # type: ignore[typeddict-item]
        escalate=False,
        escalation_reason="",
        llm_result="",
        spawned_tasks=[],
        skill_call={},
        skill_result="",
        error="",
    )


def test_system_context_becomes_system_message() -> None:
    messages = _assemble_messages(_state("Do the thing.", "You are Dennis."))
    assert messages == [
        {"role": "system", "content": "You are Dennis."},
        {"role": "user", "content": "Do the thing."},
    ]


def test_no_system_message_when_context_empty() -> None:
    messages = _assemble_messages(_state("Do the thing.", ""))
    assert messages == [{"role": "user", "content": "Do the thing."}]


def test_no_system_message_when_context_whitespace() -> None:
    messages = _assemble_messages(_state("Do the thing.", "   \n  "))
    assert messages == [{"role": "user", "content": "Do the thing."}]


def test_no_system_message_when_context_missing() -> None:
    state = _state("Do the thing.", None)
    del state["system_context"]
    messages = _assemble_messages(state)
    assert messages == [{"role": "user", "content": "Do the thing."}]
