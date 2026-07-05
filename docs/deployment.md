# Deployment

Three supported paths, in order of recommendation:

1. **Docker Compose** — the primary install path (`./quickstart.sh`)
2. **systemd** — bare-metal hosts, e.g. one agent per Raspberry Pi
3. **Kubernetes (kustomize)** — clusters; no Helm chart, by design

All paths run the same image / package and the same env-first configuration
([configuration.md](configuration.md)).

## Docker Compose (primary)

```bash
git clone https://github.com/MindsAtLargeRepos/pigents.git
cd pigents
./quickstart.sh
```

`quickstart.sh` is idempotent: it pulls the pinned image (building locally if
unpublished), generates `.env` on first run (`pigents init` — you choose the
dashboard admin password), runs `docker compose up -d`, and waits for the
dashboard healthcheck. Dashboard: **http://localhost:8800**.

The compose file orders startup for you: `postgres` (healthchecked) → a
one-shot `migrate` service (`pigents db upgrade && pigents seed`) → the
dashboard and agents.

### Profiles

| Profile | Adds |
|---|---|
| `ollama` | Ollama sidecar with a persistent model volume; agents default to `http://ollama:11434` and auto-pull their model |
| `trio` | The bundled persona agents `dennis`, `mac`, `charlie` (alongside the default `alice`) |
| `slack`, `telegram` | Chat gateways — configure identities first ([gateways.md](gateways.md)) |
| `tls` | Caddy on :80/:443 in front of the dashboard. Set `PIGENTS_DOMAIN` and `PIGENTS_COOKIE_SECURE=true` in `.env`; real hostnames get Let's Encrypt automatically |

Enable persistently by putting `COMPOSE_PROFILES=ollama,trio` in `.env`, or
per-invocation: `COMPOSE_PROFILES=ollama,trio docker compose up -d`.

### Day-2 operations

```bash
docker compose logs -f dashboard        # logs per service
docker compose pull && docker compose up -d   # upgrade (migrations run via the migrate service)
docker compose down                     # stop; data survives in pigents-pgdata
docker compose exec postgres pg_dump -U pigents pigents > backup.sql
```

## systemd (bare metal)

Good fit for a Pi fleet: Postgres and the dashboard on one node, one agent
per node next to a local Ollama.

```bash
# On each host:
sudo git clone https://github.com/MindsAtLargeRepos/pigents /opt/pigents
cd /opt/pigents && uv sync --no-dev

# Once (on the DB host), generate secrets; then copy the same file to every host:
pigents init --db-host localhost --output /tmp/pigents.env
sudo install -D -m 0600 /tmp/pigents.env /etc/pigents/.env && rm /tmp/pigents.env

# Once, against the shared DB:
pigents db upgrade && pigents seed --personas personas

# Install the units:
sudo cp deploy/systemd/*.service /etc/systemd/system/
sudo systemctl enable --now pigents-dashboard          # dashboard host
sudo systemctl enable --now pigents-agent@dennis       # one per agent, instance = name
sudo systemctl enable --now pigents-gateway@slack      # optional, instance = platform
```

The units read `/etc/pigents/.env`, run as an ephemeral unprivileged user
(`DynamicUser=yes`), and get a read-only system view (`ProtectSystem=strict`,
`ProtectHome=yes`, `NoNewPrivileges=yes`). The agent template disables the
Prometheus port by default so multiple instances on one host don't collide —
re-enable per instance with a drop-in.

## Kubernetes (kustomize)

`deploy/k8s/` ships a base and an example overlay. **Bring your own
Postgres** (in-cluster or managed); every pod reads its configuration from a
`pigents-env` Secret that is never committed:

```bash
kubectl create namespace pigents
kubectl create secret generic pigents-env --from-env-file=.env -n pigents
kubectl apply -k deploy/k8s/base
```

One caveat when reusing a `pigents init`-generated `.env`: kubectl keeps
quotes literally (dotenv readers strip them), so remove the single quotes
around `PIGENTS_ADMIN_PASSWORD_HASH` before creating the secret.

The base gives you: the namespace, a `migrate` Job, the dashboard
(Deployment + Service + an example Ingress), one agent (`alice`), and the two
gateways at `replicas: 0` — scale them up after `pigents identity set`. All
pods run as non-root uid 1000 with `readOnlyRootFilesystem`, dropped
capabilities, and an emptyDir `/tmp` (the skill sandbox needs a writable
tmpdir).

Copy `deploy/k8s/overlays/example/` to rename or add agents and pin your
image tag. For in-cluster inference on every node, see
`deploy/k8s/examples/ollama-daemonset.yaml` — agents then point
`PIGENTS_OLLAMA_URL` at the node-local Ollama.

## TLS

- **Compose**: the `tls` profile (Caddy). Set `PIGENTS_DOMAIN`; ports 80/443
  must be reachable for Let's Encrypt. `localhost` uses Caddy's internal CA
  (browser warning expected).
- **systemd / K8s**: put your usual reverse proxy or Ingress TLS in front of
  the dashboard.
- Either way, set `PIGENTS_COOKIE_SECURE=true` once HTTPS terminates in
  front of the dashboard.

## Raspberry Pi sizing

Measured on Raspberry Pi 4 (ARM64, Debian 12):

| Component | Footprint |
|---|---|
| Agent process | ~130 MB RSS |
| `qwen2.5:1.5b` under Ollama | ~1.2 GB RSS, ~3–3.5 tok/s on a Pi 4 |
| Postgres + dashboard | fits comfortably beside an agent on a 4 GB node |

Guidelines:

- A 4 GB Pi 4 runs one agent + Ollama with one small model. Don't co-locate
  two model-serving agents on one 4 GB node.
- `qwen2.5:1.5b` (the default) is the sweet spot for 4 GB nodes; 8 GB nodes
  handle 3B-class models.
- NOTIFY wake latency across a LAN is well under a second — heartbeat
  interval mostly affects failure *detection* time, not responsiveness.
- Use ARM64 images/binaries throughout; the published image is multi-arch
  (amd64 + arm64), so the same tag works everywhere.

## Upgrades

1. Pull the new image (or `git pull && uv sync` on bare metal).
2. Apply migrations: automatic via the Compose `migrate` service / K8s Job;
   `pigents db upgrade` manually on systemd hosts.
3. Restart processes. Agents requeue any task orphaned by the restart;
   undelivered messages are kept and delivered when their gateway returns.
