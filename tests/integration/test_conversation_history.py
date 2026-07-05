"""Tests for conversation history in message tasks.

Verifies:
  (a) _fetch_conversation_history returns prior messages oldest-first, excluding current.
  (b) process_incoming_messages embeds conversation_history in the task payload.
  (c) load_context passes structured conversation_history through state.
  (d) _assemble_messages turns history into alternating user/assistant messages.
  (e) No history is included when there are no prior messages.
"""
from __future__ import annotations

import uuid
from unittest.mock import MagicMock

import pytest
from sqlalchemy import text

from pigents.agent.graph import GraphState, _assemble_messages, load_context
from pigents.db.session import build_engine, build_session_factory
from pigents.messaging.router import process_incoming_messages
from pigents.tasks.board import checkout_pending_tasks

from .conftest import AGENT_A_ID, TEST_COLLECTIVE_ID

_AGENT_ID = AGENT_A_ID
_COLLECTIVE_ID = TEST_COLLECTIVE_ID
_PLATFORM = "slack"
_CHAT_ID = "C_TEST_CHANNEL"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


async def _insert_message(
    engine, *, direction: str, text_: str, msg_id=None, platform=_PLATFORM, agent_id=_AGENT_ID
):
    import json
    msg_id = msg_id or uuid.uuid4()
    source = "human" if direction == "inbound" else "agent"
    # Mirror production rows: inbound human messages set to_agent_id,
    # outbound agent replies set from_agent_id (T-C03 scoping relies on this).
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO messages"
                " (id, collective_id, to_agent_id, from_agent_id, direction, source, platform,"
                "  platform_chat_id, content, created_at)"
                " VALUES (:id, :cid, :to_aid, :from_aid, :dir, :src, :platform, :chat_id,"
                "  cast(:content as jsonb), NOW())"
            ),
            {
                "id": str(msg_id),
                "cid": str(_COLLECTIVE_ID),
                "to_aid": str(agent_id) if direction == "inbound" else None,
                "from_aid": str(agent_id) if direction == "outbound" else None,
                "dir": direction,
                "src": source,
                "platform": platform,
                "chat_id": _CHAT_ID,
                "content": json.dumps({"text": text_}),
            },
        )
    return msg_id


