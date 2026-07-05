"""Hermes-style per-agent instruction files: loading and context assembly (P10-02).

Research spike — NousResearch/Hermes-Function-Calling
-----------------------------------------------------
The plan directed a research spike against the Hermes agent to mirror its
context-budget / truncation strategy. Findings after reading ``prompter.py``
and ``functioncall.py``:

- **Token-budget measurement:** None. Hermes does *not* count prompt tokens or
  track a context-window budget anywhere in its prompt path. ``PromptManager``
  concatenates Role / Objective / Tools / Examples / Schema / Instructions from
  a YAML template with no size accounting.
- **Truncation / summarisation strategy:** None. The only size-related knobs are
  an *output* cap (``max_new_tokens=1500`` on generation) and a recursion guard
  (``max_depth=5``). The prompt itself grows unbounded across tool-call loops —
  Hermes simply assumes a large-context cloud model and never trims the input.
- **Load-time vs prompt-assembly-time:** Assembly happens at prompt-assembly
  time (inside ``generate_prompt()``), not at load time. Files/schema are read
  and formatted on each call.

**Conclusion for Pigent:** Hermes offers a clean *layout* convention (named,
role-specific files concatenated into one system block) but no reusable budget
logic — it targets large-context models, whereas our local ``qwen2.5:3b`` has
a ~2K–4K-token effective window. So we adopt the Hermes *file layout* and add
our own priority-aware truncation, run at prompt-assembly time (each task cycle,
so dashboard edits take effect without a restart — see P10-03):

- Token count is estimated at 1 token ≈ 4 characters (no tokenizer dependency on
  the Pi 4).
- Sections are assembled in canonical order ``persona → behavior → memory →
  skills`` and joined with ``---`` separators.
- Importance order is the same as canonical order: ``persona`` is never
  truncated; when the budget is tight, the lowest-priority sections (``skills``
  then ``memory`` then ``behavior``) are trimmed first. A truncated section ends
  with ``TRUNCATION_MARKER`` so the caller (P10-03) can detect trimming and warn.
"""
from __future__ import annotations

import time
import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from pigents.db.models import AgentInstructionFile
from pigents.llm.tokens import chars_per_token

# R7: 60 s TTL (monotonic clock) — dashboard instruction edits propagate to a
# running agent within one minute without a restart.
_CACHE_TTL = 60.0
_cache: dict[uuid.UUID, tuple[dict[str, str], float]] = {}

# Canonical assembly order. Also the importance order: earlier = higher priority,
# trimmed last. ``persona.md`` is never truncated.
CANONICAL_ORDER: tuple[str, ...] = ("persona.md", "behavior.md", "memory.md", "skills.md")
NEVER_TRUNCATE: frozenset[str] = frozenset({"persona.md"})

SEPARATOR = "\n\n---\n\n"
TRUNCATION_MARKER = "\n\n[... truncated to fit context budget ...]"

DEFAULT_TOKEN_BUDGET = 1500


async def load_instructions(
    agent_id: uuid.UUID,
    session: AsyncSession,
) -> dict[str, str]:
    """Return ``{filename: content}`` for all instruction files of *agent_id*.

    Results are cached per agent_id for up to ``_CACHE_TTL`` seconds so that
    repeated calls within one heartbeat cycle avoid redundant DB round-trips.
    Dashboard edits are reflected within one TTL window (≤30 s).
    """
    now = time.monotonic()
    cached = _cache.get(agent_id)
    if cached is not None:
        instructions, loaded_at = cached
        if now - loaded_at < _CACHE_TTL:
            return instructions

    rows = (
        await session.execute(
            select(AgentInstructionFile).where(
                AgentInstructionFile.agent_id == agent_id
            )
        )
    ).scalars().all()
    instructions = {row.filename: row.content for row in rows}
    _cache[agent_id] = (instructions, time.monotonic())
    return instructions


def _ordered_sections(instructions: dict[str, str]) -> list[tuple[str, str]]:
    """Non-empty sections in canonical order, with any non-standard files last."""
    sections: list[tuple[str, str]] = []
    for filename in CANONICAL_ORDER:
        content = (instructions.get(filename) or "").strip()
        if content:
            sections.append((filename, content))
    # Append any non-canonical files (lowest priority) so nothing is silently dropped.
    for filename in sorted(instructions):
        if filename in CANONICAL_ORDER:
            continue
        content = (instructions.get(filename) or "").strip()
        if content:
            sections.append((filename, content))
    return sections


async def build_system_context(
    instructions: dict[str, str],
    token_budget: int = DEFAULT_TOKEN_BUDGET,
) -> str:
    """Assemble instruction files into a single system-context string.

    Sections are concatenated in ``persona → behavior → memory → skills`` order,
    joined by ``---`` separators. Empty (whitespace-only) files are excluded. If
    every file is empty, returns ``""``.

    When the estimated token count exceeds *token_budget*, lower-priority sections
    are truncated first; ``persona.md`` is never truncated (it is always included
    in full, even if it alone exceeds the budget). A truncated section ends with
    ``TRUNCATION_MARKER`` — callers can check for it to know trimming occurred.
    """
    sections = _ordered_sections(instructions)
    if not sections:
        return ""

    char_budget = int(token_budget * chars_per_token())
    sep_cost = len(SEPARATOR)
    marker_len = len(TRUNCATION_MARKER)

    kept: list[str] = []
    used = 0
    for filename, content in sections:
        sep = sep_cost if kept else 0

        if filename in NEVER_TRUNCATE:
            kept.append(content)
            used += sep + len(content)
            continue

        remaining = char_budget - used - sep
        if remaining <= 0:
            continue  # budget exhausted — skip this and all lower-priority sections

        if len(content) <= remaining:
            kept.append(content)
            used += sep + len(content)
        else:
            keep_chars = remaining - marker_len
            if keep_chars <= 0:
                continue  # not even room for a marker; skip
            piece = content[:keep_chars].rstrip() + TRUNCATION_MARKER
            kept.append(piece)
            used += sep + len(piece)

    return SEPARATOR.join(kept)
