"""R8 — unified gateway entrypoint and no-identity re-poll behavior.

Covers:
- pigents.messaging.__main__.run dispatches to the right platform module and
  an explicit --platform flag overrides PIGENTS_GATEWAY_PLATFORM.
- wait_for_identities warns and re-polls until identities appear (never
  exits, never idles silently), and returns {} promptly on shutdown.
"""
from __future__ import annotations

import asyncio
import uuid
from contextlib import asynccontextmanager
from unittest.mock import MagicMock, patch

import pytest

from pigents.messaging.identities import wait_for_identities

_COLLECTIVE_ID = uuid.UUID("cccccccc-0000-0000-0000-00000000ee08")


# ---------------------------------------------------------------------------
# Entrypoint dispatch
# ---------------------------------------------------------------------------


def _run_entrypoint(monkeypatch, platform_arg, env_platform=None) -> str:
    """Invoke __main__.run with mocked gateway mains; return which one ran."""
    from pigents.messaging import __main__ as gateway_main

    monkeypatch.setenv("PIGENTS_DATABASE_URL", "postgresql+asyncpg://u:p@db:5432/x")
    if env_platform is not None:
        monkeypatch.setenv("PIGENTS_GATEWAY_PLATFORM", env_platform)
    else:
        monkeypatch.delenv("PIGENTS_GATEWAY_PLATFORM", raising=False)

    ran: list[str] = []

    async def fake_slack(settings):  # noqa: ARG001
        ran.append("slack")

    async def fake_telegram(settings):  # noqa: ARG001
        ran.append("telegram")

    with (
        patch("pigents.messaging.slack.amain", fake_slack),
        patch("pigents.messaging.telegram.amain", fake_telegram),
        patch("pigents.logging.setup_logging"),
    ):
        assert gateway_main.run(platform_arg) == 0
    assert len(ran) == 1
    return ran[0]


def test_run_dispatches_slack(monkeypatch):
    assert _run_entrypoint(monkeypatch, "slack") == "slack"


def test_run_dispatches_telegram(monkeypatch):
    assert _run_entrypoint(monkeypatch, "telegram") == "telegram"


def test_platform_flag_overrides_env(monkeypatch):
    assert _run_entrypoint(monkeypatch, "slack", env_platform="telegram") == "slack"


def test_env_platform_used_without_flag(monkeypatch):
    assert _run_entrypoint(monkeypatch, None, env_platform="telegram") == "telegram"


def test_main_parses_platform_argument(monkeypatch):
    from pigents.messaging import __main__ as gateway_main

    with patch.object(gateway_main, "run", return_value=0) as run_mock:
        assert gateway_main.main(["--platform", "slack"]) == 0
    run_mock.assert_called_once_with("slack")


def test_cli_gateway_delegates_to_unified_entrypoint():
    from pigents.cli import build_parser

    args = build_parser().parse_args(["gateway", "--platform", "telegram"])
    with patch("pigents.messaging.__main__.run", return_value=0) as run_mock:
        assert args.func(args) == 0
    run_mock.assert_called_once_with("telegram")


# ---------------------------------------------------------------------------
# No-identity re-poll (both platforms share this helper)
# ---------------------------------------------------------------------------


def _factory_returning(batches: list[dict]):
    """Session factory whose successive load_identities results come from *batches*."""
    calls = {"n": 0}

    @asynccontextmanager
    async def _session():
        yield MagicMock()

    def factory():
        return _session()

    async def fake_load(session, collective_id, platform):  # noqa: ARG001
        result = batches[min(calls["n"], len(batches) - 1)]
        calls["n"] += 1
        return result

    return factory, fake_load, calls


@pytest.mark.asyncio
async def test_wait_for_identities_repolls_until_found(caplog):
    agent_id = uuid.uuid4()
    found = {agent_id: ("bot-token", None, "Bot")}
    factory, fake_load, calls = _factory_returning([{}, {}, found])
    shutdown = asyncio.Event()

    with (
        patch("pigents.messaging.identities.load_identities", fake_load),
        caplog.at_level("WARNING", logger="pigents.messaging.identities"),
    ):
        result = await asyncio.wait_for(
            wait_for_identities(
                factory, _COLLECTIVE_ID, "telegram", shutdown, poll_seconds=0.01
            ),
            timeout=5,
        )

    assert result == found
    assert calls["n"] == 3
    warnings = [r for r in caplog.records if "re-polling" in r.message]
    assert len(warnings) == 2, "Each empty poll must warn — never idle silently"


@pytest.mark.asyncio
async def test_wait_for_identities_returns_empty_on_shutdown():
    factory, fake_load, _ = _factory_returning([{}])
    shutdown = asyncio.Event()

    async def trigger_shutdown():
        await asyncio.sleep(0.05)
        shutdown.set()

    with patch("pigents.messaging.identities.load_identities", fake_load):
        result, _ = await asyncio.wait_for(
            asyncio.gather(
                wait_for_identities(
                    factory, _COLLECTIVE_ID, "slack", shutdown, poll_seconds=30
                ),
                trigger_shutdown(),
            ),
            timeout=5,
        )

    assert result == {}


@pytest.mark.asyncio
async def test_wait_for_identities_returns_immediately_when_present():
    agent_id = uuid.uuid4()
    found = {agent_id: ("bot-token", "app-token", "Bot")}
    factory, fake_load, calls = _factory_returning([found])
    shutdown = asyncio.Event()

    with patch("pigents.messaging.identities.load_identities", fake_load):
        result = await asyncio.wait_for(
            wait_for_identities(
                factory, _COLLECTIVE_ID, "slack", shutdown, poll_seconds=30
            ),
            timeout=5,
        )

    assert result == found
    assert calls["n"] == 1
