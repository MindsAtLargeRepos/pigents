"""Host-call executor — the agent-process side of the skill sandbox protocol.

Skills request platform services over stdout/stdin (see ``pigents.skills.sdk``).
This module validates each request against the v1 allowlist and executes it
**scoped to the calling agent's identity** — the skill supplies only business
parameters (keys, values, recipient names), never credentials or UUIDs.

v1 methods:
- ``memory.get``   {key, namespace?}           → {value, found}
- ``memory.set``   {key, value, namespace?}    → {ok}
- ``message.send`` {content, to_agent?}        → {ok, recipients}
"""
from __future__ import annotations

import json
import logging
import uuid
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

logger = logging.getLogger(__name__)

ALLOWED_METHODS = frozenset({"memory.get", "memory.set", "message.send"})


class HostAPIError(Exception):
    """A host call failed; the message is returned to the skill as its error."""


class HostAPI:
    """Executes allowlisted host calls for one agent."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        agent_id: uuid.UUID,
        collective_id: uuid.UUID,
    ) -> None:
        self._factory = session_factory
        self._agent_id = agent_id
        self._collective_id = collective_id

    async def call(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method not in ALLOWED_METHODS:
            raise HostAPIError(f"host method {method!r} is not allowed")
        if not isinstance(params, dict):
            raise HostAPIError("params must be an object")
        try:
            if method == "memory.get":
                return await self._memory_get(params)
            if method == "memory.set":
                return await self._memory_set(params)
            return await self._message_send(params)
        except HostAPIError:
            raise
        except Exception as exc:  # noqa: BLE001 — surfaced to the skill as an error
            logger.warning("host call %s failed: %s", method, exc)
            raise HostAPIError(f"{method} failed: {exc}") from exc

    # -- helpers --------------------------------------------------------------

    @staticmethod
    def _namespace(params: dict[str, Any]) -> str:
        namespace = params.get("namespace", "private")
        return namespace if namespace in ("private", "collective") else "private"

    @staticmethod
    def _required_key(params: dict[str, Any]) -> str:
        key = str(params.get("key", "")).strip()
        if not key:
            raise HostAPIError("key is required")
        return key

    # -- memory ---------------------------------------------------------------

    async def _memory_get(self, params: dict[str, Any]) -> dict[str, Any]:
        key = self._required_key(params)
        namespace = self._namespace(params)
        async with self._factory() as session:
            if namespace == "private":
                row = (
                    await session.execute(
                        text(
                            "SELECT value FROM agent_memory"
                            " WHERE agent_id = :aid AND namespace = 'private'"
                            "   AND key = :key"
                        ),
                        {"aid": str(self._agent_id), "key": key},
                    )
                ).first()
            else:
                row = (
                    await session.execute(
                        text(
                            "SELECT value FROM agent_memory"
                            " WHERE collective_id = :cid AND namespace = 'collective'"
                            "   AND key = :key AND agent_id IS NULL"
                        ),
                        {"cid": str(self._collective_id), "key": key},
                    )
                ).first()
        if row is None:
            return {"value": None, "found": False}
        return {"value": row[0], "found": True}

    async def _memory_set(self, params: dict[str, Any]) -> dict[str, Any]:
        key = self._required_key(params)
        if "value" not in params:
            raise HostAPIError("value is required")
        namespace = self._namespace(params)
        value_json = json.dumps(params["value"])
        async with self._factory() as session:
            if namespace == "private":
                await session.execute(
                    text(
                        "INSERT INTO agent_memory"
                        " (id, agent_id, collective_id, namespace, key, value, updated_at)"
                        " VALUES (gen_random_uuid(), :aid, :cid, 'private', :key,"
                        "         cast(:value as jsonb), now())"
                        " ON CONFLICT ON CONSTRAINT agent_memory_agent_key_unique"
                        " DO UPDATE SET value = EXCLUDED.value, updated_at = now()"
                    ),
                    {
                        "aid": str(self._agent_id),
                        "cid": str(self._collective_id),
                        "key": key,
                        "value": value_json,
                    },
                )
            else:
                # No unique constraint covers collective rows (agent_id IS NULL):
                # update in place, insert when nothing matched.
                result = await session.execute(
                    text(
                        "UPDATE agent_memory"
                        " SET value = cast(:value as jsonb), updated_at = now()"
                        " WHERE collective_id = :cid AND namespace = 'collective'"
                        "   AND key = :key AND agent_id IS NULL"
                    ),
                    {"cid": str(self._collective_id), "key": key, "value": value_json},
                )
                if getattr(result, "rowcount", 0) == 0:
                    await session.execute(
                        text(
                            "INSERT INTO agent_memory"
                            " (id, collective_id, namespace, key, value, updated_at)"
                            " VALUES (gen_random_uuid(), :cid, 'collective', :key,"
                            "         cast(:value as jsonb), now())"
                        ),
                        {"cid": str(self._collective_id), "key": key, "value": value_json},
                    )
            await session.commit()
        return {"ok": True}

    # -- messaging ------------------------------------------------------------

    async def _message_send(self, params: dict[str, Any]) -> dict[str, Any]:
        content_text = str(params.get("content", "")).strip()
        if not content_text:
            raise HostAPIError("content is required")
        to_agent = params.get("to_agent") or None
        content_json = json.dumps({"text": content_text})

        async with self._factory() as session:
            if to_agent:
                row = (
                    await session.execute(
                        text(
                            "SELECT id, name FROM agents"
                            " WHERE name = :name AND collective_id = :cid"
                        ),
                        {"name": str(to_agent), "cid": str(self._collective_id)},
                    )
                ).first()
                if row is None:
                    raise HostAPIError(f"Agent {to_agent!r} not found in collective")
                targets = [(row[0], row[1])]
            else:
                rows = (
                    await session.execute(
                        text(
                            "SELECT id, name FROM agents"
                            " WHERE collective_id = :cid AND id != :aid"
                        ),
                        {"cid": str(self._collective_id), "aid": str(self._agent_id)},
                    )
                ).all()
                targets = [(r[0], r[1]) for r in rows]

            recipients: list[str] = []
            for target_id, target_name in targets:
                await session.execute(
                    text(
                        "INSERT INTO messages"
                        " (id, collective_id, from_agent_id, to_agent_id, content,"
                        "  source, direction, created_at)"
                        " VALUES (gen_random_uuid(), :cid, :from_id, :to_id,"
                        "         cast(:content as jsonb), 'agent', 'inbound', now())"
                    ),
                    {
                        "cid": str(self._collective_id),
                        "from_id": str(self._agent_id),
                        "to_id": str(target_id),
                        "content": content_json,
                    },
                )
                await session.execute(
                    text("SELECT pg_notify(:channel, '')"),
                    {"channel": f"pigents_agent_{target_id}"},
                )
                recipients.append(target_name)
            await session.commit()
        return {"ok": True, "recipients": recipients}
