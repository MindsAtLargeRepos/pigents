# POC → Production Rewrite Plan

Pigents is being rewritten from a personal POC into publicly releasable,
self-hostable software. This document is the **authoritative phase tracker**:
before starting work, find the first phase below whose status is not ✅ and
whose dependencies are all ✅ — that is the next phase.

The goal: a stranger with moderate technical skill clones the repo, runs one
script (`./quickstart.sh`), and has a working instance.

> The original full execution brief lives outside the repo (it references the
> pre-rewrite secrets that CI now rejects): the author keeps it at
> `~/.claude/plans/pigent-is-currently-a-sharded-puddle.md`. Everything an
> implementer needs is summarized here.

---

## Phase status

| Phase | Scope | Depends on | Status | Commit |
|---|---|---|---|---|
| 0 — Clean break & hygiene | Fresh history, delete list, LICENSE, sanitized CLAUDE.md, personas moved to `personas/` | — | ✅ done | `7228a65` |
| 1 — Foundation | `settings.py` (env-first), `cli.py`, `logging.py`, model fixes, **migration squash → 0001**, fail-closed `encryption.py` (`enc:v1:`), name-based agent self-registration, pyproject rewrite | 0 | ✅ done | `3551899` |
| 2 — Security core | Dashboard auth/CSRF/rate-limit rewrite (bcrypt, itsdangerous sessions, session epoch, fail-closed startup); skill sandbox (stdin protocol, host-call API + allowlist, rlimits, AST manifest discovery, env scrub); built-in skills rewritten; `identity set`; NOTIFY DSN unification | 1 | ✅ done | `535b2b2` |
| 3 — Reliability core | See checklist below | 1 (∥ with 2) | ✅ done | `63b90a2` |
| 4 — Dashboard decomposition | Split `dashboard/app.py` (~monolith) into `routers/` + `deps.py` + app factory; `sse.py` shared LISTEN broadcaster (R4); htmx 2.0.x upgrade + template audit; `/healthz` | 2 & 3 | ✅ done | `79d64a0` |
| 5 — Packaging & deployment | Dockerfile (non-root, pinned, py3.12), `docker-compose.yml` + profiles + `quickstart.sh` + `.env.example`, systemd units, `deploy/k8s/` kustomize, Caddyfile | 1 (∥ with 4) | ✅ done | `6fea0b3` |
| 6 — Tests & CI | `tests/unit/` (zero-infra) vs `tests/integration/` split + feature-wise renames, integration conftest on `PIGENTS_TEST_DATABASE_URL`, `ci.yml` (ruff full + mypy + unit matrix + integration w/ pg service + docker build + secret-grep gate), `release.yml` (multi-arch GHCR), dependabot | incremental after 1; gates release | ✅ done | `92e8b0a` |
| **7 — Docs & release** | Doc set below, README, CHANGELOG `0.2.0`, first GHCR release, author redeploys POC cluster from public artifacts | 5 | ✅ done | `85d8f24` |

Critical path: 0 → 1 → 2 → 4 → 7. Parallel allowed: 2∥3, 4∥5, 6 overlaps everything post-1.

**When a phase lands:** update its row (status + commit hash), check off the
items below, and keep the repo green — every phase must leave the suite
passing and the app bootable.

---

## Phase 7 — Docs & release (✅ done, `85d8f24` + fixes `771d607`) — checklist

- [x] **README.md** rewritten: quickstart (`./quickstart.sh` + profiles),
      architecture diagram, doc index, CLI overview — all stale POC content
      (onboard.sh, agent.toml, group keys, `scripts/`) removed.
- [x] **docs/architecture.md** rewritten to match the shipped code: process
      types, heartbeat/worker split, task lifecycle + recovery, execution
      graph, NOTIFY channel map, schema map, deployment shapes.
- [x] **docs/configuration.md**: full `PIGENTS_*` table, `pigents init`,
      seed-default vs DB-row precedence.
- [x] **docs/deployment.md**: compose (primary), systemd, k8s kustomize,
      TLS, RPi sizing, upgrades.
- [x] **docs/gateways.md**: identities (`pigents identity set`), Slack
      Socket-Mode app setup, Telegram/BotFather, mirror channel,
      troubleshooting.
- [x] **docs/skills.md**: MANIFEST + AST discovery, sandbox limits, stdin
      protocol, host-call API v1, enablement model, worked example.
- [x] **docs/security.md**: threat model, fail-closed posture, secrets at
      rest, dashboard auth, sandbox non-goals, provision-role.
- [x] **docs/development.md** + **CONTRIBUTING.md** + **SECURITY.md**
      (private vulnerability reporting) + **CHANGELOG.md** (`0.2.0`).