# ---------------------------------------------------------------------------
# (a) _fetch_conversation_history
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_history_excludes_current_message(db_url, schema, seeded_agents, reset_db):  # noqa: ARG001
    from pigents.messaging.router import _fetch_conversation_history

    engine = build_engine(db_url)
    sf = build_session_factory(engine)
    try:
        await _insert_message(engine, direction="inbound", text_="Hello")
        current_id = await _insert_message(engine, direction="inbound", text_="What is my name?")

        async with sf() as session:
            history = await _fetch_conversation_history(
                platform=_PLATFORM,
                platform_chat_id=_CHAT_ID,
                collective_id=_COLLECTIVE_ID,
                current_msg_id=current_id,
                session=session,
                agent_id=_AGENT_ID,
            )

        assert len(history) == 1
        assert history[0]["text"] == "Hello"
        assert history[0]["role"] == "human"
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_history_order_is_chronological(db_url, schema, seeded_agents, reset_db):  # noqa: ARG001
    from pigents.messaging.router import _fetch_conversation_history

    engine = build_engine(db_url)
    sf = build_session_factory(engine)
    try:
        await _insert_message(engine, direction="inbound", text_="msg 1")
        await _insert_message(engine, direction="outbound", text_="reply 1")
        await _insert_message(engine, direction="inbound", text_="msg 2")
        current_id = await _insert_message(engine, direction="inbound", text_="msg 3")

        async with sf() as session:
            history = await _fetch_conversation_history(
                platform=_PLATFORM,
                platform_chat_id=_CHAT_ID,
                collective_id=_COLLECTIVE_ID,
                current_msg_id=current_id,
                session=session,
                agent_id=_AGENT_ID,
            )

        assert [h["text"] for h in history] == ["msg 1", "reply 1", "msg 2"]
        assert history[0]["role"] == "human"
        assert history[1]["role"] == "assistant"
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_history_empty_when_no_prior_messages(db_url, schema, seeded_agents, reset_db):  # noqa: ARG001
    from pigents.messaging.router import _fetch_conversation_history

    engine = build_engine(db_url)
    sf = build_session_factory(engine)
    try:
        current_id = await _insert_message(engine, direction="inbound", text_="Hello")

        async with sf() as session:
            history = await _fetch_conversation_history(
                platform=_PLATFORM,
                platform_chat_id=_CHAT_ID,
                collective_id=_COLLECTIVE_ID,
                current_msg_id=current_id,
                session=session,
                agent_id=_AGENT_ID,
            )

        assert history == []
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_history_truncates_long_messages(db_url, schema, seeded_agents, reset_db):  # noqa: ARG001
    from pigents.messaging.router import _HISTORY_MAX_CHARS, _fetch_conversation_history

    long_text = "x" * 1000
    engine = build_engine(db_url)
    sf = build_session_factory(engine)
    try:
        await _insert_message(engine, direction="inbound", text_=long_text)
        current_id = await _insert_message(engine, direction="inbound", text_="next")

        async with sf() as session:
            history = await _fetch_conversation_history(
                platform=_PLATFORM,
                platform_chat_id=_CHAT_ID,
                collective_id=_COLLECTIVE_ID,
                current_msg_id=current_id,
                session=session,
                agent_id=_AGENT_ID,
            )

        assert len(history[0]["text"]) <= _HISTORY_MAX_CHARS
        assert history[0]["text"].endswith("...")
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_history_scoped_to_agent_in_shared_channel(db_url, schema, seeded_agents, reset_db):  # noqa: ARG001
    """T-C03: two agents sharing a chat_id each see only their own exchange.

    Broadcast channels create one inbound row per recipient agent and outbound
    rows from every agent — without agent scoping, each agent's history would
    contain duplicated human lines and the other agent's replies.
    """
    from pigents.messaging.router import _fetch_conversation_history

    from .conftest import AGENT_B_ID

    engine = build_engine(db_url)
    sf = build_session_factory(engine)
    try:
        # Broadcast: the same human message lands as one row per agent.
        await _insert_message(engine, direction="inbound", text_="Hello all", agent_id=_AGENT_ID)
        await _insert_message(engine, direction="inbound", text_="Hello all", agent_id=AGENT_B_ID)
        # Each agent replied in the shared channel.
        await _insert_message(engine, direction="outbound", text_="Reply from A", agent_id=_AGENT_ID)
        await _insert_message(engine, direction="outbound", text_="Reply from B", agent_id=AGENT_B_ID)
        current_id = await _insert_message(engine, direction="inbound", text_="Next question", agent_id=_AGENT_ID)

        async with sf() as session:
            history_a = await _fetch_conversation_history(
                platform=_PLATFORM,
                platform_chat_id=_CHAT_ID,
                collective_id=_COLLECTIVE_ID,
                current_msg_id=current_id,
                session=session,
                agent_id=_AGENT_ID,
            )
            history_b = await _fetch_conversation_history(
                platform=_PLATFORM,
                platform_chat_id=_CHAT_ID,
                collective_id=_COLLECTIVE_ID,
                current_msg_id=current_id,
                session=session,
                agent_id=AGENT_B_ID,
            )

        assert [h["text"] for h in history_a] == ["Hello all", "Reply from A"]
        assert [h["text"] for h in history_b] == ["Hello all", "Reply from B"]
    finally:
        await engine.dispose()


# ---------------------------------------------------------------------------
# (b) process_incoming_messages embeds conversation_history in payload
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_process_incoming_embeds_history(db_url, schema, seeded_agents, reset_db):  # noqa: ARG001
    engine = build_engine(db_url)
    sf = build_session_factory(engine)
    try:
        # Seed prior exchange — mark both as already read/delivered so they appear
        # only as history context, not as new tasks to process.
        prior_in = await _insert_message(engine, direction="inbound", text_="My name is Sam.")
        await _insert_message(engine, direction="outbound", text_="Nice to meet you, Sam.")
        async with engine.begin() as conn:
            await conn.execute(
                text("UPDATE messages SET read_at = NOW() WHERE id = :id"),
                {"id": str(prior_in)},
            )
        # The new inbound message will be picked up by process_incoming_messages.
        new_msg_id = uuid.uuid4()
        async with engine.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO messages"
                    " (id, collective_id, to_agent_id, direction, source, platform,"
                    "  platform_chat_id, content, created_at)"
                    " VALUES (:id, :cid, :aid, 'inbound', 'human', :platform, :chat_id,"
                    "  cast(:content as jsonb), NOW())"
                ),
                {
                    "id": str(new_msg_id),
                    "cid": str(_COLLECTIVE_ID),
                    "aid": str(_AGENT_ID),
                    "platform": _PLATFORM,
                    "chat_id": _CHAT_ID,
                    "content": '{"text": "What is my name?"}',
                },
            )

        async with sf() as session:
            count = await process_incoming_messages(_AGENT_ID, _COLLECTIVE_ID, session)

        assert count == 1

        async with sf() as session:
            tasks = await checkout_pending_tasks(_AGENT_ID, session)

        assert len(tasks) == 1
        payload = tasks[0].payload
        assert "conversation_history" in payload
        history = payload["conversation_history"]
        assert len(history) == 2
        assert history[0]["role"] == "human"
        assert "Sam" in history[0]["text"]
        assert history[1]["role"] == "assistant"
        assert "Sam" in history[1]["text"]
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_process_incoming_no_history_key_when_no_prior_messages(
    db_url, schema, seeded_agents, reset_db  # noqa: ARG001
):
    engine = build_engine(db_url)
    sf = build_session_factory(engine)
    try:
        async with engine.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO messages"
                    " (id, collective_id, to_agent_id, direction, source, platform,"
                    "  platform_chat_id, content, created_at)"
                    " VALUES (:id, :cid, :aid, 'inbound', 'human', :platform, :chat_id,"
                    "  cast(:content as jsonb), NOW())"
                ),
                {
                    "id": str(uuid.uuid4()),
                    "cid": str(_COLLECTIVE_ID),
                    "aid": str(_AGENT_ID),
                    "platform": _PLATFORM,
                    "chat_id": _CHAT_ID,
                    "content": '{"text": "Hello"}',
                },
            )

        async with sf() as session:
            await process_incoming_messages(_AGENT_ID, _COLLECTIVE_ID, session)

        async with sf() as session:
            tasks = await checkout_pending_tasks(_AGENT_ID, session)

        assert "conversation_history" not in tasks[0].payload
    finally:
        await engine.dispose()


