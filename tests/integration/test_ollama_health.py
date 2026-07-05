"""P7-03 — Ollama health check and always-escalate mode (LLM-06).

Tests verify that:
  - health_check returns False when Ollama times out
  - health_check returns True when Ollama responds
  - escalation_decision_node returns escalate=True (no LLM call) when force_escalate=True
  - audit_log entry is written when Ollama transitions from healthy to unavailable
  - audit_log entry is written when Ollama recovers
"""
from __future__ import annotations

import asyncio
import uuid
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from sqlalchemy import text

from pigents.agent.core import AgentCore
from pigents.agent.graph import GraphState, escalation_decision_node
from pigents.db.session import build_engine, build_session_factory
from pigents.llm.local import LocalLLMClient
from pigents.settings import AgentSettings

pytestmark = pytest.mark.asyncio

COLLECTIVE_ID = uuid.UUID("cccccccc-0000-0000-0000-000000002703")
AGENT_ID = uuid.UUID("aaaaaaaa-0000-0000-0000-000000002703")


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module", autouse=True)
def seed_health_test_agent(db_url: str, schema: None) -> None:  # noqa: ARG001
    async def _seed() -> None:
        eng = build_engine(db_url)
        try:
            async with eng.begin() as conn:
                await conn.execute(
                    text(
                        "INSERT INTO collectives (id, name, created_at)"
                        " VALUES (:id, 'p7-health-collective', NOW())"
                        " ON CONFLICT (id) DO NOTHING"
                    ),
                    {"id": str(COLLECTIVE_ID)},
                )
                await conn.execute(
                    text(
                        "INSERT INTO agents"
                        " (id, collective_id, name, role, status, heartbeat_interval, created_at)"
                        " VALUES (:id, :cid, 'p7-health-agent', 'tester', 'offline', 60, NOW())"
                        " ON CONFLICT (id) DO NOTHING"
                    ),
                    {"id": str(AGENT_ID), "cid": str(COLLECTIVE_ID)},
                )
        finally:
            await eng.dispose()

    asyncio.run(_seed())


@pytest.fixture(autouse=True)
def clean_audit(db_url: str) -> None:
    async def _clean() -> None:
        eng = build_engine(db_url)
        try:
            async with eng.begin() as conn:
                await conn.execute(
                    text("DELETE FROM audit_log WHERE agent_id = :id"),
                    {"id": str(AGENT_ID)},
                )
        finally:
            await eng.dispose()

    asyncio.run(_clean())
    yield
    asyncio.run(_clean())


def _make_state(**overrides: object) -> GraphState:
    base: GraphState = {  # type: ignore[assignment]
        "task_id": str(uuid.uuid4()),
        "agent_id": str(AGENT_ID),
        "collective_id": str(COLLECTIVE_ID),
        "task_description": "test task",
        "escalate": False,
        "escalation_reason": "",
        "llm_result": "",
        "tokens_used": 0,
        "spawned_tasks": [],
        "skill_call": {},
        "skill_result": "",
        "error": "",
    }
    base.update(overrides)  # type: ignore[arg-type]
    return base


def _make_settings(db_url: str) -> AgentSettings:
    return AgentSettings(
        database_url=db_url,
        agent_name="p7-health-agent",
        agent_role="tester",
        _env_file=None,
    )


# ---------------------------------------------------------------------------
# Unit tests — LocalLLMClient.health_check
# ---------------------------------------------------------------------------


async def test_health_check_returns_false_on_timeout() -> None:
    """health_check returns False when Ollama connection times out."""
    client = LocalLLMClient(model="tinyllama")

    async def _hang() -> None:
        await asyncio.sleep(60)

    with patch.object(client._client, "list", side_effect=_hang):
        result = await client.health_check(timeout=0.05)

    assert result is False


async def test_health_check_returns_true_when_ollama_responds() -> None:
    """health_check returns True when Ollama responds within the timeout."""
    client = LocalLLMClient(model="tinyllama")

    with patch.object(client._client, "list", new=AsyncMock(return_value=[])):
        result = await client.health_check(timeout=1.0)

    assert result is True


async def test_health_check_returns_false_on_connection_error() -> None:
    """health_check returns False when Ollama raises a connection error."""
    client = LocalLLMClient(model="tinyllama")

    with patch.object(client._client, "list", side_effect=OSError("connection refused")):
        result = await client.health_check(timeout=1.0)

    assert result is False


# ---------------------------------------------------------------------------
# Unit tests — escalation_decision_node with force_escalate
# ---------------------------------------------------------------------------