- [x] **First public release** (2026-07-05): public repo
      `MindsAtLargeRepos/pigents` created with a fresh single-commit history
      (the private dev repo's history predates the secret hygiene and stays
      private); tag `v0.2.0` → release.yml published the multi-arch image to
      GHCR; verified anonymously pullable.
- [x] **Acceptance — POC cluster redeployed from public artifacts**: fresh
      clone of the public repo → `poc-cluster` kustomize overlay (persona
      trio + NodePort 30800 + Ollama DaemonSet) against a fresh DB (old POC
      data preserved in schema `poc` on the same database). Verified: migrate
      Job, login gate (anonymous 303 / wrong 401 / correct 200), 3 agents
      online, chat round-trip through local qwen2.5 inference, 3 Slack bots
      reconnected (identities re-encrypted under a new master key).
      **Two bugs found and fixed** (`771d607`): Kubernetes service links
      clobbered `PIGENTS_DASHBOARD_PORT` (now `enableServiceLinks: false`
      everywhere), and the example overlay dropped extra agents into the
      `default` namespace (missing `namespace:`).

## Phase 6 — Tests & CI (✅ done, `92e8b0a`) — checklist

- [x] **Unit/integration split**: `tests/unit/` (34 modules, zero infra —
      passes with Postgres stopped, 323 tests in ~7 s) vs `tests/integration/`
      (29 modules). All DB fixtures moved to `tests/integration/conftest.py`
      (keyed on `PIGENTS_TEST_DATABASE_URL`, compose default fallback); the
      top-level `tests/conftest.py` keeps only the `PIGENTS_ENV_FILE` guard.
- [x] **Feature-wise renames** — phase-numbered files renamed:
      `test_p2_multi_agent`→`test_multi_agent`, `test_p7_04_scheduler`→
      `test_scheduler`, `test_p7_05_durability`→`test_task_durability`,
      `test_p7_06_integration`→`test_core_flows`, `test_p7_timeout`→
      `test_task_timeout`, `test_p7_ollama_health`→`test_ollama_health`,
      `test_p7_dashboard_health`→`test_dashboard_agent_health`,
      `test_p9_identities`→`test_bot_identities`, `test_p9_dashboard_bot_identity`→
      `test_dashboard_bot_identity`, `test_p10_*`→`test_dashboard_*`,
      `test_p12_07_response_time`→`test_response_time`, `test_d04_db_pass`→
      `test_checkout_index`, `test_phase4_decomposition`→`test_dashboard_decomposition`.
- [x] **Compat-alias block removed** from `dashboard/app.py` (Phase 4 left it
      for the pre-Phase-6 tests): tests now import `helpers`/`ollama_probe`/
      `routers.overview`/`deps` directly.
- [x] **Repo-wide lint/type gates now clean**: `ruff check pigents/ tests/`
      (165 pre-existing violations fixed; tests exempt E501 only) and
      `mypy pigents/` strict (63 pre-existing errors fixed — typed generics,
      `NoReturn` on `_fail`, cloud-client `None` guard in `execute_cloud`,
      `types-croniter` stubs; env-driven Settings constructors use the
      established `# type: ignore[call-arg]` idiom).
- [x] **De-flaked `test_agent_startup_requeues_orphaned_task`**: the old poll
      could never observe the transient `pending` when the requeued task was
      re-claimed and held `in_progress` by a slow inference. Recovery is now
      proven by `status != 'in_progress'` **or** `attempts` rising (checkout
      only claims pending tasks), which is race-free. Load-sensitive timeouts
      (first-heartbeat 30→90 s, inference-completion 30→120 s) recalibrated
      for full-suite load on RPi-class hardware.
- [x] **`ollama` pytest marker** on the three tests asserting successful local
      inference (delegation + completion in `test_multi_agent`); CI deselects
      with `-m "not ollama"`, local runs still cover them.
- [x] **`ci.yml`** (replaces the F-rules-only `lint.yml`): ruff full, mypy
      strict, secret/hardcoded-host grep gate, unit matrix (py3.12 + 3.13,
      no services), integration vs `postgres:17-alpine` service, amd64 docker
      build with GHA layer cache.
- [x] **`release.yml`**: on `v*` tags — QEMU + buildx multi-arch
      (amd64 + arm64) build pushed to GHCR via `docker/metadata-action` semver
      tags + `latest`.
- [x] **`dependabot.yml`**: weekly `uv` (grouped), `github-actions`, `docker`.

## Phase 5 — Packaging & deployment (✅ done, `6fea0b3`) — checklist

