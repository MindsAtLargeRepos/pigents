"""Tests for pigents.seeding (`pigents seed`) and the canonical persona markdown in personas/.

Covers:
- ``load_persona_files`` reads each agent dir and returns non-empty persona/behavior.
- The persona text is realistic — no leftover TV-character lore.
- ``seed()`` upserts content into ``agent_instruction_files`` and is re-runnable
  (second run updates in place rather than inserting a duplicate).
"""
from __future__ import annotations

import asyncio
import uuid

import pytest
from sqlalchemy import text

from pigents import seeding as seed_personas
from pigents.db.session import build_engine

AGENTS = ("dennis", "mac", "charlie")
# Lore terms from the old It's Always Sunny personas that must never come back.
BANNED = (
    "always sunny",
    "golden god",
    "god is watching",
    "mcdonald",
    "reynolds",
    "rum ham",
    "nightman",
    "paddy",
    "wild card",
    "best friend",
)

COLLECTIVE_ID = uuid.UUID("cccccccc-0000-0000-0000-0000000a0001")
DENNIS_ID = uuid.UUID("aaaaaaaa-0000-0000-0000-0000000a0001")


def _run(coro):  # type: ignore[no-untyped-def]
    return asyncio.run(coro)


def test_load_persona_files_has_all_agents() -> None:
    files = seed_personas.load_persona_files()
    for name in AGENTS:
        assert name in files, f"missing persona dir for {name}"
        assert files[name]["persona.md"].strip(), f"{name} persona is empty"
        assert files[name]["behavior.md"].strip(), f"{name} behavior is empty"


def test_personas_have_no_tv_lore() -> None:
    files = seed_personas.load_persona_files()
    for name, contents in files.items():
        blob = " ".join(contents.values()).lower()
        for term in BANNED:
            assert term not in blob, f"{name} persona still references '{term}'"


def test_personas_keep_their_names() -> None:
    files = seed_personas.load_persona_files()
    for name in AGENTS:
        assert name in files[name]["persona.md"].lower()


@pytest.fixture()
def dennis_agent(db_url: str, schema: None):  # noqa: ARG001
    async def _setup() -> None:
        eng = build_engine(db_url)
        try:
            async with eng.begin() as conn:
                await conn.execute(
                    text(
                        "INSERT INTO collectives (id, name, created_at)"
                        " VALUES (:id, :name, NOW()) ON CONFLICT (id) DO NOTHING"
                    ),
                    {"id": str(COLLECTIVE_ID), "name": "persona-test-collective"},
                )
                await conn.execute(
                    text(
                        "INSERT INTO agents (id, collective_id, name, role, status,"
                        " heartbeat_interval, created_at)"
                        " VALUES (:id, :cid, 'dennis', 'coordinator', 'offline', 60, NOW())"
                        " ON CONFLICT (id) DO NOTHING"
                    ),
                    {"id": str(DENNIS_ID), "cid": str(COLLECTIVE_ID)},
                )
                await conn.execute(
                    text("DELETE FROM agent_instruction_files WHERE agent_id = :id"),
                    {"id": str(DENNIS_ID)},
                )
        finally:
            await eng.dispose()

    _run(_setup())
    yield


def test_seed_upserts_and_is_rerunnable(db_url: str, dennis_agent: None) -> None:  # noqa: ARG001
    async def _check() -> None:
        # First run inserts.
        await seed_personas.seed(db_url, agents=["dennis"])
        eng = build_engine(db_url)
        try:
            async with eng.connect() as conn:
                rows = (
                    await conn.execute(
                        text(
                            "SELECT filename, content FROM agent_instruction_files"
                            " WHERE agent_id = :id ORDER BY filename"
                        ),
                        {"id": str(DENNIS_ID)},
                    )
                ).all()
            got = {r[0]: r[1] for r in rows}
            assert "persona.md" in got and "behavior.md" in got
            assert "coordinator" in got["persona.md"].lower()

            # Second run must update in place, not duplicate.
            await seed_personas.seed(db_url, agents=["dennis"])
            async with eng.connect() as conn:
                count = (
                    await conn.execute(
                        text(
                            "SELECT count(*) FROM agent_instruction_files"
                            " WHERE agent_id = :id AND filename = 'persona.md'"
                        ),
                        {"id": str(DENNIS_ID)},
                    )
                ).scalar_one()
            assert count == 1
        finally:
            await eng.dispose()

    _run(_check())
