"""Pure formatting helpers shared by dashboard routers."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta


def compute_health(last_heartbeat_at: datetime | None, heartbeat_interval: int) -> str:
    """Return 'online' if last heartbeat is within 2x the configured interval, else 'offline'."""
    if last_heartbeat_at is None:
        return "offline"
    cutoff = datetime.now(UTC) - timedelta(seconds=heartbeat_interval * 2)
    return "online" if last_heartbeat_at >= cutoff else "offline"


def time_delta(dt: datetime | None) -> str:
    """Human-readable time since dt (e.g. '2m ago', 'never')."""
    if dt is None:
        return "never"
    delta = int((datetime.now(UTC) - dt).total_seconds())
    if delta < 60:
        return f"{delta}s ago"
    if delta < 3600:
        return f"{delta // 60}m ago"
    if delta < 86400:
        return f"{delta // 3600}h ago"
    return f"{delta // 86400}d ago"


def fmt_duration(seconds: int | None) -> str | None:
    """Compact duration label for 'seconds-in-state' (e.g. '45s', '2m 5s')."""
    if seconds is None:
        return None
    if seconds < 60:
        return f"{seconds}s"
    return f"{seconds // 60}m {seconds % 60}s"


def fmt_ms(ms: float | None) -> str | None:
    """Human-readable response time from a millisecond value ('850ms', '32.1s')."""
    if ms is None:
        return None
    if ms < 1000:
        return f"{int(ms)}ms"
    return f"{ms / 1000:.1f}s"
