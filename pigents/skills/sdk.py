"""SDK for skill authors — the host-call side of the sandbox protocol.

Skills run in a locked-down subprocess with no credentials and no network
assumptions (Phase 2). Anything that needs platform services (memory,
messaging) goes through a newline-delimited JSON dialogue with the parent
agent process:

    stdout →  {"host_call": {"id": 1, "method": "memory.get", "params": {...}}}
    stdin  ←  {"id": 1, "result": {...}}          (or {"id": 1, "error": "..."})

The parent validates the method against an allowlist and executes it scoped
to the calling agent's identity — skills never see the DB DSN or any agent
UUID. v1 methods: ``memory.get``, ``memory.set``, ``message.send``.
"""
from __future__ import annotations

import itertools
import json
import sys
from typing import Any

_ids = itertools.count(1)


class HostCallError(RuntimeError):
    """The host rejected or failed a host call."""


def host_call(method: str, params: dict[str, Any]) -> Any:
    """Blocking request/response exchange with the parent agent process."""
    call_id = next(_ids)
    sys.stdout.write(
        json.dumps({"host_call": {"id": call_id, "method": method, "params": params}})
        + "\n"
    )
    sys.stdout.flush()
    line = sys.stdin.readline()
    if not line:
        raise HostCallError("host closed the connection")
    try:
        response = json.loads(line)
    except json.JSONDecodeError as exc:
        raise HostCallError(f"invalid host response: {exc}") from exc
    if response.get("id") != call_id:
        raise HostCallError("host response id mismatch")
    if "error" in response:
        raise HostCallError(str(response["error"]))
    return response.get("result")