async def test_force_escalate_bypasses_local_model() -> None:
    """When force_escalate=True, escalation_decision_node returns escalate=True
    without calling the local LLM."""
    local_mock = MagicMock(spec=LocalLLMClient)
    cloud_mock = AsyncMock()

    config = {
        "configurable": {
            "local_client": local_mock,
            "cloud_client": cloud_mock,
            "session_factory": None,
            "force_escalate": True,
        }
    }

    result = await escalation_decision_node(_make_state(), config)

    assert result["escalate"] is True
    assert "ollama_unavailable" in result["escalation_reason"]
    local_mock.chat.assert_not_called()



async def test_no_cloud_client_ignores_force_escalate() -> None:
    """If no cloud client is configured, the node always runs locally
    regardless of force_escalate (no cloud target to escalate to)."""
    local_mock = MagicMock(spec=LocalLLMClient)

    config = {
        "configurable": {
            "local_client": local_mock,
            "cloud_client": None,
            "session_factory": None,
            "force_escalate": True,
        }
    }

    result = await escalation_decision_node(_make_state(), config)

    assert result["escalate"] is False
    assert "no cloud client" in result["escalation_reason"]


async def test_message_task_uses_heuristic_no_llm_call() -> None:
    """Escalation for message tasks is pure heuristic — no LLM call (T-A03)."""
    local_mock = MagicMock(spec=LocalLLMClient)
    cloud_mock = AsyncMock()

    config = {
        "configurable": {
            "local_client": local_mock,
            "cloud_client": cloud_mock,
            "session_factory": None,
            "force_escalate": False,
        }
    }

    state = _make_state(task_description="hello, how are you?", task_type="message")
    result = await escalation_decision_node(state, config)

    local_mock.chat.assert_not_called()
    local_mock.complete.assert_not_called()
    assert result["escalate"] is False
    assert result["escalation_method"] == "heuristic_local"


# ---------------------------------------------------------------------------
# Integration tests — audit log written on health state transitions
# ---------------------------------------------------------------------------


async def test_audit_log_written_on_ollama_unavailable(db_url: str) -> None:
    """When Ollama transitions from healthy to unavailable, an audit_log entry
    with event_type='ollama_unavailable' is written."""
    local_mock = MagicMock(spec=LocalLLMClient)
    local_mock.health_check = AsyncMock(return_value=False)

    core = AgentCore(settings=_make_settings(db_url))
    assert core._ollama_healthy is True

    sf = build_session_factory(build_engine(db_url))
    await core._check_and_update_ollama_health(local_mock, AGENT_ID, sf)

    assert core._ollama_healthy is False

    eng = build_engine(db_url)
    try:
        async with eng.connect() as conn:
            row = await conn.execute(
                text(
                    "SELECT COUNT(*) FROM audit_log"
                    " WHERE agent_id = :id AND event_type = 'ollama_unavailable'"
                ),
                {"id": str(AGENT_ID)},
            )
            assert row.scalar_one() == 1
    finally:
        await eng.dispose()


async def test_audit_log_written_on_ollama_recovery(db_url: str) -> None:
    """When Ollama transitions from unavailable back to healthy, an audit_log
    entry with event_type='ollama_recovered' is written."""
    local_mock = MagicMock(spec=LocalLLMClient)
    local_mock.health_check = AsyncMock(return_value=True)

    core = AgentCore(settings=_make_settings(db_url))
    core._ollama_healthy = False  # pretend it was already marked unavailable

    sf = build_session_factory(build_engine(db_url))
    await core._check_and_update_ollama_health(local_mock, AGENT_ID, sf)

    assert core._ollama_healthy is True

    eng = build_engine(db_url)
    try:
        async with eng.connect() as conn:
            row = await conn.execute(
                text(
                    "SELECT COUNT(*) FROM audit_log"
                    " WHERE agent_id = :id AND event_type = 'ollama_recovered'"
                ),
                {"id": str(AGENT_ID)},
            )
            assert row.scalar_one() == 1
    finally:
        await eng.dispose()


async def test_no_audit_entry_on_repeated_unhealthy(db_url: str) -> None:
    """If Ollama is already marked unhealthy, a second failed health check
    does NOT write a duplicate audit entry."""
    local_mock = MagicMock(spec=LocalLLMClient)
    local_mock.health_check = AsyncMock(return_value=False)

    core = AgentCore(settings=_make_settings(db_url))
    core._ollama_healthy = False  # already in degraded mode

    sf = build_session_factory(build_engine(db_url))
    await core._check_and_update_ollama_health(local_mock, AGENT_ID, sf)

    eng = build_engine(db_url)
    try:
        async with eng.connect() as conn:
            row = await conn.execute(
                text(
                    "SELECT COUNT(*) FROM audit_log"
                    " WHERE agent_id = :id AND event_type = 'ollama_unavailable'"
                ),
                {"id": str(AGENT_ID)},
            )
            assert row.scalar_one() == 0
    finally:
        await eng.dispose()
