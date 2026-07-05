"""Env-first configuration via pydantic-settings.

Every process constructs exactly one settings class for itself. All variables
use the ``PIGENTS_`` prefix and may also be supplied through a ``.env`` file in
the working directory (real environment variables win). Validation failures
abort startup with a readable list of what is missing or invalid.

Precedence contract for per-agent knobs (local_model, budgets, cloud config):
the env values here are *seed defaults* — they populate the agent's row in the
``agents`` table on first registration, and from then on the DB row (editable
from the dashboard) is authoritative.
"""
from __future__ import annotations

import os
from typing import Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


def _env_file_path() -> str | None:
    """``.env`` in the CWD by default; ``PIGENTS_ENV_FILE`` overrides the
    path, and an empty value disables .env loading entirely (used by the
    test suite so a quickstart-generated .env can't leak into it)."""
    return os.environ.get("PIGENTS_ENV_FILE", ".env") or None


_MODEL_CONFIG = SettingsConfigDict(
    env_prefix="PIGENTS_",
    env_file=_env_file_path(),
    env_file_encoding="utf-8",
    extra="ignore",
)


class BaseAppSettings(BaseSettings):
    """Settings shared by every Pigents process."""

    model_config = _MODEL_CONFIG

    database_url: str = Field(
        description="SQLAlchemy async DSN, e.g. postgresql+asyncpg://user:pass@host:5432/pigents",
    )
    master_key: str | None = Field(
        default=None,
        description="Fernet key used to encrypt secrets at rest (from `pigents init`).",
    )
    log_level: str = "INFO"
    skills_dir: str = "skills"

    @field_validator("database_url")
    @classmethod
    def _asyncpg_scheme(cls, v: str) -> str:
        if v.startswith("postgresql://"):
            # Accept the plain scheme and normalise to the asyncpg driver.
            return "postgresql+asyncpg://" + v.removeprefix("postgresql://")
        if not v.startswith("postgresql+asyncpg://"):
            raise ValueError("database_url must be a postgresql+asyncpg:// DSN")
        return v


class AgentSettings(BaseAppSettings):
    """One agent process. `agent_name` is the identity key — the process
    upserts its own row in `agents` by name at startup."""

    agent_name: str = Field(min_length=1)
    agent_role: str = "general"
    heartbeat_interval: int = 60
    ollama_url: str = "http://localhost:11434"
    local_model: str = "qwen2.5:1.5b"
    local_context_budget: int = 1500
    local_max_tokens: int = 256
    task_timeout_seconds: int = 600
    cloud_provider: str = "anthropic"
    cloud_model: str = "claude-sonnet-4-6"
    metrics_port: int = 9100  # 0 disables the Prometheus endpoint
    autopull_model: bool = True

    @field_validator("heartbeat_interval")
    @classmethod
    def _positive_interval(cls, v: int) -> int:
        if v < 1:
            raise ValueError("heartbeat_interval must be >= 1")
        return v


class DashboardSettings(BaseAppSettings):
    """The dashboard process (single instance)."""

    dashboard_host: str = "0.0.0.0"
    dashboard_port: int = 8000
    session_secret: str = Field(min_length=32)
    admin_password_hash: str | None = None
    insecure_no_auth: bool = False
    cookie_secure: bool = False
    session_max_age: int = 604800  # 7 days

    @field_validator("insecure_no_auth")
    @classmethod
    def _auth_required(cls, v: bool, info) -> bool:  # type: ignore[no-untyped-def]
        # Fail closed: either a bcrypt admin hash is configured or the operator
        # explicitly opted out of auth. Never silently open.
        if not v and not info.data.get("admin_password_hash"):
            raise ValueError(
                "PIGENTS_ADMIN_PASSWORD_HASH is required (generate one with "
                "`pigents hash-password`), or set PIGENTS_INSECURE_NO_AUTH=true "
                "to run without authentication (development only)."
            )
        return v


class GatewaySettings(BaseAppSettings):
    """A Slack or Telegram gateway process."""

    gateway_platform: Literal["slack", "telegram"]
