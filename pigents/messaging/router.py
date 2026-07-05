"""Message routing — agent-to-agent (Phase 2) and human-facing bots (Phase 3).

Human-inbound flow (P3-01, P3-02):
  Bot receives message → route_human_message() → Message rows written → NOTIFY agents.

Agent-outbound flow (P3-03):
  Agent calls create_outbound_message() → Message row written → NOTIFY bot platform channel.
  Bot calls fetch_pending_outbound() / mark_delivered() to deliver and ack.
"""
from __future__ import annotations

import logging
import re
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from pigents.db.models import Agent, Message, Task
from pigents.db.notify import emit_notify

logger = logging.getLogger(__name__)

# Patterns used to detect a named agent target in human messages.
# Checked in order; first match against a known agent name wins.
_DIRECT_PATTERNS = [
    re.compile(r"@(\w+)", re.IGNORECASE),       # @Alice anywhere in message
    re.compile(r"^(\w+)\s*:", re.IGNORECASE),   # Alice: at start of message
]


def _extract_target_name(text: str, known_names: set[str]) -> str | None:
    """Return the first agent name found in *text*, or None (→ broadcast)."""
    normalized = {n.lower(): n for n in known_names}
    for pattern in _DIRECT_PATTERNS:
        for m in pattern.finditer(text):
            candidate = m.group(1).lower()
            if candidate in normalized:
                return normalized[candidate]
    return None


# ---------------------------------------------------------------------------
# Human → agent routing (P3-01, P3-02)
# ---------------------------------------------------------------------------

async def route_human_message(
    message_text: str,
    platform: str,
    platform_chat_id: str,
    collective_id: uuid.UUID,
    session: AsyncSession,
    platform_thread_id: str | None = None,
    target_agent_id: uuid.UUID | None = None,
) -> list[Message]:
    """Route an inbound human message to one or all agents (P3-01 + P3-02, P9-03).

    If *target_agent_id* is provided the message is directed to that agent directly,
    bypassing name-parsing entirely (used by per-agent bot gateways that already know
    their agent).  If omitted, the existing behaviour applies: extract a name from the
    text via @Name / "Name:" prefix, or broadcast to all agents if none is found.

    Writes Message rows, issues NOTIFY to each recipient, and flushes (caller commits).
    Returns the list of Message records created.
    """
    if target_agent_id is not None:
        agent_result = await session.execute(
            select(Agent).where(
                Agent.id == target_agent_id,
                Agent.collective_id == collective_id,
            )
        )
        agent = agent_result.scalar_one_or_none()
        recipients = [agent] if agent is not None else []
        target_label = str(target_agent_id)
    else:
        agents_result = await session.execute(
            select(Agent).where(Agent.collective_id == collective_id)
        )
        all_agents = list(agents_result.scalars().all())
        known_names = {a.name for a in all_agents}

        target_name = _extract_target_name(message_text, known_names)
        if target_name:
            recipients = [a for a in all_agents if a.name == target_name]
        else:
            recipients = all_agents  # broadcast (P3-02)
        target_label = target_name or "<broadcast>"

    messages: list[Message] = []
    for agent in recipients:
        msg = Message(
            collective_id=collective_id,
            from_agent_id=None,
            to_agent_id=agent.id,
            content={"text": message_text},
            source="human",
            direction="inbound",
            platform=platform,
            platform_chat_id=platform_chat_id,
            platform_thread_id=platform_thread_id,
        )
        session.add(msg)
        messages.append(msg)

    await session.flush()  # assign IDs before NOTIFYs

    for agent in recipients:
        await emit_notify(agent.id, session)

    logger.debug(
        "route_human_message: platform=%s chat=%s target=%s recipients=%d",
        platform, platform_chat_id, target_label, len(recipients),
    )
    return messages


# ---------------------------------------------------------------------------
# Agent → human outbound (P3-03)
# ---------------------------------------------------------------------------

