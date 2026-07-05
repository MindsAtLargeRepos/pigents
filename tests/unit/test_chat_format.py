"""Phase A — chat-format LLM calls, Ollama options, timeouts, and cloud fallback.

Covers:
  (T-A01) _assemble_messages structure: system first, history as alternating
          roles, current task as the final user message; system content is
          byte-identical across calls with unchanged inputs.
  (T-A01) LocalLLMClient.chat / AnthropicClient.chat / OpenAIClient.chat wiring.
  (T-A02) explicit Ollama options (num_predict / num_ctx / temperature) on every call.
  (T-A05) local timeout raises LocalLLMTimeout; execute_cloud falls back to
          local with escalation_method=cloud_fallback_local.
"""
from __future__ import annotations

import asyncio
import uuid
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from pigents.agent.graph import GraphState, _assemble_messages, execute_cloud
from pigents.llm.cloud import AnthropicClient, OpenAIClient
from pigents.llm.local import LocalLLMClient, LocalLLMTimeout

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _state(**overrides) -> GraphState:
    base = GraphState(
        task_id=str(uuid.uuid4()), agent_id=str(uuid.uuid4()),
        collective_id=str(uuid.uuid4()),
        task_description="What is my name?", task_type="message",
        system_context="You are Dennis.", agent_memories="",
        conversation_history=[
            {"role": "human", "text": "My name is Sam."},
            {"role": "assistant", "text": "Hi Sam!"},
        ],
        escalate=True, escalation_reason="", escalation_method="heuristic_cloud",
        llm_result="", tokens_used=0, spawned_tasks=[], skill_call={},
        skill_result="", error="", node_timings={},
    )
    return {**base, **overrides}  # type: ignore[return-value]


# ---------------------------------------------------------------------------
# T-A01 — message list structure
# ---------------------------------------------------------------------------


def test_messages_system_first_history_alternating_task_last():
    messages = _assemble_messages(_state())

    assert messages[0]["role"] == "system"
    assert messages[0]["content"] == "You are Dennis."
    assert messages[1] == {"role": "user", "content": "My name is Sam."}
    assert messages[2] == {"role": "assistant", "content": "Hi Sam!"}
    assert messages[-1] == {"role": "user", "content": "What is my name?"}


def test_system_message_byte_identical_across_calls():
    """KV-cache prefix reuse requires the system string to never vary per task."""
    state_a = _state(task_description="First question?")
    state_b = _state(
        task_description="Second, different question?",
        conversation_history=[{"role": "human", "text": "other history"}],
    )
    system_a = _assemble_messages(state_a)[0]
    system_b = _assemble_messages(state_b)[0]
    assert system_a == system_b


def test_memories_prefixed_onto_first_user_message_not_system():
    """T-D02: memories change after extraction runs — keeping them out of the
    system block preserves Ollama's prompt-prefix KV cache."""
    messages = _assemble_messages(_state(agent_memories="user_name: Sam"))
    assert "What I remember" not in messages[0]["content"]
    first_user = next(m for m in messages if m["role"] == "user")
    assert first_user["content"].startswith("What I remember:\nuser_name: Sam\n\n")
    assert first_user["content"].endswith("My name is Sam.")


def test_memories_prefix_task_when_no_history():
    messages = _assemble_messages(
        _state(agent_memories="user_name: Sam", conversation_history=[])
    )
    assert messages[-1]["role"] == "user"
    assert messages[-1]["content"].endswith("What is my name?")
    assert messages[-1]["content"].startswith("What I remember:")


def test_system_message_unchanged_by_memories():
    """T-D02 cache invariance: a memory write between two calls must not
    alter a single byte of the system message."""
    without = _assemble_messages(_state(agent_memories=""))[0]
    with_mem = _assemble_messages(_state(agent_memories="user_name: Sam"))[0]
    assert without == with_mem


# ---------------------------------------------------------------------------
# T-A01/T-A02 — LocalLLMClient.chat wiring and options
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_local_chat_passes_options_and_returns_usage():
    client = LocalLLMClient(model="gemma3:1b", max_tokens=128)

    response = MagicMock()
    response.message.content = "  Hello!  "
    response.prompt_eval_count = 10
    response.eval_count = 5

    with patch.object(client._client, "chat", new=AsyncMock(return_value=response)) as mock_chat:
        text, tokens = await client.chat([{"role": "user", "content": "hi"}])

    assert text == "Hello!"
    assert tokens == 15
    kwargs = mock_chat.call_args.kwargs
    assert kwargs["options"] == {"num_predict": 128, "num_ctx": 4096, "temperature": 0.7}
    assert kwargs["keep_alive"] == -1


@pytest.mark.asyncio
async def test_local_generate_passes_options():
    client = LocalLLMClient(model="gemma3:1b")  # default max_tokens=256

    response = MagicMock()
    response.response = "ok"
    response.prompt_eval_count = 1
    response.eval_count = 1

    with patch.object(client._client, "generate", new=AsyncMock(return_value=response)) as mock_gen:
        await client.complete("hi")

    assert mock_gen.call_args.kwargs["options"]["num_predict"] == 256


