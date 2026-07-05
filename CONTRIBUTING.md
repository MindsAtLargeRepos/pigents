# Contributing to Pigents

Thanks for considering a contribution! Bug reports, docs fixes, and focused
pull requests are all welcome.

## Before you start

- For anything larger than a small fix, **open an issue first** so we can
  agree on the approach before you invest time.
- Read the [locked architecture decisions](docs/architecture.md): Postgres-only
  coordination (no Redis/brokers), one agent per process, env-first config,
  fail-closed secrets, FastAPI + htmx dashboard (no SPA). PRs that reopen
  these will be declined regardless of quality.

## Pull request checklist

Dev setup and details live in [docs/development.md](docs/development.md).
Every PR must pass CI, which means locally:

```bash
uv run ruff check pigents/ tests/
uv run mypy pigents/
uv run pytest tests/unit
docker compose -f docker-compose.test.yml up -d && uv run pytest tests/integration
```

Plus:

- **Tests accompany behavior changes.** New feature → new tests; bug fix →
  a test that fails without the fix.
- **Schema changes are Alembic migrations** under
  `pigents/db/migrations/versions/` — never edit a shipped migration.
- **No hardcoded hosts, credentials, or secrets** — CI greps for and rejects
  them. Configuration goes through `pigents/settings.py`.
- Keep commits focused; explain the *why* in the commit message.
- Update the docs under `docs/` when behavior or configuration changes.

## Security issues

Do **not** open a public issue for vulnerabilities — see
[SECURITY.md](SECURITY.md).

## License

By contributing you agree that your contributions are licensed under the
[MIT License](LICENSE).