async def create_outbound_message(
    content: Any,
    platform: str,
    platform_chat_id: str,
    collective_id: uuid.UUID,
    from_agent_id: uuid.UUID,
    session: AsyncSession,
    platform_thread_id: str | None = None,
) -> Message:
    """Queue an agent response for delivery to a human via the bot process (P3-03).

    Writes an outbound Message row and NOTIFYs the bot process listening on
    pigents_outbound_{platform} so it can deliver immediately without polling.
    Caller is responsible for committing the session.
    """
    msg = Message(
        collective_id=collective_id,
        from_agent_id=from_agent_id,
        to_agent_id=None,
        content=content,
        source="agent",
        direction="outbound",
        platform=platform,
        platform_chat_id=platform_chat_id,
        platform_thread_id=platform_thread_id,
    )
    session.add(msg)
    await session.flush()

    # NOTIFY the bot process for this platform so it wakes without polling.
    await session.execute(
        text("SELECT pg_notify(:channel, :payload)"),
        {"channel": f"pigents_outbound_{platform}", "payload": str(msg.id)},
    )
    logger.debug(
        "create_outbound_message: agent=%s platform=%s chat=%s msg=%s",
        from_agent_id, platform, platform_chat_id, msg.id,
    )
    return msg


async def fetch_pending_outbound(
    platform: str,
    collective_id: uuid.UUID,
    session: AsyncSession,
) -> list[Message]:
    """Fetch undelivered outbound messages for *platform* in *collective_id*.

    Called by bot processes on startup and on each NOTIFY from pigents_outbound_{platform}.
    """
    result = await session.execute(
        select(Message)
        .where(
            Message.collective_id == collective_id,
            Message.direction == "outbound",
            Message.platform == platform,
            Message.delivered_at.is_(None),
        )
        .order_by(Message.created_at)
    )
    return list(result.scalars().all())


async def mark_delivered(
    message_id: uuid.UUID,
    session: AsyncSession,
) -> None:
    """Mark an outbound message as delivered after the bot has sent it."""
    result = await session.execute(select(Message).where(Message.id == message_id))
    msg = result.scalar_one()
    msg.delivered_at = datetime.now(UTC)


# ---------------------------------------------------------------------------
# Agent-to-agent messaging (Phase 2 — unchanged)
# ---------------------------------------------------------------------------

async def send_message(
    from_agent_id: uuid.UUID,
    to_agent_name: str,
    collective_id: uuid.UUID,
    content: Any,
    session: AsyncSession,
) -> Message:
    """Write a message to a named agent and wake them via NOTIFY (MSG-01).

    Raises ValueError if the target agent name is not found in the collective.
    The caller is responsible for committing the session.
    """
    result = await session.execute(
        select(Agent).where(
            Agent.name == to_agent_name,
            Agent.collective_id == collective_id,
        )
    )
    target = result.scalar_one_or_none()
    if target is None:
        raise ValueError(f"No agent named {to_agent_name!r} in collective {collective_id}")

    msg = Message(
        collective_id=collective_id,
        from_agent_id=from_agent_id,
        to_agent_id=target.id,
        content=content,
    )
    session.add(msg)
    await session.flush()

    await emit_notify(target.id, session)
    await session.execute(
        text("SELECT pg_notify('pigents_mirror', :mid)"),
        {"mid": str(msg.id)},
    )
    logger.debug(
        "send_message: from=%s to=%s (%s) msg=%s",
        from_agent_id, to_agent_name, target.id, msg.id,
    )
    return msg


async def broadcast_message(
    from_agent_id: uuid.UUID,
    collective_id: uuid.UUID,
    content: Any,
    session: AsyncSession,
) -> list[Message]:
    """Write one message per agent in the collective and NOTIFY each (MSG-02).

    The sender is excluded from recipients. Offline agents receive the row and
    will process it on their next heartbeat cycle.
    The caller is responsible for committing the session.
    """
    result = await session.execute(
        select(Agent).where(
            Agent.collective_id == collective_id,
            Agent.id != from_agent_id,
        )
    )
    recipients = result.scalars().all()

    messages: list[Message] = []
    for agent in recipients:
        msg = Message(
            collective_id=collective_id,
            from_agent_id=from_agent_id,
            to_agent_id=agent.id,
            content=content,
        )
        session.add(msg)
        messages.append(msg)

    await session.flush()

    for agent in recipients:
        await emit_notify(agent.id, session)

    for msg in messages:
        await session.execute(
            text("SELECT pg_notify('pigents_mirror', :mid)"),
            {"mid": str(msg.id)},
        )

    logger.debug(
        "broadcast_message: from=%s to %d recipients in collective %s",
        from_agent_id, len(messages), collective_id,
    )
    return messages