@pytest.mark.asyncio
async def test_local_chat_timeout_raises_typed_error():
    client = LocalLLMClient(model="gemma3:1b")

    async def _hang(**kwargs):  # noqa: ARG001
        await asyncio.sleep(60)

    with patch.object(client._client, "chat", side_effect=_hang), \
         patch("pigents.llm.local.LOCAL_CALL_TIMEOUT_SECONDS", 0.05):
        with pytest.raises(LocalLLMTimeout):
            await client.chat([{"role": "user", "content": "hi"}])


# ---------------------------------------------------------------------------
# T-A01 — cloud clients map the system message correctly
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_anthropic_chat_uses_system_parameter():
    client = AnthropicClient(api_key="test-key")

    message = MagicMock()
    # R3: chat() joins blocks where type == "text" — the mock must carry a real type.
    message.content = [MagicMock(type="text", text="answer")]
    message.usage.input_tokens = 7
    message.usage.output_tokens = 3

    with patch.object(
        client._client.messages, "create", new=AsyncMock(return_value=message)
    ) as mock_create:
        text, tokens = await client.chat([
            {"role": "system", "content": "You are Dennis."},
            {"role": "user", "content": "hi"},
        ])

    assert text == "answer"
    assert tokens == 10
    kwargs = mock_create.call_args.kwargs
    assert kwargs["system"] == "You are Dennis."
    assert kwargs["messages"] == [{"role": "user", "content": "hi"}]
    assert kwargs["max_tokens"] > 0


@pytest.mark.asyncio
async def test_openai_chat_keeps_system_inline_and_caps_tokens():
    client = OpenAIClient(api_key="test-key")

    response = MagicMock()
    response.choices = [MagicMock(message=MagicMock(content="answer"))]
    response.usage.total_tokens = 12

    with patch.object(
        client._client.chat.completions, "create", new=AsyncMock(return_value=response)
    ) as mock_create:
        text, tokens = await client.chat([
            {"role": "system", "content": "You are Dennis."},
            {"role": "user", "content": "hi"},
        ])

    assert text == "answer"
    assert tokens == 12
    kwargs = mock_create.call_args.kwargs
    assert kwargs["messages"][0] == {"role": "system", "content": "You are Dennis."}
    assert kwargs["max_tokens"] > 0


# ---------------------------------------------------------------------------
# T-A05 — execute_cloud falls back to local on cloud failure
# ---------------------------------------------------------------------------


def _graph_config(*, cloud_client, local_client, force_escalate=False) -> dict:
    session = AsyncMock()
    cm = MagicMock()
    cm.__aenter__ = AsyncMock(return_value=session)
    cm.__aexit__ = AsyncMock(return_value=False)
    factory = MagicMock(return_value=cm)
    return {
        "configurable": {
            "cloud_client": cloud_client,
            "local_client": local_client,
            "session_factory": factory,
            "force_escalate": force_escalate,
        }
    }


@pytest.mark.asyncio
async def test_execute_cloud_falls_back_to_local():
    cloud = MagicMock()
    cloud.chat = AsyncMock(side_effect=TimeoutError("Request timed out"))
    local = MagicMock()
    local.chat = AsyncMock(return_value=("local answer", 42))

    config = _graph_config(cloud_client=cloud, local_client=local)

    result = await execute_cloud(_state(), config)

    assert result["llm_result"] == "local answer"
    assert result["escalation_method"] == "cloud_fallback_local"
    assert not result.get("error")
    local.chat.assert_called_once()


@pytest.mark.asyncio
async def test_execute_cloud_no_fallback_when_ollama_down():
    """force_escalate means Ollama is known-bad — don't waste 120 s on a doomed fallback."""
    cloud = MagicMock()
    cloud.chat = AsyncMock(side_effect=TimeoutError("Request timed out"))
    local = MagicMock()
    local.chat = AsyncMock()

    config = _graph_config(cloud_client=cloud, local_client=local, force_escalate=True)

    result = await execute_cloud(_state(), config)

    assert result["error"]
    local.chat.assert_not_called()


@pytest.mark.asyncio
async def test_execute_cloud_error_when_both_fail():
    cloud = MagicMock()
    cloud.chat = AsyncMock(side_effect=TimeoutError("Request timed out"))
    local = MagicMock()
    local.chat = AsyncMock(side_effect=LocalLLMTimeout("local timed out"))

    config = _graph_config(cloud_client=cloud, local_client=local)

    result = await execute_cloud(_state(), config)

    assert "Request timed out" in result["error"]


@pytest.mark.asyncio
async def test_execute_cloud_success_keeps_escalation_method():
    cloud = MagicMock()
    cloud.chat = AsyncMock(return_value=("cloud answer", 100))
    local = MagicMock()

    config = _graph_config(cloud_client=cloud, local_client=local)

    result = await execute_cloud(_state(escalation_method="heuristic_cloud"), config)

    assert result["llm_result"] == "cloud answer"
    assert result["escalation_method"] == "heuristic_cloud"