# ---------------------------------------------------------------------------
# (c) load_context passes structured conversation_history through state
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_load_context_passes_structured_history():
    task = MagicMock()
    task.payload = {
        "description": "What is my name?",
        "conversation_history": [
            {"role": "human", "text": "My name is Sam."},
            {"role": "assistant", "text": "Nice to meet you, Sam."},
        ],
    }
    config = {"configurable": {"task_obj": task}}
    state = GraphState(
        task_id="t1", agent_id="a1", collective_id="c1",
        task_description="", system_context="", conversation_history=[],
        escalate=False, escalation_reason="", escalation_method="",
        llm_result="", tokens_used=0, spawned_tasks=[], skill_call={},
        skill_result="", error="", node_timings={},
    )

    result = await load_context(state, config)

    assert result["conversation_history"] == [
        {"role": "human", "text": "My name is Sam."},
        {"role": "assistant", "text": "Nice to meet you, Sam."},
    ]


@pytest.mark.asyncio
async def test_load_context_empty_when_no_history():
    task = MagicMock()
    task.payload = {"description": "Hello"}
    config = {"configurable": {"task_obj": task}}
    state = GraphState(
        task_id="t1", agent_id="a1", collective_id="c1",
        task_description="", system_context="", conversation_history=[],
        escalate=False, escalation_reason="", escalation_method="",
        llm_result="", tokens_used=0, spawned_tasks=[], skill_call={},
        skill_result="", error="", node_timings={},
    )

    result = await load_context(state, config)

    assert result["conversation_history"] == []


# ---------------------------------------------------------------------------
# (d) _assemble_messages turns history into alternating chat roles (T-A01)
# ---------------------------------------------------------------------------


def _make_state(**overrides) -> GraphState:
    base = GraphState(
        task_id="t", agent_id="a", collective_id="c",
        task_description="What is my name?",
        system_context="", conversation_history=[],
        escalate=False, escalation_reason="", escalation_method="",
        llm_result="", tokens_used=0, spawned_tasks=[], skill_call={},
        skill_result="", error="", node_timings={},
    )
    return {**base, **overrides}  # type: ignore[return-value]


def test_assemble_messages_all_sections():
    state = _make_state(
        system_context="You are Dennis.",
        conversation_history=[
            {"role": "human", "text": "My name is Sam."},
            {"role": "assistant", "text": "Nice to meet you."},
        ],
        task_description="What is my name?",
    )
    messages = _assemble_messages(state)

    assert messages == [
        {"role": "system", "content": "You are Dennis."},
        {"role": "user", "content": "My name is Sam."},
        {"role": "assistant", "content": "Nice to meet you."},
        {"role": "user", "content": "What is my name?"},
    ]


def test_assemble_messages_no_history():
    state = _make_state(system_context="You are Dennis.", conversation_history=[])
    messages = _assemble_messages(state)

    assert [m["role"] for m in messages] == ["system", "user"]
    assert messages[-1]["content"] == "What is my name?"


def test_assemble_messages_no_system_context():
    state = _make_state(
        system_context="",
        conversation_history=[
            {"role": "human", "text": "Hi"},
            {"role": "assistant", "text": "Hello"},
        ],
        task_description="How are you?",
    )
    messages = _assemble_messages(state)

    assert [m["role"] for m in messages] == ["user", "assistant", "user"]
    assert messages[-1]["content"] == "How are you?"


def test_assemble_messages_bare_task():
    state = _make_state(system_context="", conversation_history=[], task_description="Just this.")
    assert _assemble_messages(state) == [{"role": "user", "content": "Just this."}]
