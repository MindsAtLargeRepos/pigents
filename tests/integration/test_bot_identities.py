"""P9-02 — load_identities() returns decrypted bot credentials per agent."""
from __future__ import annotations

import asyncio
import os
import uuid

import pytest
from sqlalchemy import text

from pigents.db.encryption import decrypt, encrypt, generate_key
from pigents.db.session import build_engine, build_session_factory
from pigents.messaging.identities import load_identities

COLLECTIVE_ID = uuid.UUID("cccccccc-0000-0000-0000-000000009002")
AGENT_A_ID = uuid.UUID("aaaaaaaa-0000-0000-0000-000000009002")
AGENT_B_ID = uuid.UUID("bbbbbbbb-0000-0000-0000-000000009002")

_TEST_KEY = generate_key()
_BOT_TOKEN = "xoxb-test-12345"
_APP_TOKEN = "xapp-test-67890"
_TG_TOKEN = "123456789:AABBCCtest"


def _run(coro):  # type: ignore[no-untyped-def]
    return asyncio.run(coro)


@pytest.fixture(scope="module", autouse=True)
def seed(db_url: str, schema: None) -> None:  # noqa: ARG001
    async def _seed() -> None:
        os.environ["PIGENTS_MASTER_KEY"] = _TEST_KEY
        eng = build_engine(db_url)
        try:
            async with eng.begin() as conn:
                await conn.execute(
                    text(
                        "INSERT INTO collectives (id, name, created_at)"
                        " VALUES (:id, 'p9-id-collective', NOW())"
                        " ON CONFLICT (id) DO NOTHING"
                    ),
                    {"id": str(COLLECTIVE_ID)},
                )
                for agent_id, name in [(AGENT_A_ID, "p9-id-agent-a"), (AGENT_B_ID, "p9-id-agent-b")]:
                    await conn.execute(
                        text(
                            "INSERT INTO agents"
                            " (id, collective_id, name, role, status, heartbeat_interval, created_at)"
                            " VALUES (:id, :cid, :name, 'tester', 'offline', 60, NOW())"
                            " ON CONFLICT (id) DO NOTHING"
                        ),
                        {"id": str(agent_id), "cid": str(COLLECTIVE_ID), "name": name},
                    )
                # Agent A: enabled Slack identity (bot + app tokens)
                await conn.execute(
                    text(
                        "INSERT INTO agent_bot_identities"
                        " (id, agent_id, platform, bot_token_encrypted, app_token_encrypted,"
                        "  display_name, enabled, created_at)"
                        " VALUES (:id, :aid, 'slack', :bot, :app, 'Agent A Slack', true, NOW())"
                        " ON CONFLICT (agent_id, platform) DO UPDATE"
                        " SET bot_token_encrypted=EXCLUDED.bot_token_encrypted,"
                        "     app_token_encrypted=EXCLUDED.app_token_encrypted,"
                        "     enabled=EXCLUDED.enabled"
                    ),
                    {
                        "id": str(uuid.uuid4()),
                        "aid": str(AGENT_A_ID),
                        "bot": encrypt(_BOT_TOKEN),
                        "app": encrypt(_APP_TOKEN),
                    },
                )
                # Agent B: disabled Slack identity (should be excluded)
                await conn.execute(
                    text(
                        "INSERT INTO agent_bot_identities"
                        " (id, agent_id, platform, bot_token_encrypted,"
                        "  display_name, enabled, created_at)"
                        " VALUES (:id, :aid, 'slack', :bot, 'Agent B Slack', false, NOW())"
                        " ON CONFLICT (agent_id, platform) DO UPDATE"
                        " SET bot_token_encrypted=EXCLUDED.bot_token_encrypted,"
                        "     enabled=EXCLUDED.enabled"
                    ),
                    {
                        "id": str(uuid.uuid4()),
                        "aid": str(AGENT_B_ID),
                        "bot": encrypt("xoxb-should-not-appear"),
                    },
                )
                # Agent A: Telegram identity (different platform — should not appear in Slack query)
                await conn.execute(
                    text(
                        "INSERT INTO agent_bot_identities"
                        " (id, agent_id, platform, bot_token_encrypted,"
                        "  display_name, enabled, created_at)"
                        " VALUES (:id, :aid, 'telegram', :bot, 'Agent A TG', true, NOW())"
                        " ON CONFLICT (agent_id, platform) DO UPDATE"
                        " SET bot_token_encrypted=EXCLUDED.bot_token_encrypted,"
                        "     enabled=EXCLUDED.enabled"
                    ),
                    {
                        "id": str(uuid.uuid4()),
                        "aid": str(AGENT_A_ID),
                        "bot": encrypt(_TG_TOKEN),
                    },
                )
        finally:
            await eng.dispose()

    _run(_seed())


