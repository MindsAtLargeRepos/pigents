# Pigents: System Architecture

## Overview

Pigents is a multi-agent LLM system with one deliberate constraint at its
core: **Postgres is the only coordination layer**. Agents, the dashboard, and
the chat gateways are independent processes that never talk to each other
directly — they share state through the database and wake each other with
`LISTEN/NOTIFY`. There is no message broker, no Redis, no service mesh.

This buys three things:

1. **Durability** — every task, message, memory, and audit record lives in
   Postgres. A crashed or unplugged node loses nothing; its in-flight task is
   detected as orphaned and requeued.
2. **Simplicity** — one stateful dependency. Backup/restore is `pg_dump`.
3. **Low footprint** — the whole stack (agent + local model) fits on a
   Raspberry Pi 4.

Inference is **local-first**: each agent talks to an Ollama instance and only
escalates a task to a cloud model (Anthropic or OpenAI) when the local model
itself decides the task needs it. Every escalation decision is audited.

## Process types

One container image / one installed package provides every process type,
selected by the `pigents` CLI subcommand:

| Process | Command | Cardinality |
|---|---|---|
| Agent | `pigents agent` | one per agent name |
| Dashboard | `pigents dashboard` | single instance |
| Gateway | `pigents gateway --platform slack\|telegram` | one per platform |
| Migrations | `pigents db upgrade` | one-shot |
| Seeding | `pigents seed` | one-shot, idempotent |

All processes read the same env-first configuration (`PIGENTS_*` variables,
optional `.env` file — see [configuration.md](configuration.md)) and connect
to the same database.

## The agent process

### Identity and registration

`PIGENTS_AGENT_NAME` is the identity key. On startup the agent **upserts its
own row** in the `agents` table by name — there is no onboarding ceremony, no
shared group key, no pre-registration. Env-provided knobs (local model,
context budget, cloud provider/model) are *seed defaults*: they populate the
row on first registration, and from then on the DB row — editable from the
dashboard — is authoritative.

### Heartbeat / worker split

The agent runs two concerns on independent schedules so a slow inference can
never make the agent look dead:

- **Heartbeat loop** (every `PIGENTS_HEARTBEAT_INTERVAL`, default 60 s, or
  instantly when its NOTIFY channel fires): upserts status (`online` /
  `busy` / `offline`), probes Ollama health, requeues stale and timed-out
  tasks, processes incoming messages, and ticks the scheduler.
- **Worker**: task execution runs in a background asyncio task behind a
  1-permit semaphore — one task at a time, but off the heartbeat path.

Each agent holds one dedicated `LISTEN` connection (via `asyncpg-listen`,
separate from the SQLAlchemy pool) on its private channel
`pigents_agent_{agent_id}`. Task assignment, delegation, and inbound messages
all `pg_notify` that channel, so wake latency is milliseconds instead of a
heartbeat interval. If a NOTIFY is lost (agent offline, connection blip), the
next heartbeat poll picks the work up anyway — NOTIFY is an optimization,
never the source of truth.

### Task lifecycle

```
 pending ──checkout──▶ in_progress ──▶ completed
    ▲   FOR UPDATE          │
    │   SKIP LOCKED         ├──▶ failed          (execution error)
    │                       │
    └── requeued ◀──────────┘   (orphan detection, timeout recovery,
                                 graceful-shutdown requeue)
```

Checkout is a single `SELECT ... FOR UPDATE SKIP LOCKED` transaction — two
agents can never claim the same task, and a busy row never blocks another
agent's scan. Recovery paths:

- **Timeout**: tasks `in_progress` longer than `task_timeout_seconds`
  (default 600 s) are failed and retried with an attempt counter.
- **Orphans**: on startup and on every heartbeat, agents detect tasks held by
  agents whose heartbeat has gone stale and requeue them.
- **Graceful shutdown**: SIGTERM/SIGINT (handled with
  `loop.add_signal_handler`) gives the in-flight task a short grace period,
  then cancels the worker, requeues whatever didn't finish, and sets the
  agent `offline`.

### The execution graph

Each checked-out task runs through a LangGraph state machine
(`pigents/agent/graph.py`):

```
load_context ──▶ escalation_decision ──▶ execute_local ──▶ write_result ──▶ write_audit
     │                    └────────────▶ execute_cloud ──▶      ▲
     │                                        ▲    │            │
     │                                        └────┴─ use_skill (tool loop,
     │                                                 bounded iterations)
     ├──▶ run_memory_extraction ────────────────────────────────┤   (type=memory_extraction)
     └──▶ run_housekeeping ─────────────────────────────────────┘   (type=housekeeping — pure
                                                                     SQL retention cleanup)
```

- **`load_context`** assembles the system prompt from the agent's instruction
  files (persona/behavior/memory, cached with a 60 s TTL so dashboard edits
  propagate) plus formatted rows from `agent_memory`. The system context is
  kept byte-identical across calls so Ollama can reuse its prompt-prefix KV
  cache.
- **`escalation_decision`**: the local model returns a JSON verdict
  (`escalate: true/false` + reason). The decision and reason are always
  written to the audit log.
- **`execute_local` / `execute_cloud`** run the task; either can call skills
  through the tool loop (see [skills.md](skills.md)). Cloud errors are
  classified by typed SDK exceptions — model-not-found, rate-limit,
  connection — never by substring-matching error text.
