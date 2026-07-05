"""Bot identity loading for the per-agent gateway processes (P9-02).

Loads all enabled AgentBotIdentity rows for a collective + platform and
decrypts their tokens, returning a ready-to-use credential map.
"""
from __future__ import annotations

import asyncio
import logging
import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from pigents.db.encryption import decrypt
from pigents.db.models import Agent, AgentBotIdentity

logger = logging.getLogger(__name__)

# How often a gateway with no usable identities re-checks the DB (R8).
IDENTITY_POLL_SECONDS = 60.0


async def load_identities(
    session: AsyncSession,
    collective_id: uuid.UUID,
    platform: str,
) -> dict[uuid.UUID, tuple[str, str | None, str | None]]:
    """Return ``{agent_id: (bot_token, app_token, display_name)}`` for *platform*.

    Only rows where ``enabled = true`` and the owning agent belongs to
    *collective_id* are included. *app_token* and *display_name* may be None.
    """
    rows = (
        await session.execute(
            select(AgentBotIdentity)
            .join(Agent, AgentBotIdentity.agent_id == Agent.id)
            .where(
                Agent.collective_id == collective_id,
                AgentBotIdentity.platform == platform,
                AgentBotIdentity.enabled.is_(True),
            )
        )
    ).scalars().all()

    result: dict[uuid.UUID, tuple[str, str | None, str | None]] = {}
    for row in rows:
        bot_token = decrypt(row.bot_token_encrypted)
        app_token = decrypt(row.app_token_encrypted) if row.app_token_encrypted else None
        result[row.agent_id] = (bot_token, app_token, row.display_name)
    return result


async def wait_for_identities(
    session_factory: Any,  # async_sessionmaker or test double
    collective_id: uuid.UUID,
    platform: str,
    shutdown: asyncio.Event,
    poll_seconds: float = IDENTITY_POLL_SECONDS,
) -> dict[uuid.UUID, tuple[str, str | None, str | None]]:
    """Block until at least one enabled identity exists for *platform* (R8).

    Unified no-identity behavior for every gateway: warn and re-poll
    ``agent_bot_identities`` every *poll_seconds* — never exit, never idle
    silently. Returns ``{}`` only when *shutdown* fires first.
    """
    while not shutdown.is_set():
        async with session_factory() as session:
            identities = await load_identities(session, collective_id, platform)
        if identities:
            return identities
        logger.warning(
            "No enabled %s identities for collective %s — re-polling in %.0fs "
            "(add one with `pigents identity set`)",
            platform,
            collective_id,
            poll_seconds,
        )
        try:
            await asyncio.wait_for(shutdown.wait(), timeout=poll_seconds)
        except TimeoutError:
            continue
    return {}
