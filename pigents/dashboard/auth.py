"""Dashboard authentication — bcrypt admin login + signed sessions.

Fail-closed design (Phase 2):

- The password is a bcrypt hash in ``PIGENTS_ADMIN_PASSWORD_HASH`` (generate
  with ``pigents hash-password``). There is no shared-plaintext-password mode
  and no silent open door: ``DashboardSettings`` refuses to construct unless
  the hash is set or ``PIGENTS_INSECURE_NO_AUTH=true`` is explicit.
- Sessions are ``itsdangerous`` URL-safe timed tokens signed with
  ``PIGENTS_SESSION_SECRET`` (independent of the password, so rotating the
  password does not silently keep old sessions alive — the epoch does that).
- Every session embeds an *epoch* counter persisted in the ``app_state``
  table. ``/logout-all`` increments it, invalidating every outstanding
  session at once. The epoch is cached in-process for 30 s.
- Login attempts are rate-limited in-process: 5 failures per 5 minutes per
  client IP (the dashboard is a single process — no shared store needed).
"""
from __future__ import annotations

import asyncio
import time
from collections import deque

import bcrypt
from itsdangerous import BadSignature, URLSafeTimedSerializer
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

SESSION_COOKIE = "pigents_session"
_SESSION_SALT = "pigents-session"

EPOCH_KEY = "session_epoch"
EPOCH_CACHE_TTL = 30.0  # seconds

RATE_LIMIT_MAX_FAILURES = 5
RATE_LIMIT_WINDOW = 300.0  # seconds


# ---------------------------------------------------------------------------
# Password
# ---------------------------------------------------------------------------

def verify_password(candidate: str, admin_password_hash: str) -> bool:
    """bcrypt check of a submitted password against the configured hash."""
    try:
        return bcrypt.checkpw(candidate.encode(), admin_password_hash.encode())
    except ValueError:
        # Malformed hash — treat as authentication failure, never as success.
        return False


async def verify_password_async(candidate: str, admin_password_hash: str) -> bool:
    """Run the (deliberately slow) bcrypt check off the event loop."""
    return await asyncio.to_thread(verify_password, candidate, admin_password_hash)


# ---------------------------------------------------------------------------
# Sessions
# ---------------------------------------------------------------------------

def _serializer(secret: str) -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(secret, salt=_SESSION_SALT)


def issue_session(secret: str, epoch: int) -> str:
    """Mint a signed session token bound to the current epoch."""
    return _serializer(secret).dumps({"v": 1, "epoch": epoch})


def verify_session(
    token: str | None,
    secret: str,
    max_age: int,
    current_epoch: int,
) -> bool:
    """True when the token is validly signed, unexpired, and epoch-current."""
    if not token:
        return False
    try:
        payload = _serializer(secret).loads(token, max_age=max_age)
    except BadSignature:  # includes SignatureExpired
        return False
    return (
        isinstance(payload, dict)
        and payload.get("v") == 1
        and payload.get("epoch") == current_epoch
    )


# ---------------------------------------------------------------------------
# Session epoch (global logout)
# ---------------------------------------------------------------------------

class SessionEpoch:
    """The global session epoch, persisted in app_state and cached 30 s.

    Sessions embed the epoch at issue time; bumping it (``/logout-all``)
    invalidates every outstanding session. When the DB is unavailable the
    last-known value (initially 0) is used — the signature and max-age checks
    still apply, only global invalidation is deferred.
    """

    def __init__(self) -> None:
        self._value = 0
        self._fetched_at: float | None = None

    async def get(self, factory: async_sessionmaker[AsyncSession] | None) -> int:
        now = time.monotonic()
        if self._fetched_at is not None and now - self._fetched_at < EPOCH_CACHE_TTL:
            return self._value
        if factory is None:
            return self._value
        try:
            async with factory() as session:
                raw = (
                    await session.execute(
                        text("SELECT value FROM app_state WHERE key = :k"),
                        {"k": EPOCH_KEY},
                    )
                ).scalar_one_or_none()
            self._value = int(raw) if raw is not None else 0
            self._fetched_at = now
        except Exception:  # noqa: BLE001 — DB hiccup: keep last-known epoch
            pass
        return self._value

    async def bump(self, factory: async_sessionmaker[AsyncSession]) -> int:
        """Increment the epoch (invalidate all sessions). Returns the new value."""
        async with factory() as session:
            new = (
                await session.execute(
                    text(
                        """
                        INSERT INTO app_state (key, value) VALUES (:k, '1')
                        ON CONFLICT (key)
                        DO UPDATE SET value = ((app_state.value)::int + 1)::text
                        RETURNING (value)::int
                        """
                    ),
                    {"k": EPOCH_KEY},
                )
            ).scalar_one()
            await session.commit()
        self._value = int(new)
        self._fetched_at = time.monotonic()
        return self._value


# ---------------------------------------------------------------------------
# Login rate limiting
# ---------------------------------------------------------------------------

class LoginRateLimiter:
    """Fixed-window failure counter per client IP (in-process)."""

    def __init__(
        self,
        max_failures: int = RATE_LIMIT_MAX_FAILURES,
        window: float = RATE_LIMIT_WINDOW,
    ) -> None:
        self._max = max_failures
        self._window = window
        self._failures: dict[str, deque[float]] = {}

    def _prune(self, ip: str, now: float) -> deque[float]:
        q = self._failures.setdefault(ip, deque())
        while q and now - q[0] > self._window:
            q.popleft()
        if not q:
            self._failures.pop(ip, None)
        return q

    def allowed(self, ip: str) -> bool:
        return len(self._prune(ip, time.monotonic())) < self._max

    def record_failure(self, ip: str) -> None:
        now = time.monotonic()
        self._prune(ip, now)
        self._failures.setdefault(ip, deque()).append(now)

    def reset(self, ip: str) -> None:
        self._failures.pop(ip, None)