- **`write_result` / `write_audit`** persist the outcome and an append-only
  audit entry.

Token budgeting uses a centralized character-based estimate
(`pigents/llm/tokens.py`) — a documented approximation, deliberately not a
tokenizer dependency.

### Memory

`agent_memory` is a JSONB key-value store with two namespaces: `private`
(scoped to one agent) and `collective` (shared). Agents read memories into
their prompt context and write them via the `memory_extraction` task type or
skill host calls.

### Scheduler

`schedules` rows hold cron expressions (croniter, all timestamps UTC on
`TIMESTAMPTZ`). The heartbeat tick fires due schedules; if an agent was down
across several occurrences, the misfire policy is **collapse** — fire one
task and log how many occurrences were skipped.

## The dashboard

A FastAPI + Jinja2 + htmx (2.x) application, deliberately not an SPA. One
router module per page (`pigents/dashboard/routers/`): overview, agents,
chat, tasks, schedules, messages, audit, system, session.

- **Auth** (fail-closed): bcrypt admin password, `itsdangerous`-signed
  session cookies, a DB-persisted session *epoch* (`/logout-all` bumps it,
  invalidating every outstanding session), and in-process login rate
  limiting. The process refuses to start without an admin hash unless
  `PIGENTS_INSECURE_NO_AUTH=true` is explicit.
- **CSRF**: mutating requests require a token, enforced in pure-ASGI
  middleware.
- **Chat / SSE**: all chat streams share a single `LISTEN` connection on
  `pigents_outbound_dashboard` (a shared broadcaster with automatic
  reconnect); each stream re-checks the DB on its keepalive tick, bounding
  the cost of any NOTIFY lost mid-reconnect.
- **`/healthz`**: unauthenticated liveness probe — 200 after a time-bounded
  `SELECT 1`, 503 otherwise.

## Gateways (Slack / Telegram)

One gateway process per platform, multiplexing **one bot per agent**: each
agent has its own Slack app (Socket Mode) or Telegram bot, so humans DM
agents directly. Bot tokens live encrypted in `agent_bot_identities`
(written by `pigents identity set`); the gateway needs only the DB DSN and
`PIGENTS_MASTER_KEY` to decrypt them at runtime.

- **Inbound**: the receiving bot already identifies the target agent — the
  message row is written for that agent and its channel is notified.
- **Outbound**: agents write reply rows; a single
  `pigents_outbound_{platform}` listener per gateway delivers them through
  the matching bot and marks them delivered. Undelivered messages survive
  gateway restarts.
- **No identities yet?** The gateway warns and re-polls every 60 s — it never
  exits and never idles silently.

Details and setup: [gateways.md](gateways.md).

## NOTIFY channel map

| Channel | Fired when | Listened by |
|---|---|---|
| `pigents_agent_{agent_id}` | task assigned / message written for that agent | that agent |
| `pigents_outbound_slack` | agent reply queued for Slack | Slack gateway |
| `pigents_outbound_telegram` | agent reply queued for Telegram | Telegram gateway |
| `pigents_outbound_dashboard` | agent reply queued for dashboard chat | dashboard SSE broadcaster |
| `pigents_mirror` | agent-to-agent message (optional Slack mirror) | Slack gateway |

## Database schema map

Schema is managed by Alembic (`pigents/db/migrations/`); the history was
squashed to a single `0001` baseline for the public release.

| Table | Purpose |
|---|---|
| `collectives` | top-level grouping (one per deployment in practice) |
| `agents` | identity, role, status, per-agent config (model, budgets, cloud settings), heartbeat timestamps |
| `agent_instructions` | persona/behavior/memory instruction files, dashboard-editable |
| `agent_memory` | JSONB key-value memory, `private`/`collective` namespaces |
| `agent_bot_identities` | per-agent Slack/Telegram tokens, Fernet-encrypted |
| `tasks` | the shared task board: status, payload, assignment, attempts |
| `messages` | human↔agent and agent↔agent messages with delivery state |
| `schedules` | cron-style recurring task definitions |
| `skills` | skill registry synced from the skills directory |
| `heartbeat_log` | append-only heartbeat records |
| `audit_log` | append-only log of significant events (escalations, results, auth) |
| `app_state` | small runtime state (e.g. dashboard session epoch) |

Append-only tables are pruned by the built-in `housekeeping` task type
(pure SQL, no LLM call) — create one daily schedule for it.

## Secrets

Secrets at rest (cloud API keys, bot tokens) are Fernet-encrypted with
`PIGENTS_MASTER_KEY` and stored with an `enc:v1:` prefix. There is no
plaintext fallback: without the key, writing or reading a secret fails
loudly. Secrets never appear on argv. See [security.md](security.md).

## Deployment shapes

The same processes compose into whatever topology fits:

- **Single box (Compose)** — Postgres, dashboard, agents, Ollama, gateways on
  one host. The quickstart default.
- **Pi cluster (systemd or K8s)** — one agent per node next to a local
  Ollama; Postgres and dashboard on a central node. The reference deployment
  is a 3-node Raspberry Pi 4 K3S cluster.
- **Hybrid** — agents anywhere that can reach Postgres; a hosted Postgres
  works fine (`?ssl=require`).

See [deployment.md](deployment.md).