- [x] **Dockerfile rewrite**: non-root user `pigents` (uid 1000), pinned uv
      (0.11) on `python:3.12-slim-bookworm`, `pigents` CLI as entrypoint,
      personas/skills bundled. The legacy `scripts/onboard_docker/` entrypoint
      (agent.toml + group-key registration — both deleted concepts) and all of
      `scripts/` removed; multi-arch-ready (plain `docker build` works on arm64).
- [x] **`docker-compose.yml`** (project name `pigents`): postgres 17-alpine
      (named volume, healthcheck) → `migrate` one-shot (`db upgrade` + persona
      seed) → dashboard (`8800:8000`, `/healthz` healthcheck) + agent `alice`.
      Profiles: `trio` (dennis/mac/charlie), `ollama` (0.31.1 + model volume,
      agents default to `http://ollama:11434`), `slack`/`telegram` gateways,
      `tls` (Caddy 2.11.4 + `deploy/caddy/Caddyfile`).
- [x] **`quickstart.sh`**: pull-or-build the pinned image → `pigents init`
      (interactive admin password, or `PIGENTS_INIT_ADMIN_PASSWORD` for CI) →
      `up -d` → wait for dashboard health. `.env.example` documents the full
      env-var table.
- [x] **Bug found by the e2e gate — compose env-file interpolation ate the
      bcrypt hash**: `$2b$12$<salt+hash>` in `.env` had the salt+hash swallowed
      as a `$VARIABLE`, silently breaking admin login. `pigents init` now
      single-quotes the hash (dotenv readers strip the quotes); tests in
      `tests/test_cli_init.py`.
- [x] **Test-suite isolation from deployment artifacts**: new `PIGENTS_ENV_FILE`
      override (empty disables `.env` loading) + conftest guard, so a
      quickstart-generated `.env` in the repo root no longer fails ~150 tests;
      `docker-compose.test.yml` got project name `pigents-test` so it stops
      silently *replacing* the app stack's postgres (same default project name).
- [x] **`deploy/systemd/`**: `pigents-dashboard.service`, `pigents-agent@.service`
      (instance = agent name), `pigents-gateway@.service` (instance = platform);
      `EnvironmentFile=/etc/pigents/.env`, `DynamicUser=yes`,
      `ProtectSystem=strict`, install steps in the unit headers.
- [x] **`deploy/k8s/`** kustomize: base (namespace, migrate Job, dashboard
      Deployment+Service+example Ingress, agent `alice`, gateways at
      `replicas: 0` until identities exist) — all pods `runAsNonRoot` uid 1000,
      `readOnlyRootFilesystem` + emptyDir `/tmp`, caps dropped, secrets via
      `pigents-env` Secret (`--from-env-file`); `overlays/example` (rename
      patch alice→dennis + mac/charlie); `examples/ollama-daemonset.yaml`.
- [x] **E2E acceptance run**: clean `./quickstart.sh` → dashboard on :8800,
      login enforced (anonymous 303, wrong password 401, correct → session →
      200), alice self-registered `online`, 9 persona files seeded;
      `docker compose down && up -d` → data survives, alice back online.
      Full suite green (565 passed) with the generated `.env` present.

## Phase 4 — Dashboard decomposition (✅ done, `79d64a0`) — checklist

- [x] **Split `dashboard/app.py`** (1805 lines → 158): `routers/` with one
      module per page/feature (session, overview, agents, chat, tasks, audit,
      messages, schedules, system); `deps.py` (shared `state` object +
      settings/auth/template wiring); `middleware.py` (CSRF + login gate);
      `helpers.py`; `ollama_probe.py`. `app.py` keeps `create_app()`, lifespan,
      `main()`, and a labeled compat-alias block the pre-Phase-6 tests use.
- [x] **R4 — `sse.py` shared LISTEN broadcaster**: all chat SSE streams share
      one `pigents_outbound_dashboard` LISTEN connection (asyncpg-listen
      handles reconnects); each stream re-checks the DB on its 15 s keepalive
      tick, bounding the cost of a NOTIFY lost mid-reconnect.
- [x] **htmx 1.9.12 → 2.0.8** (vendored); template/JS audit confirmed no
      removed-in-2.x features in use (no `hx-sse`/`hx-ws`/`hx-on` legacy
      syntax; `hx-delete` sends no body params).
- [x] **`/healthz`**: unauthenticated probe (auth-gate exempt), 200 with a
      2 s-bounded `SELECT 1`, 503 fail-closed otherwise.
- [x] mypy strict clean for `pigents/dashboard` (38 inherited errors fixed);
      tests for healthz/broadcaster/factory; suite green (known pre-existing
      full-suite flake: `test_agent_startup_requeues_orphaned_task`, fails
      under load on HEAD too — Phase 6 material).

