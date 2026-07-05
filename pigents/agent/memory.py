"""Agent memory read/write for private (AGT-06) and collective (AGT-07) namespaces."""
from __future__ import annotations

import json as _json
import uuid
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from pigents.db.models import AgentMemory as AgentMemoryRow


class AgentMemory:
    """Persists key/value pairs scoped to an agent or to the shared collective."""

    def __init__(
        self,
        agent_id: uuid.UUID,
        collective_id: uuid.UUID,
        session_factory: async_sessionmaker[AsyncSession],
    ) -> None:
        self._agent_id = agent_id
        self._collective_id = collective_id
        self._session_factory = session_factory

    async def write(self, key: str, value: Any, namespace: str = "private") -> None:
        async with self._session_factory() as session:
            async with session.begin():
                if namespace == "private":
                    stmt = (
                        insert(AgentMemoryRow)
                        .values(
                            agent_id=self._agent_id,
                            collective_id=self._collective_id,
                            namespace="private",
                            key=key,
                            value=value,
                        )
                        .on_conflict_do_update(
                            constraint="agent_memory_agent_key_unique",
                            set_={"value": value, "updated_at": func.now()},
                        )
                    )
                    await session.execute(stmt)
                else:
                    # Postgres treats NULLs as distinct in unique constraints, so ON CONFLICT
                    # won't fire for collective rows. Use SELECT FOR UPDATE + update-or-insert.
                    result = await session.execute(
                        select(AgentMemoryRow)
                        .where(
                            AgentMemoryRow.collective_id == self._collective_id,
                            AgentMemoryRow.namespace == "collective",
                            AgentMemoryRow.key == key,
                            AgentMemoryRow.agent_id.is_(None),
                        )
                        .with_for_update()
                    )
                    row = result.scalar_one_or_none()
                    if row is None:
                        session.add(
                            AgentMemoryRow(
                                agent_id=None,
                                collective_id=self._collective_id,
                                namespace="collective",
                                key=key,
                                value=value,
                            )
                        )
                    else:
                        row.value = value

    async def read(self, key: str, namespace: str = "private") -> Any | None:
        async with self._session_factory() as session:
            if namespace == "private":
                result = await session.execute(
                    select(AgentMemoryRow).where(
                        AgentMemoryRow.agent_id == self._agent_id,
                        AgentMemoryRow.namespace == "private",
                        AgentMemoryRow.key == key,
                    )
                )
            else:
                result = await session.execute(
                    select(AgentMemoryRow).where(
                        AgentMemoryRow.collective_id == self._collective_id,
                        AgentMemoryRow.namespace == "collective",
                        AgentMemoryRow.key == key,
                        AgentMemoryRow.agent_id.is_(None),
                    )
                )
            row = result.scalar_one_or_none()
            return row.value if row is not None else None

    async def read_all(self, namespace: str = "private") -> dict[str, Any]:
        async with self._session_factory() as session:
            if namespace == "private":
                result = await session.execute(
                    select(AgentMemoryRow).where(
                        AgentMemoryRow.agent_id == self._agent_id,
                        AgentMemoryRow.namespace == "private",
                    )
                )
            else:
                result = await session.execute(
                    select(AgentMemoryRow).where(
                        AgentMemoryRow.collective_id == self._collective_id,
                        AgentMemoryRow.namespace == "collective",
                        AgentMemoryRow.agent_id.is_(None),
                    )
                )
            rows = result.scalars().all()
            return {row.key: row.value for row in rows}

    async def delete(self, key: str, namespace: str = "private") -> None:
        async with self._session_factory() as session:
            async with session.begin():
                if namespace == "private":
                    await session.execute(
                        delete(AgentMemoryRow).where(
                            AgentMemoryRow.agent_id == self._agent_id,
                            AgentMemoryRow.namespace == "private",
                            AgentMemoryRow.key == key,
                        )
                    )
                else:
                    await session.execute(
                        delete(AgentMemoryRow).where(
                            AgentMemoryRow.collective_id == self._collective_id,
                            AgentMemoryRow.namespace == "collective",
                            AgentMemoryRow.key == key,
                            AgentMemoryRow.agent_id.is_(None),
                        )
                    )


async def load_memories_for_prompt(
    agent_id: uuid.UUID,
    collective_id: uuid.UUID,
    session: AsyncSession,
    limit: int = 20,
) -> str:
    """Return the agent's private memories formatted for prompt injection.

    Returns an empty string when there are no stored memories.
    Each row is rendered as ``key: value`` on its own line, capped at 200 chars.
    Most-recently-updated rows appear first so stale entries don't displace fresh ones.
    """
    result = await session.execute(
        select(AgentMemoryRow)
        .where(
            AgentMemoryRow.agent_id == agent_id,
            AgentMemoryRow.namespace == "private",
        )
        .order_by(AgentMemoryRow.updated_at.desc())
        .limit(limit)
    )
    rows = list(result.scalars().all())
    if not rows:
        return ""

    lines: list[str] = []
    for row in rows:
        val_str = row.value if isinstance(row.value, str) else _json.dumps(row.value)
        if len(val_str) > 200:
            val_str = val_str[:197] + "..."
        lines.append(f"{row.key}: {val_str}")
    return "\n".join(lines)
