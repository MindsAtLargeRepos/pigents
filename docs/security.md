# Security

How Pigents handles secrets, authentication, and untrusted-ish code — and,
just as importantly, what it does **not** defend against. Report
vulnerabilities per [SECURITY.md](../SECURITY.md).

## Threat model

Pigents is designed for a **single-operator deployment on a network you
control** (homelab, VPC). The security work concentrates on:

1. **Secrets at rest** — a copied database dump or `.env` backup should not
   hand over cloud API keys or bot tokens.
2. **The dashboard as the exposed surface** — it is the one component you
   might put on the internet (behind TLS), so it gets real authentication,
   session management, CSRF protection, and rate limiting.
3. **Skill code blast radius** — a buggy or careless skill should not be
   able to read credentials, exhaust the host, or wedge an agent.
4. **Leak-resistant operations** — secrets never on argv (visible in `ps`),
   never in logs, never accepted where shell history could capture them.

Explicitly **out of scope**: multi-tenant isolation (there is one admin and
one trust domain), malicious agents (agents are your code running your
config), a malicious database (Postgres is the root of trust), and treating
skills as fully hostile code (see sandbox non-goals below).

## Fail-closed posture

Misconfiguration halts startup instead of degrading silently:

- The **dashboard refuses to start** without `PIGENTS_ADMIN_PASSWORD_HASH`
  unless you explicitly set `PIGENTS_INSECURE_NO_AUTH=true` (development
  only). There is no default password and no silent open door.
- **Encryption has no plaintext fallback.** Storing or reading a secret
  without `PIGENTS_MASTER_KEY` raises; values that lack the `enc:v1:` prefix
  are never silently passed through as plaintext.
- Settings validation aborts any process with a readable error when required
  variables are missing or malformed.

## Secrets at rest

Cloud API keys and bot tokens are encrypted with **Fernet (AES-128-CBC +
HMAC-SHA256)** under `PIGENTS_MASTER_KEY` and stored with an `enc:v1:`
version prefix so ciphertext and plaintext can never be confused. The key is
read from the environment at call time — it is never written to the database.

Consequences to plan for:

- A database dump alone does not expose tokens; dump + `.env` does. Protect
  `.env` (mode `0600`, generated that way by `pigents init`) at least as
  carefully as the database.
- Losing the master key means re-entering all stored secrets. Back it up
  separately from database backups.

## Dashboard

- **Login**: bcrypt-hashed admin password (cost 12). Malformed hashes fail
  authentication, never pass it.
- **Sessions**: `itsdangerous` signed, time-limited cookies under
  `PIGENTS_SESSION_SECRET` — independent of the password. Every session
  embeds an **epoch** counter persisted in the database; "Log out
  everywhere" increments it, instantly invalidating all outstanding
  sessions (use it after rotating the password).
- **Rate limiting**: 5 failed logins per 5 minutes per client IP,
  in-process (the dashboard is a single process by design).
- **CSRF**: all mutating requests require a token, enforced in middleware.
- **Cookies**: set `PIGENTS_COOKIE_SECURE=true` whenever TLS terminates in
  front of the dashboard.
- **Unauthenticated surface**: exactly `/login`, `/healthz`, and static
  assets.

The dashboard speaks plain HTTP itself; TLS is the deployment's job
(Caddy `tls` profile, your reverse proxy, or Ingress —
see [deployment.md](deployment.md)).

## Skill sandbox — guarantees and non-goals

Each skill call runs in a fresh subprocess with a scrubbed environment
(`PATH`/`LANG`/`HOME` only), a throwaway working directory, rlimits (30 s
CPU, 512 MB memory, 128 fds, 16 MB file writes), a 30 s wall-clock kill, and
**no credentials of any kind** — input arrives on stdin and platform services
go through an allowlisted host-call API scoped server-side to the calling
agent ([skills.md](skills.md)). Skills never see the database DSN, the master
key, API tokens, or even their own agent's UUID.

**Non-goals — this is not a container sandbox.** A skill subprocess can
still open network connections, read world-readable files on the host, and
generally do what an unprivileged local process can do. The sandbox exists
to contain *bugs and resource abuse* and to keep *credentials* out of reach,
not to safely execute adversarial code. Do not install skills you haven't
read. If you need stronger isolation, run agents themselves in containers
with restricted egress — the K8s manifests already run everything as
non-root uid 1000 with `readOnlyRootFilesystem` and dropped capabilities.

## Database access

Agents can share the main DSN, or you can tighten each one with
`pigents provision-role --agent <name>`: it creates a per-agent Postgres role
with least-privilege grants (full access to `tasks`/`messages`/
`agent_memory`, insert-only on the append-only logs, read-only on registry
tables) and prints the DSN to run that agent under. For any database not on
localhost, append `?ssl=require` to the DSN.

## Operational notes

- **LLM output is untrusted input.** Model responses are parsed defensively
  (JSON extraction with validation), and prompt-injected content can steer
  what an agent *says and delegates* — but actions are limited to the skill
  allowlist and its per-agent scoping.
- The audit log (`audit_log`) is append-only from the agents' perspective;
  escalation decisions, task outcomes, and auth events land there.
- CI enforces a secret/hardcoded-host grep gate — real credentials, tokens,
  and LAN addresses cannot land in the repo, images, or deploy artifacts.
