"""Tests for automatic memory READ injection and WRITE extraction.

Verifies:
  (a) load_memories_for_prompt returns formatted key-value string from agent_memory.
  (b) load_memories_for_prompt returns empty string when no memories exist.
  (c) _assemble_messages prefixes the "What I remember" section onto the first
      user message (T-D02 — memories are kept out of the system block so Ollama's
      prompt-prefix KV cache survives a memory write).
  (d) _assemble_messages leaves the system message free of memories.
  (e) extract_memory node enqueues a memory_extraction board task for message tasks (T-A04).
  (f) extract_memory node is a no-op for non-message tasks.
  (g) _do_memory_extraction parses JSON and writes to agent_memory.
  (h) run_memory_extraction node processes a memory_extraction task payload.
"""
from __future__ import annotations

import uuid
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from pigents.agent.graph import (
    GraphState,
    _assemble_messages,
    extract_memory,
    run_memory_extraction,
)
from pigents.agent.memory import AgentMemory, load_memories_for_prompt
from pigents.db.session import build_engine, build_session_factory

from .conftest import AGENT_A_ID, TEST_COLLECTIVE_ID

_AGENT_ID = AGENT_A_ID
_COLLECTIVE_ID = TEST_COLLECTIVE_ID


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _state(**overrides) -> GraphState:
    base = GraphState(
        task_id=str(uuid.uuid4()), agent_id=str(_AGENT_ID), collective_id=str(_COLLECTIVE_ID),
        task_description="What is my name?", task_type="message",
        system_context="You are Dennis.", agent_memories="", conversation_history=[],
        escalate=False, escalation_reason="", escalation_method="",
        llm_result="You are Sam.", tokens_used=0, spawned_tasks=[], skill_call={},
        skill_result="", error="", node_timings={},
    )
    return {**base, **overrides}  # type: ignore[return-value]


# ---------------------------------------------------------------------------
# (a/b) load_memories_for_prompt
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_load_memories_returns_formatted_string(db_url, schema, seeded_agents, reset_db):  # noqa: ARG001
    engine = build_engine(db_url)
    sf = build_session_factory(engine)
    try:
        mem = AgentMemory(_AGENT_ID, _COLLECTIVE_ID, sf)
        await mem.write("user_name", "Sam")
        await mem.write("user_role", "developer")

        async with sf() as session:
            result = await load_memories_for_prompt(_AGENT_ID, _COLLECTIVE_ID, session)

        assert "user_name: Sam" in result
        assert "user_role: developer" in result
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_load_memories_empty_when_no_rows(db_url, schema, seeded_agents, reset_db):  # noqa: ARG001
    engine = build_engine(db_url)
    sf = build_session_factory(engine)
    try:
        async with sf() as session:
            result = await load_memories_for_prompt(_AGENT_ID, _COLLECTIVE_ID, session)
        assert result == ""
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_load_memories_truncates_long_values(db_url, schema, seeded_agents, reset_db):  # noqa: ARG001
    engine = build_engine(db_url)
    sf = build_session_factory(engine)
    try:
        mem = AgentMemory(_AGENT_ID, _COLLECTIVE_ID, sf)
        await mem.write("long_key", "x" * 500)

        async with sf() as session:
            result = await load_memories_for_prompt(_AGENT_ID, _COLLECTIVE_ID, session)

        line = [ln for ln in result.splitlines() if ln.startswith("long_key")][0]
        assert len(line) < 300  # key + ": " + 200 chars + "..."
        assert line.endswith("...")
    finally:
        await engine.dispose()


# ---------------------------------------------------------------------------
# (c/d) _assemble_messages with memories
# ---------------------------------------------------------------------------


def test_assemble_messages_includes_memories():
    state = _state(agent_memories="user_name: Sam\nuser_role: developer")
    messages = _assemble_messages(state)
    # Memories ride the first user message, not the system block (T-D02).
    first_user = next(m for m in messages if m["role"] == "user")
    assert "What I remember:" in first_user["content"]
    assert "user_name: Sam" in first_user["content"]


def test_assemble_messages_memories_not_in_system():
    state = _state(
        system_context="You are Dennis.",
        agent_memories="user_name: Sam",
    )
    system = _assemble_messages(state)[0]["content"]
    assert system == "You are Dennis."
    assert "What I remember:" not in system


def test_assemble_messages_skips_empty_memories():
    state = _state(agent_memories="")
    messages = _assemble_messages(state)
    assert "What I remember:" not in messages[0]["content"]


# ---------------------------------------------------------------------------
# (e/f) extract_memory node — enqueues a low-priority board task
# ---------------------------------------------------------------------------


def _factory_mock() -> MagicMock:
    session = AsyncMock()
    cm = MagicMock()
    cm.__aenter__ = AsyncMock(return_value=session)
    cm.__aexit__ = AsyncMock(return_value=False)
    return MagicMock(return_value=cm)