_HISTORY_LIMIT = 10   # max prior messages included as conversation context
_HISTORY_MAX_CHARS = 500  # per-message truncation limit


async def _fetch_conversation_history(
    platform: str,
    platform_chat_id: str,
    collective_id: uuid.UUID,
    current_msg_id: uuid.UUID,
    session: AsyncSession,
    agent_id: uuid.UUID,
) -> list[dict[str, str]]:
    """Return recent messages for the same platform conversation, oldest-first.

    Each entry is {"role": "human"|"assistant", "text": str}.
    The current message is excluded so it appears only as the live prompt.
    Scoped to *agent_id* (T-C03): in broadcast/shared channels every recipient
    agent gets its own inbound row and all agents' outbound rows share the
    chat_id — without this filter an agent's history would contain duplicated
    human lines and other agents' replies labeled as its own.
    """
    result = await session.execute(
        select(Message)
        .where(
            Message.platform == platform,
            Message.platform_chat_id == platform_chat_id,
            Message.collective_id == collective_id,
            Message.id != current_msg_id,
            (Message.to_agent_id == agent_id) | (Message.from_agent_id == agent_id),
        )
        .order_by(Message.created_at.desc())
        .limit(_HISTORY_LIMIT)
    )
    rows = list(result.scalars().all())
    rows.reverse()  # oldest first

    history: list[dict[str, str]] = []
    for m in rows:
        content = m.content
        text: str = (
            content.get("text") or str(content)
            if isinstance(content, dict)
            else str(content)
        )
        if len(text) > _HISTORY_MAX_CHARS:
            text = text[: _HISTORY_MAX_CHARS - 3] + "..."
        role = "human" if m.direction == "inbound" else "assistant"
        history.append({"role": role, "text": text})

    return history


async def process_incoming_messages(
    agent_id: uuid.UUID,
    collective_id: uuid.UUID,
    session: AsyncSession,
) -> int:
    """Fetch unread inbound messages for *agent_id*, create a pending task per message, mark read.

    For messages that originated from a human on a bot platform, embeds platform metadata
    and recent conversation history in the task payload so the graph can include prior
    context in the LLM prompt.

    Returns the number of messages enqueued as tasks. Commits the session.
    """
    result = await session.execute(
        select(Message)
        .where(
            Message.to_agent_id == agent_id,
            Message.direction == "inbound",
            Message.read_at.is_(None),
        )
        .order_by(Message.created_at)
    )
    messages = list(result.scalars().all())

    if not messages:
        return 0

    now = datetime.now(UTC)
    for msg in messages:
        content = msg.content
        description = (
            content.get("text") or content.get("description") or str(content)
            if isinstance(content, dict)
            else str(content)
        )
        payload: dict[str, Any] = {
            "type": "message",
            "message_id": str(msg.id),
            "from_agent_id": str(msg.from_agent_id) if msg.from_agent_id else None,
            "description": description,
            "content": content,
        }
        # Embed platform metadata and conversation history for human-origin messages.
        if msg.source == "human" and msg.platform:
            payload["platform"] = msg.platform
            payload["platform_chat_id"] = msg.platform_chat_id
            payload["platform_thread_id"] = msg.platform_thread_id

            history = await _fetch_conversation_history(
                platform=msg.platform,
                platform_chat_id=msg.platform_chat_id or "",
                collective_id=collective_id,
                current_msg_id=msg.id,
                session=session,
                agent_id=agent_id,
            )
            if history:
                payload["conversation_history"] = history

        task = Task(
            collective_id=collective_id,
            assigned_agent_id=agent_id,
            created_by_agent_id=msg.from_agent_id,
            payload=payload,
            status="pending",
        )
        session.add(task)
        msg.read_at = now

    await session.commit()
    logger.debug("Enqueued %d message(s) as tasks for agent %s", len(messages), agent_id)
    return len(messages)
