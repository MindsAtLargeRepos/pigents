from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    pass


# ---------------------------------------------------------------------------
# collectives
# ---------------------------------------------------------------------------

class Collective(Base):
    __tablename__ = "collectives"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(Text, unique=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    agents: Mapped[list[Agent]] = relationship("Agent", back_populates="collective")


# ---------------------------------------------------------------------------
# agents
# ---------------------------------------------------------------------------

AGENT_STATUS = ("online", "offline", "idle", "busy")


class Agent(Base):
    __tablename__ = "agents"
    __table_args__ = (
        CheckConstraint(f"status IN {AGENT_STATUS}", name="agents_status_check"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    collective_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("collectives.id", ondelete="CASCADE"), nullable=False
    )
    name: Mapped[str] = mapped_column(Text, unique=True, nullable=False)
    role: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default="offline")
    heartbeat_interval: Mapped[int] = mapped_column(Integer, nullable=False, server_default="60")
    cloud_provider: Mapped[str | None] = mapped_column(Text)
    cloud_model: Mapped[str | None] = mapped_column(Text)
    cloud_api_key_encrypted: Mapped[str | None] = mapped_column(Text)
    enabled_skills: Mapped[list[str]] = mapped_column(
        ARRAY(Text), nullable=False, server_default="{}"
    )
    pg_role: Mapped[str | None] = mapped_column(Text)
    local_model: Mapped[str | None] = mapped_column(String(128))
    local_context_budget: Mapped[int | None] = mapped_column(Integer)
    local_max_tokens: Mapped[int | None] = mapped_column(Integer)
    ollama_host: Mapped[str | None] = mapped_column(Text)
    last_heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    collective: Mapped[Collective] = relationship("Collective", back_populates="agents")
    tasks: Mapped[list[Task]] = relationship(
        "Task", foreign_keys="Task.assigned_agent_id", back_populates="assigned_agent"
    )
    heartbeats: Mapped[list[HeartbeatLog]] = relationship("HeartbeatLog", back_populates="agent")
    audit_entries: Mapped[list[AuditLog]] = relationship("AuditLog", back_populates="agent")
    bot_identities: Mapped[list[AgentBotIdentity]] = relationship(
        "AgentBotIdentity", back_populates="agent", cascade="all, delete-orphan"
    )
    instruction_files: Mapped[list[AgentInstructionFile]] = relationship(
        "AgentInstructionFile", back_populates="agent", cascade="all, delete-orphan"
    )


# ---------------------------------------------------------------------------
# agent_memory
# ---------------------------------------------------------------------------

class AgentMemory(Base):
    __tablename__ = "agent_memory"
    __table_args__ = (
        UniqueConstraint("agent_id", "key", name="agent_memory_agent_key_unique"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    agent_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("agents.id", ondelete="CASCADE")
    )
    collective_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("collectives.id", ondelete="CASCADE"), nullable=False
    )
    # "private" = agent-only, "collective" = shared with all agents in collective
    namespace: Mapped[str] = mapped_column(Text, nullable=False, server_default="private")
    key: Mapped[str] = mapped_column(Text, nullable=False)
    value: Mapped[Any] = mapped_column(JSONB, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


# ---------------------------------------------------------------------------
# tasks
# ---------------------------------------------------------------------------

TASK_STATUS = ("pending", "in_progress", "completed", "failed", "blocked", "cancelled")


class Task(Base):
    __tablename__ = "tasks"
    __table_args__ = (
        CheckConstraint(f"status IN {TASK_STATUS}", name="tasks_status_check"),
        # Hot checkout query: every heartbeat filters on these three (T-D04).
        Index("ix_tasks_checkout", "assigned_agent_id", "status", "scheduled_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    collective_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("collectives.id", ondelete="CASCADE"), nullable=False
    )
    assigned_agent_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("agents.id", ondelete="SET NULL")
    )
    created_by_agent_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("agents.id", ondelete="SET NULL")
    )
    parent_task_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tasks.id", ondelete="SET NULL")
    )
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default="pending")
    payload: Mapped[Any] = mapped_column(JSONB, nullable=False, server_default="{}")
    result: Mapped[Any | None] = mapped_column(JSONB)
    error: Mapped[str | None] = mapped_column(Text)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    max_attempts: Mapped[int] = mapped_column(Integer, nullable=False, server_default="3")
    scheduled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    assigned_agent: Mapped[Agent | None] = relationship(
        "Agent", foreign_keys=[assigned_agent_id], back_populates="tasks"
    )
    subtasks: Mapped[list[Task]] = relationship("Task", foreign_keys=[parent_task_id])


# ---------------------------------------------------------------------------
# app_state  (small global key/value store, e.g. dashboard session epoch)
# ---------------------------------------------------------------------------

class AppState(Base):
    __tablename__ = "app_state"

    key: Mapped[str] = mapped_column(Text, primary_key=True)
    value: Mapped[str] = mapped_column(Text, nullable=False)


