"""P10-02 — instruction loading and context assembly.

Covers:
- ``load_instructions`` returns content keyed by filename (DB-backed).
- ``build_system_context`` order, separators, empty-exclusion, all-empty case.
- Priority-aware truncation: persona never trimmed; lowest-priority trimmed first.
"""
from __future__ import annotations

import asyncio
import uuid

import pytest
from sqlalchemy import text

from pigents.agent.instructions import (
    SEPARATOR,
    TRUNCATION_MARKER,
    build_system_context,
    load_instructions,
)
from pigents.db.session import build_engine, build_session_factory

COLLECTIVE_ID = uuid.UUID("cccccccc-0000-0000-0000-000000010002")
AGENT_ID = uuid.UUID("aaaaaaaa-0000-0000-0000-000000010002")


def _run(coro):  # type: ignore[no-untyped-def]
    return asyncio.run(coro)


@pytest.fixture(scope="module", autouse=True)
def seed(db_url: str, schema: None) -> None:  # noqa: ARG001
    async def _seed() -> None:
        eng = build_engine(db_url)
        try:
            async with eng.begin() as conn:
                await conn.execute(
                    text(
                        "INSERT INTO collectives (id, name, created_at)"
                        " VALUES (:id, 'p10-instr-collective', NOW())"
                        " ON CONFLICT (id) DO NOTHING"
                    ),
                    {"id": str(COLLECTIVE_ID)},
                )
                await conn.execute(
                    text(
                        "INSERT INTO agents"
                        " (id, collective_id, name, role, status, heartbeat_interval, created_at)"
                        " VALUES (:id, :cid, 'p10-instr-agent', 'tester', 'offline', 60, NOW())"
                        " ON CONFLICT (id) DO NOTHING"
                    ),
                    {"id": str(AGENT_ID), "cid": str(COLLECTIVE_ID)},
                )
                files = {
                    "persona.md": "You are Dennis, the coordinator.",
                    "behavior.md": "Be terse. Escalate when unsure.",
                    "memory.md": "",
                    "skills.md": "",
                }
                for fname, content in files.items():
                    await conn.execute(
                        text(
                            "INSERT INTO agent_instruction_files"
                            " (id, agent_id, filename, content, created_at, updated_at)"
                            " VALUES (:id, :aid, :fn, :c, NOW(), NOW())"
                            " ON CONFLICT (agent_id, filename) DO UPDATE"
                            " SET content = EXCLUDED.content"
                        ),
                        {
                            "id": str(uuid.uuid4()),
                            "aid": str(AGENT_ID),
                            "fn": fname,
                            "c": content,
                        },
                    )
        finally:
            await eng.dispose()

    _run(_seed())


# ---------------------------------------------------------------------------
# load_instructions (DB-backed)
# ---------------------------------------------------------------------------


async def test_load_instructions_returns_content_by_filename(db_url: str) -> None:
    sf = build_session_factory(build_engine(db_url))
    async with sf() as session:
        result = await load_instructions(AGENT_ID, session)

    assert result["persona.md"] == "You are Dennis, the coordinator."
    assert result["behavior.md"] == "Be terse. Escalate when unsure."
    assert result["memory.md"] == ""
    assert result["skills.md"] == ""


async def test_load_instructions_empty_for_unknown_agent(db_url: str) -> None:
    sf = build_session_factory(build_engine(db_url))
    async with sf() as session:
        result = await load_instructions(uuid.uuid4(), session)
    assert result == {}


# ---------------------------------------------------------------------------
# build_system_context — ordering, separators, empties
# ---------------------------------------------------------------------------


async def test_canonical_order_with_separators() -> None:
    instructions = {
        "skills.md": "SKILLS",
        "memory.md": "MEMORY",
        "behavior.md": "BEHAVIOR",
        "persona.md": "PERSONA",
    }
    out = await build_system_context(instructions, token_budget=1500)
    assert out == SEPARATOR.join(["PERSONA", "BEHAVIOR", "MEMORY", "SKILLS"])
    # explicit order check
    assert out.index("PERSONA") < out.index("BEHAVIOR") < out.index("MEMORY") < out.index("SKILLS")


async def test_empty_files_excluded() -> None:
    instructions = {
        "persona.md": "PERSONA",
        "behavior.md": "   ",  # whitespace-only counts as empty
        "memory.md": "",
        "skills.md": "SKILLS",
    }
    out = await build_system_context(instructions, token_budget=1500)
    assert out == SEPARATOR.join(["PERSONA", "SKILLS"])


async def test_all_empty_returns_empty_string() -> None:
    instructions = {f: "" for f in ("persona.md", "behavior.md", "memory.md", "skills.md")}
    out = await build_system_context(instructions)
    assert out == ""


async def test_missing_keys_tolerated() -> None:
    out = await build_system_context({"persona.md": "ONLY PERSONA"})
    assert out == "ONLY PERSONA"


# ---------------------------------------------------------------------------
# build_system_context — priority-aware truncation
# ---------------------------------------------------------------------------


async def test_persona_never_truncated_even_over_budget() -> None:
    big_persona = "P" * 4000  # ~1000 tokens, exceeds a tiny budget
    instructions = {"persona.md": big_persona, "skills.md": "S" * 4000}
    out = await build_system_context(instructions, token_budget=100)  # 400 chars
    # Persona is preserved in full despite blowing the budget.
    assert big_persona in out
    # The lower-priority section gets no room left.
    assert "S" not in out
    assert TRUNCATION_MARKER not in out  # persona itself is never marked


async def test_lowest_priority_truncated_first() -> None:
    # Budget large enough for persona + behavior fully, partial memory, no skills.
    instructions = {
        "persona.md": "P" * 40,
        "behavior.md": "B" * 40,
        "memory.md": "M" * 4000,
        "skills.md": "S" * 4000,
    }
    out = await build_system_context(instructions, token_budget=100)  # 400 chars
    assert "P" * 40 in out
    assert "B" * 40 in out
    # memory partially present and marked truncated
    assert "M" in out
    assert TRUNCATION_MARKER in out
    # skills entirely dropped (budget exhausted by truncated memory)
    assert "S" not in out


async def test_no_truncation_when_within_budget() -> None:
    instructions = {
        "persona.md": "P" * 10,
        "behavior.md": "B" * 10,
        "memory.md": "M" * 10,
        "skills.md": "S" * 10,
    }
    out = await build_system_context(instructions, token_budget=1500)
    assert TRUNCATION_MARKER not in out
    assert all(c * 10 in out for c in ("P", "B", "M", "S"))
