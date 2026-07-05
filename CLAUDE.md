# Pigents — Claude Code Instructions

Pigents is a Postgres-coordinated multi-agent LLM harness (one agent per process,
local-first inference via Ollama with optional cloud escalation). See
`docs/architecture.md` for design intent.

## Active plan

The repo is mid-rewrite (POC → public release). **`docs/rewrite-plan.md` is
the authoritative phase tracker** — read its status table first to see which
phase is next, and update the table when a phase lands.

## Commands

- Install deps: `uv sync`
- Lint: `ruff check pigents/ tests/`
- Type-check: `mypy pigents/`
- Tests: `pytest tests/unit` needs no infrastructure (no Postgres/Ollama);
  `pytest tests/integration` needs Postgres — start it with
  `docker compose -f docker-compose.test.yml up -d` (override the DSN with
  `PIGENTS_TEST_DATABASE_URL` if not using the compose DB). Tests marked
  `ollama` also need a local Ollama with `tinyllama`; CI runs `-m "not ollama"`.

## Conventions

- Python ≥3.12, async-first (SQLAlchemy async + asyncpg). No Redis/brokers —
  coordination is Postgres-only (`FOR UPDATE SKIP LOCKED` + LISTEN/NOTIFY).
- All configuration is env-first via `pigents/settings.py` (`PIGENTS_*` vars);
  never hardcode hosts, credentials, or IPs — CI greps for and rejects them.
- Secrets at rest are Fernet-encrypted with `PIGENTS_MASTER_KEY` (`enc:v1:`
  prefix). Never add a plaintext fallback.
- Every schema change is an Alembic migration under
  `pigents/db/migrations/versions/`.
- Every behavior change lands with tests. Do not commit a failing suite.
