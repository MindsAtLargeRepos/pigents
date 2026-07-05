"""P11-06 — TTL cache for load_instructions.

Covers:
- (a) Two calls within 30s return the same dict object; DB queried only once.
- (b) After TTL expiry, the next call re-queries and updates the cache.
- (c) Content updated in the DB is reflected on the first call after TTL expiry.
"""
from __future__ import annotations

import time
import uuid
from unittest.mock import AsyncMock, MagicMock

import pytest

import pigents.agent.instructions as instr_module
from pigents.agent.instructions import load_instructions


def _make_session(*rows: tuple[str, str]) -> MagicMock:
    """Return a mock AsyncSession whose execute() yields the given (filename, content) rows."""
    mock_rows = []
    for filename, content in rows:
        r = MagicMock()
        r.filename = filename
        r.content = content
        mock_rows.append(r)

    result = MagicMock()
    result.scalars.return_value.all.return_value = mock_rows

    session = MagicMock()
    session.execute = AsyncMock(return_value=result)
    return session


@pytest.fixture(autouse=True)
def clear_cache() -> None:
    instr_module._cache.clear()


# ---------------------------------------------------------------------------
# (a) Cache hit within TTL
# ---------------------------------------------------------------------------


async def test_cache_hit_returns_same_object_without_second_db_query() -> None:
    agent_id = uuid.uuid4()
    session = _make_session(("persona.md", "You are a test agent."))

    result1 = await load_instructions(agent_id, session)
    result2 = await load_instructions(agent_id, session)

    assert result1 is result2
    assert session.execute.call_count == 1


# ---------------------------------------------------------------------------
# (b) Cache miss after TTL expiry
# ---------------------------------------------------------------------------


async def test_cache_miss_after_ttl_expiry(monkeypatch: pytest.MonkeyPatch) -> None:
    agent_id = uuid.uuid4()
    session = _make_session(("persona.md", "Content."))

    tick = [0.0]
    monkeypatch.setattr(time, "monotonic", lambda: tick[0])

    # First call at T=0 — populates cache
    await load_instructions(agent_id, session)
    assert session.execute.call_count == 1

    # Advance past TTL
    tick[0] = instr_module._CACHE_TTL + 1.0

    # Second call — cache expired, re-queries DB
    await load_instructions(agent_id, session)
    assert session.execute.call_count == 2


# ---------------------------------------------------------------------------
# (c) Updated DB content visible after TTL expiry
# ---------------------------------------------------------------------------


async def test_updated_content_visible_after_ttl(monkeypatch: pytest.MonkeyPatch) -> None:
    agent_id = uuid.uuid4()

    tick = [0.0]
    monkeypatch.setattr(time, "monotonic", lambda: tick[0])

    call_count = [0]

    async def fake_execute(_stmt):  # type: ignore[no-untyped-def]
        call_count[0] += 1
        row = MagicMock()
        row.filename = "persona.md"
        row.content = f"Version {call_count[0]}"
        result = MagicMock()
        result.scalars.return_value.all.return_value = [row]
        return result

    session = MagicMock()
    session.execute = fake_execute

    # First call — gets v1, caches it
    result1 = await load_instructions(agent_id, session)
    assert result1["persona.md"] == "Version 1"

    # Advance past TTL
    tick[0] = instr_module._CACHE_TTL + 1.0

    # Second call — cache expired, re-queries and gets v2
    result2 = await load_instructions(agent_id, session)
    assert result2["persona.md"] == "Version 2"
    assert call_count[0] == 2
