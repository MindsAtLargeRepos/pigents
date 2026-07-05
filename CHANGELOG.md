# Changelog

All notable changes to Pigents are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/); versions follow
[Semantic Versioning](https://semver.org/) (0.x — minor bumps may break).

## [0.2.0] — 2026-07-05

First public release. Pigents 0.2.0 is a ground-up rewrite of a personal
proof of concept into self-hostable software; there is no upgrade path from
the 0.1 POC (fresh install required).

### Added

- **One-command install**: `./quickstart.sh` — generates secrets, starts
  Docker Compose (Postgres 17 → migrations → dashboard + agent), waits for
  health. Optional profiles: `ollama`, `trio` (dennis/mac/charlie personas),
  `slack`, `telegram`, `tls` (Caddy).
- **`pigents` CLI** as the single entrypoint: `init`, `hash-password`,
  `db upgrade`, `seed`, `agent`, `dashboard`, `gateway`, `identity set`,
  `provision-role`. Secrets are never accepted on argv.
- **Dashboard security**: bcrypt admin login, signed sessions with a
  DB-persisted epoch (`logout-all` invalidates everything), login rate
  limiting, CSRF middleware, fail-closed startup, unauthenticated
  `/healthz`.
- **Skill sandbox**: skills run in a locked-down subprocess (rlimits, 30 s
  kill, scrubbed env, stdin protocol — nothing on argv) with an allowlisted,
  agent-scoped host-call API (`memory.get`/`memory.set`/`message.send`);
  AST-based discovery never executes skill code.
- **Per-agent least privilege**: `pigents provision-role` creates a scoped
  Postgres role per agent.
- **Prometheus metrics** endpoint per agent (`PIGENTS_METRICS_PORT`).
- **Deployment artifacts**: hardened systemd units (`DynamicUser`,
  `ProtectSystem=strict`), Kubernetes kustomize base + example overlay
  (non-root, read-only rootfs), Caddy TLS profile, `.env.example`.
- **CI/CD**: ruff + strict mypy + secret-grep gate + unit matrix
  (py3.12/3.13) + integration suite vs Postgres + Docker build; tagged
  releases publish a multi-arch (amd64 + arm64) image to GHCR; Dependabot.
- **Documentation set**: architecture, configuration, deployment, gateways,
  skills, security (threat model), development, contributing.

### Changed

- **Configuration is env-first** (`PIGENTS_*` via pydantic-settings,
  optional `.env`), replacing `agent.toml`. Per-agent env values seed the DB
  row; the dashboard-editable row wins thereafter.
- **Agent onboarding**: agents self-register by name at startup —
  the group-key ceremony, onboarding scripts, and per-device UUIDs are gone.
- **Heartbeat/worker split**: task execution moved off the heartbeat loop,
  so a slow inference no longer stalls health reporting, stale-task
  requeue, or schedules. Graceful shutdown requeues the in-flight task.
- **Scheduler**: all timestamps UTC on `TIMESTAMPTZ`; missed cron
  occurrences collapse into a single fire with a log of how many were
  skipped.
- **Cloud client**: errors classified by typed SDK exceptions (not string
  matching); multi-block responses joined correctly; empty responses are
  explicit errors.
- **Gateways unified**: `pigents gateway --platform slack|telegram` is the
  only entrypoint; a gateway with no configured identities warns and
  re-polls every 60 s instead of exiting or idling silently.
- **Dashboard decomposed** from a single module into per-page routers, with
  one shared SSE LISTEN broadcaster; htmx upgraded to 2.x.
- **Migrations squashed** to a single `0001` baseline for the public
  release.
- Test suite split into zero-infrastructure `tests/unit/` and
  Postgres-backed `tests/integration/`.

### Security

- Secrets at rest are Fernet-encrypted with `PIGENTS_MASTER_KEY` under an
  `enc:v1:` prefix, with **no plaintext fallback** anywhere.
- The dashboard refuses to start unconfigured (no default password, no
  silent open door).
- Repository history for the public release contains no credentials; CI
  greps for and rejects hardcoded hosts/secrets.

## [0.1.0] — unreleased

Internal proof of concept on a 3-node Raspberry Pi 4 K3S cluster. Never
published.

[0.2.0]: https://github.com/MindsAtLargeRepos/pigents/releases/tag/v0.2.0