@pytest.mark.asyncio
async def test_extract_memory_enqueues_board_task_for_message():
    """For message tasks with a response, a memory_extraction task is created (no NOTIFY)."""
    state = _state(task_type="message", llm_result="You are Sam.")
    config = {
        "configurable": {
            "local_client": MagicMock(),
            "session_factory": _factory_mock(),
        }
    }

    with patch("pigents.agent.graph.create_task", new_callable=AsyncMock) as mock_create:
        await extract_memory(state, config)

    assert mock_create.called
    kwargs = mock_create.call_args.kwargs
    assert kwargs["payload"]["type"] == "memory_extraction"
    assert kwargs["payload"]["exchange"]["user_message"] == "What is my name?"
    assert kwargs["notify"] is False
    assert kwargs["max_attempts"] == 1


@pytest.mark.asyncio
async def test_extract_memory_noop_for_non_message():
    state = _state(task_type="scheduled", llm_result="done")
    config = {"configurable": {"local_client": MagicMock(), "session_factory": _factory_mock()}}

    with patch("pigents.agent.graph.create_task", new_callable=AsyncMock) as mock_create:
        await extract_memory(state, config)
    mock_create.assert_not_called()


@pytest.mark.asyncio
async def test_extract_memory_noop_when_no_response():
    state = _state(task_type="message", llm_result="")
    config = {"configurable": {"local_client": MagicMock(), "session_factory": _factory_mock()}}

    with patch("pigents.agent.graph.create_task", new_callable=AsyncMock) as mock_create:
        await extract_memory(state, config)
    mock_create.assert_not_called()


# ---------------------------------------------------------------------------
# (g) _do_memory_extraction writes parsed facts
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_do_memory_extraction_writes_facts(db_url, schema, seeded_agents, reset_db):  # noqa: ARG001
    from pigents.agent.graph import _do_memory_extraction

    engine = build_engine(db_url)
    sf = build_session_factory(engine)

    fake_local = MagicMock()
    fake_local.complete = AsyncMock(
        return_value='[{"key":"user_name","value":"Sam"},{"key":"user_role","value":"developer"}]'
    )

    try:
        written = await _do_memory_extraction(
            user_message="My name is Sam, I am a developer.",
            agent_response="Nice to meet you, Sam!",
            agent_id=_AGENT_ID,
            collective_id=_COLLECTIVE_ID,
            local_client=fake_local,
            session_factory=sf,
        )

        assert written == 2
        mem = AgentMemory(_AGENT_ID, _COLLECTIVE_ID, sf)
        assert await mem.read("user_name") == "Sam"
        assert await mem.read("user_role") == "developer"
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_do_memory_extraction_handles_empty_array():
    from pigents.agent.graph import _do_memory_extraction

    fake_local = MagicMock()
    fake_local.complete = AsyncMock(return_value="[]")
    fake_sf = MagicMock()

    written = await _do_memory_extraction(
        user_message="Hello",
        agent_response="Hi there!",
        agent_id=_AGENT_ID,
        collective_id=_COLLECTIVE_ID,
        local_client=fake_local,
        session_factory=fake_sf,
    )
    assert written == 0


@pytest.mark.asyncio
async def test_do_memory_extraction_handles_bad_json():
    from pigents.agent.graph import _do_memory_extraction

    fake_local = MagicMock()
    fake_local.complete = AsyncMock(return_value="not json at all")
    fake_sf = MagicMock()

    # Unparseable output writes nothing and does not raise.
    written = await _do_memory_extraction(
        user_message="Hello",
        agent_response="Hi",
        agent_id=_AGENT_ID,
        collective_id=_COLLECTIVE_ID,
        local_client=fake_local,
        session_factory=fake_sf,
    )
    assert written == 0


# ---------------------------------------------------------------------------
# (h) run_memory_extraction node — processes a board task
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_run_memory_extraction_node_processes_payload(db_url, schema, seeded_agents, reset_db):  # noqa: ARG001
    engine = build_engine(db_url)
    sf = build_session_factory(engine)

    fake_local = MagicMock()
    fake_local.complete = AsyncMock(return_value='[{"key":"user_name","value":"Sam"}]')

    task = MagicMock()
    task.payload = {
        "type": "memory_extraction",
        "exchange": {"user_message": "I am Sam.", "agent_response": "Hi Sam!"},
    }

    state = _state(task_type="memory_extraction", llm_result="")
    config = {
        "configurable": {
            "local_client": fake_local,
            "session_factory": sf,
            "task_obj": task,
        }
    }

    try:
        result = await run_memory_extraction(state, config)

        assert "stored 1 fact(s)" in result["llm_result"]
        assert not result.get("error")
        mem = AgentMemory(_AGENT_ID, _COLLECTIVE_ID, sf)
        assert await mem.read("user_name") == "Sam"
    finally:
        await engine.dispose()
