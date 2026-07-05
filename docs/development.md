# Development

## Setup

Requires Python ≥ 3.12 and [uv](https://docs.astral.sh/uv/):

```bash
git clone https://github.com/MindsAtLargeRepos/pigents.git
cd pigents
uv sync            # creates .venv with dev dependencies
```

For a runnable local stack you also need Postgres (the test compose file
below works) and, optionally, Ollama for real local inference.

## Quality gates

Every change must leave these green — CI enforces all of them:

```bash
uv run ruff check pigents/ tests/    # lint (E, F, I, UP, DTZ)
uv run mypy pigents/                 # strict type-checking
uv run pytest tests/unit             # fast, zero-infrastructure tests
uv run pytest tests/integration      # needs Postgres (below)
```

## Tests

The suite is split by infrastructure needs:

- **`tests/unit/`** — no Postgres, no Ollama, no network. Runs in seconds;
  use these for fast iteration.
- **`tests/integration/`** — needs a real Postgres. Start the throwaway
  instance:

  ```bash
  docker compose -f docker-compose.test.yml up -d
  uv run pytest tests/integration
  ```

  The fixtures default to the compose DB's DSN; point
  `PIGENTS_TEST_DATABASE_URL` elsewhere to override. The test project name
  (`pigents-test`) keeps it isolated from a running app stack.

- Tests marked **`ollama`** additionally need a local Ollama with the
  `tinyllama` model pulled; CI deselects them (`-m "not ollama"`), so run
  them locally when touching inference paths.

Conventions: tests are named by feature (`test_scheduler.py`,
`test_dashboard_auth.py`, ...); a `PIGENTS_ENV_FILE` guard in the top-level
conftest keeps any `.env` in your checkout from leaking into test settings.
**Every behavior change lands with tests** — do not commit a failing suite.

## Configuration hygiene

- Everything env-first through `pigents/settings.py` (`PIGENTS_*`). Never
  hardcode hosts, credentials, or IPs — CI's secret-grep gate rejects them.
- Secrets at rest are Fernet-encrypted (`enc:v1:`). Never add a plaintext
  fallback, and never accept secrets on argv.

## Database migrations

Every schema change is an Alembic migration:

```bash
# hand-write (preferred for small changes) or autogenerate a draft:
uv run alembic -c alembic.ini revision -m "add xyz column"
uv run pigents db upgrade        # apply to the DB in PIGENTS_DATABASE_URL
```

Migrations live in `pigents/db/migrations/versions/`; models in
`pigents/db/models.py` must match. The public history starts at the squashed
`0001` baseline — never edit a shipped migration, always add a new one.

## Running the stack from source

```bash
docker compose -f docker-compose.test.yml up -d   # a Postgres to point at
export PIGENTS_DATABASE_URL=postgresql+asyncpg://pigents:pigents@localhost:5433/pigents_test
uv run pigents db upgrade && uv run pigents seed --personas personas

# dev-mode dashboard (no auth) on :8000
PIGENTS_SESSION_SECRET=$(python -c 'import secrets;print(secrets.token_urlsafe(48))') \
PIGENTS_INSECURE_NO_AUTH=true uv run pigents dashboard

# an agent (needs Ollama running for local inference)
PIGENTS_AGENT_NAME=dennis uv run pigents agent
```

(Check `docker-compose.test.yml` for the exact test-DB port/credentials if
the DSN above doesn't match your checkout.)

## CI and releases

- **`ci.yml`** (pushes to `main` + PRs): ruff, strict mypy, the
  secret/hardcoded-host grep gate, the unit suite on Python 3.12 and 3.13,
  the integration suite against a Postgres service container, and an amd64
  Docker build.
- **`release.yml`**: pushing a `v*` tag builds and pushes the multi-arch
  (amd64 + arm64) image to GHCR, tagged by semver plus `latest`. Bump
  `version` in `pyproject.toml` and add a CHANGELOG entry before tagging.
- Dependabot files weekly grouped updates for Python deps, GitHub Actions,
  and the Docker base images.

## Repository map

```
pigents/
  agent/        agent core: heartbeat loop, LangGraph execution graph,
                instructions, memory, metrics
  dashboard/    FastAPI app: routers/ (one per page), auth, csrf, sse
  db/           models, session, encryption, NOTIFY helpers, migrations/
  llm/          local (Ollama) and cloud (Anthropic/OpenAI) clients, token estimate
  messaging/    router + Slack/Telegram gateways
  skills/       loader (discovery + sandbox), host API, SDK, subprocess runner
  tasks/        task board (checkout/requeue) and cron scheduler
  cli.py        the single `pigents` entrypoint
  settings.py   all configuration
skills/         bundled skills (the runtime scans this directory)
personas/       bundled persona instruction files (dennis, mac, charlie)
deploy/         systemd units, k8s kustomize, Caddyfile
docs/           you are here
```
