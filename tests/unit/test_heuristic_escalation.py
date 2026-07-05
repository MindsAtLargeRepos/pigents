"""Tests for T-A03: pure-heuristic escalation in escalation_decision_node.

The LLM escalation path is gone — every decision is rule-based:
  - forced_cloud / no_cloud_client overrides unchanged
  - message tasks: keyword/code-block → cloud; short → local; long ambiguous → cloud
  - non-message tasks: cloud by default (background work, nobody waiting on spend)
"""
from __future__ import annotations

import uuid
from unittest.mock import MagicMock

import pytest

from pigents.agent.graph import _heuristic_escalation, escalation_decision_node

# ---------------------------------------------------------------------------
# _heuristic_escalation unit tests
# ---------------------------------------------------------------------------


def test_heuristic_short_simple_is_local():
    method, escalate, _ = _heuristic_escalation("Hello, Mac.")
    assert method == "heuristic_local"
    assert escalate is False


def test_heuristic_implement_keyword_is_cloud():
    method, escalate, _ = _heuristic_escalation(
        "Please implement a Python function to parse JSON."
    )
    assert method == "heuristic_cloud"
    assert escalate is True


def test_heuristic_code_block_is_cloud():
    method, escalate, _ = _heuristic_escalation("Here is my code:\n```python\npass\n```")
    assert method == "heuristic_cloud"
    assert escalate is True


@pytest.mark.parametrize("keyword", [
    "generate", "debug", "traceback", "refactor",
    "write a", "write me", "create a script", "fix this",
])
def test_heuristic_cloud_keywords(keyword: str):
    method, escalate, _ = _heuristic_escalation(f"Can you {keyword} the thing?")
    assert method == "heuristic_cloud"
    assert escalate is True


def test_heuristic_long_ambiguous_is_cloud():
    """Long messages with no keywords default to cloud — exactly where a 1B model fails."""
    method, escalate, _ = _heuristic_escalation("x" * 501)
    assert method == "heuristic_cloud"
    assert escalate is True


@pytest.mark.parametrize("task_type", ["scheduled", "system", "spawned", ""])
def test_heuristic_non_message_is_cloud(task_type: str):
    method, escalate, reason = _heuristic_escalation("Do the daily report.", task_type)
    assert method == "heuristic_cloud"
    assert escalate is True
    assert "non-message" in reason


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_config(
    *,
    cloud_client=...,
    force_escalate: bool = False,
    task_type: str = "message",
) -> dict:
    task = MagicMock()
    task.payload = {"type": task_type}

    if cloud_client is ...:
        cloud_client = MagicMock()

    local_client = MagicMock()

    return {
        "configurable": {
            "cloud_client": cloud_client,
            "force_escalate": force_escalate,
            "task_obj": task,
            "session_factory": None,
            "local_client": local_client,
        }
    }


def _make_state(description: str = "Hello, Mac.", task_type: str = "message") -> dict:
    return {
        "task_id": str(uuid.uuid4()),
        "agent_id": str(uuid.uuid4()),
        "collective_id": str(uuid.uuid4()),
        "task_description": description,
        "task_type": task_type,
        "system_context": "",
        "escalate": False,
        "escalation_reason": "",
        "escalation_method": "",
        "llm_result": "",
        "tokens_used": 0,
        "spawned_tasks": [],
        "skill_call": {},
        "skill_result": "",
        "error": "",
        "node_timings": {},
    }


# ---------------------------------------------------------------------------
# escalation_decision_node integration tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_simple_message_is_heuristic_local():
    """(a) Short simple message → heuristic_local, no Ollama call."""
    config = _make_config(task_type="message")
    state = _make_state("Hello, Mac.")

    result = await escalation_decision_node(state, config)

    assert result["escalation_method"] == "heuristic_local"
    assert result["escalate"] is False
    config["configurable"]["local_client"].chat.assert_not_called()


@pytest.mark.asyncio
async def test_implement_keyword_is_heuristic_cloud():
    """(b) High-complexity keyword → heuristic_cloud."""
    config = _make_config(task_type="message")
    state = _make_state("Please implement a Python function to parse JSON.")

    result = await escalation_decision_node(state, config)

    assert result["escalation_method"] == "heuristic_cloud"
    assert result["escalate"] is True


@pytest.mark.asyncio
async def test_force_escalate_overrides_heuristic():
    """(c) Ollama unhealthy + cloud client → forced_cloud regardless of message."""
    config = _make_config(task_type="message", force_escalate=True)
    state = _make_state("Hello, Mac.")

    result = await escalation_decision_node(state, config)

    assert result["escalation_method"] == "forced_cloud"
    assert result["escalate"] is True


@pytest.mark.asyncio
async def test_long_ambiguous_message_goes_cloud():
    """(d) Long message with no keywords → cloud, decided instantly."""
    config = _make_config(task_type="message")
    state = _make_state("x" * 501)

    result = await escalation_decision_node(state, config)

    assert result["escalation_method"] == "heuristic_cloud"
    assert result["escalate"] is True
    config["configurable"]["local_client"].chat.assert_not_called()


@pytest.mark.asyncio
async def test_non_message_task_defaults_cloud():
    """(e) Non-message task type → cloud when a cloud client exists."""
    config = _make_config(task_type="scheduled")
    state = _make_state("Hello, agent.", task_type="scheduled")

    result = await escalation_decision_node(state, config)

    assert result["escalation_method"] == "heuristic_cloud"
    assert result["escalate"] is True


@pytest.mark.asyncio
async def test_non_message_task_no_cloud_stays_local():
    """(f) Non-message task with no cloud client → local."""
    config = _make_config(task_type="scheduled", cloud_client=None)
    state = _make_state("Hello, agent.", task_type="scheduled")

    result = await escalation_decision_node(state, config)

    assert result["escalation_method"] == "no_cloud_client"
    assert result["escalate"] is False
