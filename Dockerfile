# Pigents runtime image — one image for every process type; select with the
# command: `dashboard` (default), `agent`, `gateway --platform …`, or any
# one-shot (`init`, `db upgrade`, `seed`, …). Multi-arch (amd64/arm64).
FROM python:3.12-slim-bookworm

# uv pinned by minor version (Dependabot bumps this).
COPY --from=ghcr.io/astral-sh/uv:0.11 /uv /uvx /usr/local/bin/

ENV PYTHONUNBUFFERED=1 \
    UV_LINK_MODE=copy \
    PATH="/app/.venv/bin:$PATH"

# curl is kept for container healthchecks against the dashboard /healthz.
RUN apt-get update \
    && apt-get install -y --no-install-recommends curl \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --uid 1000 --create-home pigents \
    && mkdir /app \
    && chown pigents:pigents /app

USER pigents
WORKDIR /app

# Dependencies first (layer cache survives source changes).
COPY --chown=pigents:pigents pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

# LICENSE/README are build inputs (referenced by pyproject metadata).
COPY --chown=pigents:pigents LICENSE README.md ./
COPY --chown=pigents:pigents pigents/ ./pigents/
COPY --chown=pigents:pigents skills/ ./skills/
COPY --chown=pigents:pigents personas/ ./personas/

RUN uv sync --frozen --no-dev

# skills/ and personas/ are resolved relative to CWD — keep WORKDIR at /app.
ENTRYPOINT ["pigents"]
CMD ["dashboard"]
