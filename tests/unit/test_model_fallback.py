"""T-C04 — validate model availability at the edges.

(a) dashboard agent_edit rejects a local_model that isn't installed on the
    agent's Ollama node (and skips validation when the node is unreachable);
(b) AgentCore warmup falls back to the first installed model instead of
    limping into guaranteed per-task 404s, recording a local_model_fallback
    audit event.
"""
from __future__ import annotations

import uuid
from unittest.mock import AsyncMock, MagicMock, patch

import ollama
import pytest
from starlette.testclient import TestClient

from pigents.agent.core import _is_model_not_found, _warmup_with_fallback
from pigents.dashboard.routers import agents as agents_router

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _fake_client(model: str, *, warmup_error: Exception | None = None, installed=None):
    client = MagicMock()
    client.model = model
    client.warmup = AsyncMock(side_effect=warmup_error)
    if isinstance(installed, Exception):
        client.list_models = AsyncMock(side_effect=installed)
    else:
        client.list_models = AsyncMock(return_value=installed or [])
    return client


def _session_factory():
    session = MagicMock()
    session.execute = AsyncMock()
    session.commit = AsyncMock()
    cm = MagicMock()
    cm.__aenter__ = AsyncMock(return_value=session)
    cm.__aexit__ = AsyncMock(return_value=False)
    return MagicMock(return_value=cm), session


# ---------------------------------------------------------------------------
# _is_model_not_found
# ---------------------------------------------------------------------------


def test_detects_ollama_404():
    assert _is_model_not_found(ollama.ResponseError("model 'x' not found", 404))


def test_ignores_untyped_not_found_message():
    # R3: classification is typed-only — a 'not found' message on a generic
    # exception (e.g. a proxy error page) must not trigger model fallback.
    assert not _is_model_not_found(RuntimeError("model 'qwen2.5:1.5b' not found, try pulling it"))


def test_ignores_ollama_non_404():
    assert not _is_model_not_found(ollama.ResponseError("server error", 500))


def test_ignores_other_errors():
    assert not _is_model_not_found(ConnectionError("connection refused"))


# ---------------------------------------------------------------------------
# _warmup_with_fallback
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_warmup_success_keeps_client():
    client = _fake_client("gemma3:1b")
    factory, session = _session_factory()

    result = await _warmup_with_fallback(
        client, host="http://node:11434", max_tokens=256,
        agent_id=uuid.uuid4(), session_factory=factory,
    )

    assert result is client
    session.execute.assert_not_called()


@pytest.mark.asyncio
async def test_model_not_found_falls_back_to_first_installed():
    client = _fake_client(
        "qwen2.5:1.5b",
        warmup_error=ollama.ResponseError("model 'qwen2.5:1.5b' not found", 404),
        installed=["gemma3:1b", "qwen2.5:3b"],
    )
    factory, session = _session_factory()
    fallback_client = _fake_client("gemma3:1b")

    with patch(
        "pigents.agent.core.LocalLLMClient", return_value=fallback_client
    ) as client_cls:
        result = await _warmup_with_fallback(
            client, host="http://node:11434", max_tokens=256,
            agent_id=uuid.uuid4(), session_factory=factory,
        )

    assert result is fallback_client
    assert client_cls.call_args.kwargs["model"] == "gemma3:1b"
    assert client_cls.call_args.kwargs["max_tokens"] == 256
    fallback_client.warmup.assert_awaited_once()
    # local_model_fallback audit event was written.
    audit_params = session.execute.call_args.args[1]
    assert audit_params["event_type"] == "local_model_fallback"
    assert "qwen2.5:1.5b" in audit_params["details"]
    assert "gemma3:1b" in audit_params["details"]


@pytest.mark.asyncio
async def test_non_404_warmup_failure_keeps_client():
    client = _fake_client("gemma3:1b", warmup_error=ConnectionError("refused"))
    factory, session = _session_factory()

    result = await _warmup_with_fallback(
        client, host="http://node:11434", max_tokens=256,
        agent_id=uuid.uuid4(), session_factory=factory,
    )

    assert result is client
    client.list_models.assert_not_called()
    session.execute.assert_not_called()


@pytest.mark.asyncio
async def test_404_with_no_installed_models_keeps_client():
    client = _fake_client(
        "gemma3:1b",
        warmup_error=ollama.ResponseError("model 'gemma3:1b' not found", 404),
        installed=ConnectionError("refused"),
    )
    factory, session = _session_factory()

    result = await _warmup_with_fallback(
        client, host="http://node:11434", max_tokens=256,
        agent_id=uuid.uuid4(), session_factory=factory,
    )

    assert result is client
    session.execute.assert_not_called()


# ---------------------------------------------------------------------------
# Dashboard agent_edit validation
# ---------------------------------------------------------------------------


def _make_edit_app(*, ollama_host: str | None):
    import pigents.dashboard.app as dashboard_app

    session = MagicMock()
    session.__aenter__ = AsyncMock(return_value=session)
    session.__aexit__ = AsyncMock(return_value=False)
    session.commit = AsyncMock()

    async def _execute(*_a, **_kw):  # type: ignore[no-untyped-def]
        r = MagicMock()
        r.scalar_one_or_none.return_value = ollama_host
        return r

    session.execute = _execute
    dashboard_app.state.session_factory = MagicMock(return_value=session)
    return dashboard_app


_EDIT_FORM = {"role": "tester", "heartbeat_interval": "60"}


def test_agent_edit_rejects_model_not_installed_on_node():
    dashboard_app = _make_edit_app(ollama_host="http://node:11434")
    agent_id = uuid.uuid4()

    with patch.object(
        agents_router, "fetch_installed_models",
        new=AsyncMock(return_value=["gemma3:1b", "qwen2.5:3b"]),
    ):
        client = TestClient(dashboard_app.app, raise_server_exceptions=True)
        resp = client.post(
            f"/agents/{agent_id}/edit",
            data={**_EDIT_FORM, "local_model": "qwen2.5:1.5b"},
            follow_redirects=False,
        )

    assert resp.status_code == 400
    assert "not installed" in resp.text


def test_agent_edit_accepts_installed_model():
    dashboard_app = _make_edit_app(ollama_host="http://node:11434")
    agent_id = uuid.uuid4()

    with patch.object(
        agents_router, "fetch_installed_models",
        new=AsyncMock(return_value=["gemma3:1b", "qwen2.5:3b"]),
    ):
        client = TestClient(dashboard_app.app, raise_server_exceptions=True)
        resp = client.post(
            f"/agents/{agent_id}/edit",
            data={**_EDIT_FORM, "local_model": "gemma3:1b"},
            follow_redirects=False,
        )

    assert resp.status_code == 303


def test_agent_edit_skips_validation_when_node_unreachable():
    """None from _fetch_installed_models means 'could not verify' — don't block."""
    dashboard_app = _make_edit_app(ollama_host="http://node:11434")
    agent_id = uuid.uuid4()

    with patch.object(
        agents_router, "fetch_installed_models", new=AsyncMock(return_value=None)
    ):
        client = TestClient(dashboard_app.app, raise_server_exceptions=True)
        resp = client.post(
            f"/agents/{agent_id}/edit",
            data={**_EDIT_FORM, "local_model": "anything:1b"},
            follow_redirects=False,
        )

    assert resp.status_code == 303
