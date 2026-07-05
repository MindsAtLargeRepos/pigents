#!/usr/bin/env bash
# Pigents quickstart — clone, run this, log in. Safe to re-run.
#
#   ./quickstart.sh
#
# What it does:
#   1. pulls the pinned Pigents image (or builds it locally if unpublished)
#   2. generates .env with strong secrets on first run (`pigents init` —
#      you will be prompted once for a dashboard admin password)
#   3. `docker compose up -d` and waits for the dashboard to become healthy
#
# Optional profiles (local LLM, persona agents, gateways, TLS):
#   COMPOSE_PROFILES=ollama,trio ./quickstart.sh
# Non-interactive (CI): set PIGENTS_INIT_ADMIN_PASSWORD in the environment.
set -euo pipefail
cd "$(dirname "$0")"

IMAGE="${PIGENTS_IMAGE:-ghcr.io/mindsatlargerepos/pigents:0.2.0}"

say()  { printf '\n==> %s\n' "$*"; }
fail() { printf 'ERROR: %s\n' "$*" >&2; exit 1; }

command -v docker >/dev/null 2>&1 \
  || fail "docker is required — https://docs.docker.com/engine/install/"
docker compose version >/dev/null 2>&1 \
  || fail "Docker Compose v2 is required (the 'docker compose' plugin)"

# --- image: pull the pinned tag, build locally if it isn't published --------
if docker image inspect "$IMAGE" >/dev/null 2>&1; then
  say "Using existing image $IMAGE"
elif docker pull "$IMAGE" 2>/dev/null; then
  say "Pulled $IMAGE"
else
  say "Image not published yet — building $IMAGE locally"
  docker build -t "$IMAGE" .
fi

# --- secrets: generate .env on first run ------------------------------------
if [[ -f .env ]]; then
  say "Reusing existing .env"
else
  say "Generating .env (secrets + admin password)"
  init_args=(init --output /out/.env)
  run_args=(--rm -u "$(id -u):$(id -g)" -v "$PWD:/out")
  if [[ -n "${PIGENTS_INIT_ADMIN_PASSWORD:-}" ]]; then
    init_args+=(--non-interactive)
    run_args+=(-e PIGENTS_INIT_ADMIN_PASSWORD)
  elif [[ -t 0 ]]; then
    run_args+=(-it)
  else
    fail "stdin is not a terminal — set PIGENTS_INIT_ADMIN_PASSWORD for non-interactive setup"
  fi
  docker run "${run_args[@]}" "$IMAGE" "${init_args[@]}"
fi

# --- start ------------------------------------------------------------------
say "Starting services (profiles: ${COMPOSE_PROFILES:-none})"
docker compose up -d

say "Waiting for the dashboard to become healthy"
container="$(docker compose ps -q dashboard)"
for _ in $(seq 1 60); do
  status="$(docker inspect -f '{{.State.Health.Status}}' "$container" 2>/dev/null || echo unknown)"
  [[ "$status" == "healthy" ]] && break
  sleep 2
done
if [[ "${status:-}" != "healthy" ]]; then
  docker compose ps
  fail "dashboard did not become healthy — inspect with: docker compose logs dashboard"
fi

say "Pigents is up"
cat <<'EOF'

  Dashboard : http://localhost:8800   (log in with the admin password you chose)
  Logs      : docker compose logs -f
  Stop      : docker compose down     (data survives in the pigents-pgdata volume)

  Local LLM inference + the persona trio:
    COMPOSE_PROFILES=ollama,trio ./quickstart.sh
EOF