# ---------------------------------------------------------------------------
# heartbeat_log
# ---------------------------------------------------------------------------

class HeartbeatLog(Base):
    __tablename__ = "heartbeat_log"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    agent_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("agents.id", ondelete="CASCADE"), nullable=False
    )
    status: Mapped[str] = mapped_column(String(20), nullable=False, server_default="ok")
    tasks_processed: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    recorded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    agent: Mapped[Agent] = relationship("Agent", back_populates="heartbeats")


# ---------------------------------------------------------------------------
# audit_log
# ---------------------------------------------------------------------------

class AuditLog(Base):
    __tablename__ = "audit_log"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    agent_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("agents.id", ondelete="SET NULL")
    )
    event_type: Mapped[str] = mapped_column(Text, nullable=False)
    details: Mapped[Any] = mapped_column(JSONB, nullable=False, server_default="{}")
    recorded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    agent: Mapped[Agent | None] = relationship("Agent", back_populates="audit_entries")


# ---------------------------------------------------------------------------
# stub tables — schema only, populated in later phases
# ---------------------------------------------------------------------------

class Message(Base):
    """Inter-agent and human-facing messages."""

    __tablename__ = "messages"
    __table_args__ = (
        CheckConstraint("source IN ('human', 'agent')", name="messages_source_check"),
        CheckConstraint("direction IN ('inbound', 'outbound')", name="messages_direction_check"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    collective_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("collectives.id", ondelete="CASCADE"), nullable=False
    )
    from_agent_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("agents.id", ondelete="SET NULL")
    )
    to_agent_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("agents.id", ondelete="SET NULL")
    )
    content: Mapped[Any] = mapped_column(JSONB, nullable=False)
    # 'human' for messages from a bot platform; 'agent' for agent-to-agent
    source: Mapped[str] = mapped_column(Text, nullable=False, server_default="agent")
    # 'inbound' = human→agent or agent→agent; 'outbound' = agent→human queued for bot delivery
    direction: Mapped[str] = mapped_column(Text, nullable=False, server_default="inbound")
    # Bot platform metadata (populated for human-origin and outbound messages)
    platform: Mapped[str | None] = mapped_column(Text)
    platform_chat_id: Mapped[str | None] = mapped_column(Text)
    platform_thread_id: Mapped[str | None] = mapped_column(Text)
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class Schedule(Base):
    """Cron-driven recurring task definitions (TSK-08 / TSK-03)."""

    __tablename__ = "schedules"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    collective_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("collectives.id", ondelete="CASCADE"), nullable=False
    )
    assigned_agent_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("agents.id", ondelete="SET NULL"), nullable=True
    )
    name: Mapped[str] = mapped_column(Text, nullable=False)
    cron_expr: Mapped[str] = mapped_column(Text, nullable=False)
    task_payload: Mapped[Any] = mapped_column(JSONB, nullable=False, server_default="{}")
    last_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="true")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class AgentBotIdentity(Base):
    """Per-agent bot credentials for Slack and Telegram (P9-01)."""

    __tablename__ = "agent_bot_identities"
    __table_args__ = (
        UniqueConstraint("agent_id", "platform", name="agent_bot_identities_agent_platform_unique"),
        CheckConstraint(
            "platform IN ('slack', 'telegram')",
            name="agent_bot_identities_platform_check",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    agent_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("agents.id", ondelete="CASCADE"), nullable=False
    )
    platform: Mapped[str] = mapped_column(Text, nullable=False)
    bot_token_encrypted: Mapped[str] = mapped_column(Text, nullable=False)
    app_token_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    display_name: Mapped[str | None] = mapped_column(Text, nullable=True)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="true")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    agent: Mapped[Agent] = relationship("Agent", back_populates="bot_identities")


class Skill(Base):
    """Phase 4: skill registry."""

    __tablename__ = "skills"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(Text, unique=True, nullable=False)
    path: Mapped[str] = mapped_column(Text, nullable=False)
    manifest: Mapped[Any] = mapped_column(JSONB, nullable=False, server_default="{}")
    enabled_by_default: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default="false"
    )
    last_synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


# ---------------------------------------------------------------------------
# agent_instruction_files  (P10-01 — Hermes-style per-agent instruction files)
# ---------------------------------------------------------------------------

class AgentInstructionFile(Base):
    """Markdown instruction files loaded into the agent's system context at runtime."""

    __tablename__ = "agent_instruction_files"
    __table_args__ = (
        UniqueConstraint(
            "agent_id", "filename", name="agent_instruction_files_agent_filename_unique"
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    agent_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("agents.id", ondelete="CASCADE"), nullable=False
    )
    filename: Mapped[str] = mapped_column(String(128), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )

    agent: Mapped[Agent] = relationship("Agent", back_populates="instruction_files")
