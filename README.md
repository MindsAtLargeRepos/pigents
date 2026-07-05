# Pigents

A Postgres-coordinated multi-agent LLM harness. Each agent is one process with
a name, a persona, and a local model; agents share a task board in Postgres,
delegate work to each other, and escalate to a cloud model only when a task
outgrows local inference. Built lightweight-first — the reference deployment
is a Raspberry Pi 4 cluster running Ollama.

- **Postgres is the only coordination layer.** Task checkout uses
  `SELECT ... FOR UPDATE SKIP LOCKED`; agents wake instantly on
  `LISTEN/NOTIFY`. No Redis, no message broker, no microservices.
- **Local-first inference** through Ollama (default model `qwen2.5:1.5b`),
  with per-task escalation to Anthropic or OpenAI models when the local model
  decides a task needs it.
- **A web dashboard** (FastAPI + htmx) for agent health, tasks, chat,
  schedules, messages, and audit logs — with bcrypt login, signed sessions,
  and CSRF protection out of the box.
- **Chat gateways** for Slack and Telegram: each agent gets its own bot
  identity, so you DM agents directly from your phone.
- **Sandboxed skills**: agents call Python skills that run in a locked-down
  subprocess with resource limits and no credentials.

## Quick start

Requires Docker with the Compose v2 plugin. Everything else — Postgres,
migrations, personas, secrets — is handled for you:

```bash
git clone https://github.com/MindsAtLargeRepos/pigents.git
cd pigents
./quickstart.sh
```

The script generates a `.env` with strong random secrets (you choose the
dashboard admin password), starts the stack, and waits for it to become
healthy. Then open **http://localhost:8800** and log in.

By default you get Postgres, the dashboard, and one agent (`alice`). Add local
LLM inference and the bundled persona trio with profiles:

```bash
COMPOSE_PROFILES=ollama,trio ./quickstart.sh
```

- `ollama` — an Ollama sidecar; agents auto-pull their model on first start
- `trio` — three persona agents: **dennis** (coordinator), **mac**, **charlie**
- `slack` / `telegram` — chat gateways (see [docs/gateways.md](docs/gateways.md))
- `tls` — Caddy HTTPS termination (set `PIGENTS_DOMAIN` in `.env`)

Stop with `docker compose down` — all state survives in the `pigents-pgdata`
volume. Prefer systemd or Kubernetes? See
[docs/deployment.md](docs/deployment.md).

## How it works

```
                       ┌─────────────────────────────────────────┐
                       │                Postgres                 │
                       │  tasks · agents · messages · schedules  │
                       │  agent_memory · audit_log · skills      │
                       │                                         │
                       │  FOR UPDATE SKIP LOCKED  (task checkout)│
                       │  LISTEN / NOTIFY         (instant wake) │
                       └───────┬──────────┬──────────┬───────────┘
                               │          │          │
              ┌────────────────┼──────────┼──────────┼──────────────┐
              │                │          │          │              │
        ┌─────▼─────┐    ┌─────▼────┐ ┌───▼──────┐ ┌─▼──────────┐   │
        │ dashboard │    │  agent   │ │  agent   │ │   agent    │   │
        │ (FastAPI) │    │ "dennis" │ │  "mac"   │ │ "charlie"  │   │
        └───────────┘    └────┬─────┘ └────┬─────┘ └─────┬──────┘   │
              ▲               │            │             │          │
         admin browser        └────────────┼─────────────┘          │
                                           │                  ┌────▼─────┐
                              ┌────────────┴───────────┐      │ gateways │
                              ▼                        ▼      │  Slack / │
                       ┌────────────┐        ┌──────────────┐ │ Telegram │
                       │   Ollama   │        │  Cloud LLM   │ └──────────┘
                       │  (local)   │        │ (escalation) │       ▲
                       └────────────┘        └──────────────┘   human DMs
```

Each agent runs a heartbeat loop (status upsert, health checks, schedule
ticks) and executes one task at a time through a LangGraph graph:
`load_context → escalation_decision → execute_local | execute_cloud →
write_result → write_audit`, with a tool loop into sandboxed skills. The local
model makes the escalate-or-not decision per task, and every decision is
audited. If an agent dies mid-task, another (or its restarted self) requeues
the orphan — all state lives in Postgres.

Full design: [docs/architecture.md](docs/architecture.md).

## Documentation

| Doc | What's in it |
|---|---|
| [docs/architecture.md](docs/architecture.md) | System design, data flows, DB schema map |
| [docs/configuration.md](docs/configuration.md) | Every `PIGENTS_*` variable, `pigents init`, precedence rules |
| [docs/deployment.md](docs/deployment.md) | Docker Compose, systemd, Kubernetes; Raspberry Pi sizing |
| [docs/gateways.md](docs/gateways.md) | Slack and Telegram bot setup, per-agent identities |
| [docs/skills.md](docs/skills.md) | Writing skills: MANIFEST, sandbox contract, host calls |
| [docs/security.md](docs/security.md) | Threat model, secrets handling, sandbox non-goals |
| [docs/development.md](docs/development.md) | Dev setup, test suite, lint/type gates, migrations |

## Requirements

- **Docker path (recommended):** Docker Engine with Compose v2. That's it.
- **Bare metal:** Python ≥ 3.12, PostgreSQL ≥ 15 (17 recommended), and
  [uv](https://docs.astral.sh/uv/). Ollama is optional but strongly
  recommended — without it agents can only run cloud escalations.
- **Hardware:** runs comfortably on a Raspberry Pi 4 (4 GB). `qwen2.5:1.5b`
  needs ~1.2 GB RAM; the agent process itself uses ~130 MB.

## CLI at a glance

The image and the installed package expose a single `pigents` command:

```bash
pigents init            # generate secrets and write a .env file
pigents db upgrade      # apply Alembic migrations
pigents seed            # seed the bundled personas (idempotent)
pigents dashboard       # run the web dashboard
pigents agent           # run one agent (PIGENTS_AGENT_NAME)
pigents gateway --platform slack|telegram
pigents identity set    # store encrypted bot tokens for an agent
pigents hash-password   # bcrypt-hash a dashboard admin password
pigents provision-role  # least-privilege Postgres role for an agent
```

Secrets are never accepted on argv — they come from prompts, stdin, or
environment variables.

## License

[MIT](LICENSE)