@pytest.fixture(autouse=True)
def _set_key() -> None:
    os.environ["PIGENTS_MASTER_KEY"] = _TEST_KEY


# ---------------------------------------------------------------------------
# Unit: encrypt/decrypt round-trip
# ---------------------------------------------------------------------------

def test_token_round_trip() -> None:
    ciphertext = encrypt(_BOT_TOKEN)
    assert ciphertext != _BOT_TOKEN
    assert decrypt(ciphertext) == _BOT_TOKEN


def test_app_token_round_trip() -> None:
    ciphertext = encrypt(_APP_TOKEN)
    assert decrypt(ciphertext) == _APP_TOKEN


# ---------------------------------------------------------------------------
# Integration: load_identities against real DB
# ---------------------------------------------------------------------------

async def test_load_slack_identities_returns_agent_a(db_url: str) -> None:
    """Enabled Slack identity for agent A is returned with decrypted tokens."""
    sf = build_session_factory(build_engine(db_url))
    async with sf() as session:
        result = await load_identities(session, COLLECTIVE_ID, "slack")

    assert AGENT_A_ID in result
    bot_token, app_token, display_name = result[AGENT_A_ID]
    assert bot_token == _BOT_TOKEN
    assert app_token == _APP_TOKEN
    assert display_name == "Agent A Slack"


async def test_load_slack_identities_excludes_disabled(db_url: str) -> None:
    """Disabled identity for agent B must not appear."""
    sf = build_session_factory(build_engine(db_url))
    async with sf() as session:
        result = await load_identities(session, COLLECTIVE_ID, "slack")

    assert AGENT_B_ID not in result


async def test_load_slack_excludes_telegram_rows(db_url: str) -> None:
    """Telegram identity for agent A must not appear in a Slack query."""
    sf = build_session_factory(build_engine(db_url))
    async with sf() as session:
        result = await load_identities(session, COLLECTIVE_ID, "slack")

    # Only one entry (agent A's Slack); telegram row must not bleed in
    assert len(result) == 1


async def test_load_telegram_identities_returns_agent_a(db_url: str) -> None:
    """Enabled Telegram identity for agent A is returned."""
    sf = build_session_factory(build_engine(db_url))
    async with sf() as session:
        result = await load_identities(session, COLLECTIVE_ID, "telegram")

    assert AGENT_A_ID in result
    bot_token, app_token, display_name = result[AGENT_A_ID]
    assert bot_token == _TG_TOKEN
    assert app_token is None  # Telegram has no app token


async def test_load_identities_empty_for_unknown_collective(db_url: str) -> None:
    """Unknown collective returns an empty dict."""
    sf = build_session_factory(build_engine(db_url))
    async with sf() as session:
        result = await load_identities(session, uuid.uuid4(), "slack")

    assert result == {}


async def test_load_identities_empty_for_unknown_platform(db_url: str) -> None:
    """Platform with no rows returns an empty dict."""
    sf = build_session_factory(build_engine(db_url))
    async with sf() as session:
        result = await load_identities(session, COLLECTIVE_ID, "discord")

    assert result == {}