## Phase 3 — Reliability core (✅ done, `63b90a2`) — checklist

Fixes R2/R3/R5–R8 from the reliability audit:

- [x] **R5 — heartbeat/worker split** (`pigents/agent/core.py`): heartbeat loop
      always runs on interval (status upsert, Ollama health, stale-task
      requeue, scheduler tick); task execution moves to `asyncio.create_task`
      behind `asyncio.Semaphore(1)` — still one task at a time, but a slow
      inference never stalls heartbeat/health/schedules. Status `busy` while
      working.
- [x] **R6 — signal handling**: replace deprecated `asyncio.get_event_loop` +
      `signal.signal` with `get_running_loop().add_signal_handler(...)` inside
      `run()`; shutdown cancels the worker, requeues the in-flight task, sets
      status `offline`.
- [x] **R2 — scheduler tz + misfire** (`pigents/tasks/scheduler.py`): all
      datetimes `datetime.now(UTC)` on TIMESTAMPTZ (ruff `DTZ` enforces); per
      due schedule fire **one** task and log
      `"fired 1, collapsed N missed occurrences"` (misfire policy: collapse).
- [x] **R3 — cloud client** (`pigents/llm/cloud.py`): text =
      `"".join(b.text for b in message.content if b.type == "text")` + explicit
      empty-response error; classify by typed SDK exceptions
      (`anthropic.NotFoundError`, `RateLimitError`, `APIStatusError`,
      `APIConnectionError`; OpenAI equivalents) — no substring matching on
      error strings (also fixes `_is_model_not_found` in core.py).
- [x] **R8 — gateway unification** (`pigents/messaging/__main__.py`):
      `pigents gateway --platform slack|telegram` is the only entrypoint;
      unified no-identity behavior — warn + re-poll `agent_bot_identities`
      every 60 s (never exit, never idle silently).
- [x] **R7 — token estimation + instruction cache**: new `pigents/llm/tokens.py`
      centralizing `estimate_tokens(text, model)` (chars/4 with per-model
      divisors — documented estimate, no tokenizer dep); instruction cache →
      60 s TTL (monotonic clock) so dashboard edits propagate.
- [x] Tests for each fix; suite green.

---

## Locked decisions (do not reopen)

- **Architecture identity kept**: Postgres-only coordination (SKIP LOCKED +
  LISTEN/NOTIFY), one agent per process, Python-only, lightweight-first
  (RPi4 + Ollama), local-first LLM with optional cloud escalation. No
  Redis/Celery/brokers/microservices.
- **Clean break**: squashed migrations, fresh git history for the public repo,
  renames allowed. License **MIT**. Repo/package/image name `pigents`.
- **Primary install path**: Docker Compose one-liner; systemd and K8s kustomize
  (no Helm) as documented secondary paths.
- **Dashboard stays** FastAPI + Jinja2 + htmx (2.0.x) — no SPA rewrite.
- **Config**: pydantic-settings, env-first (`PIGENTS_*`), optional `.env`;
  per-agent env values are seed defaults, the DB row (dashboard-editable) wins
  thereafter.
- **Fail closed everywhere**: dashboard refuses to start unconfigured; secrets
  are Fernet `enc:v1:` only, no plaintext fallback; secrets never on argv.
- Python ≥3.12; default local model `qwen2.5:1.5b`; default cloud model
  `claude-sonnet-4-6`; Postgres floor 15 (ship 17).

## Phase 7 documentation set (for reference)

`README.md` (quickstart + architecture diagram), `docs/architecture.md`
(rewritten to match code), `docs/configuration.md` (env table + `pigents init`),
`docs/deployment.md` (compose/systemd/k8s + RPi sizing), `docs/gateways.md`,
`docs/skills.md` (MANIFEST + stdin/host-call contract), `docs/security.md`
(threat model, sandbox non-goals), `docs/development.md`, plus
CONTRIBUTING/SECURITY/CHANGELOG.

## Verification gates

- **Per phase**: `ruff check` + `mypy pigents/` clean on touched files,
  `pytest tests/` green against `docker compose -f docker-compose.test.yml up -d`.
- **End-to-end acceptance (Phase 5+)**: on a clean machine — clone →
  `./quickstart.sh` → dashboard on :8800 with enforced login → agent online →
  chat reply. Then `docker compose down && up` → agents recover, orphans requeue.
- **Security spot-checks**: secret-grep gate empty; dashboard refuses to start
  without `PIGENTS_SESSION_SECRET`; saving a token without `PIGENTS_MASTER_KEY`
  → 400; skills can't see env/DSN; CPU-hog skill killed at 30 s.
