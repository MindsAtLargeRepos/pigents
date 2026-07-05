"""Read from agent-private or collective memory.

Runs in the skill sandbox: no DB access, no credentials. The lookup goes
through the host-call protocol and is scoped to the calling agent by the
agent process (see pigents.skills.host_api).
"""
from __future__ import annotations

from pigents.skills.sdk import HostCallError, host_call

MANIFEST = {
    "name": "read_memory",
    "description": (
        "Read a stored value from memory. "
        "namespace is 'private' (agent-only, default) or 'collective' (shared)."
    ),
    "input_schema": {"key": "str", "namespace": "str"},
    "output_schema": {"value": "any | null", "found": "bool"},
}


def execute(input_data: dict) -> dict:
    key = str(input_data.get("key", "")).strip()
    if not key:
        return {"error": "key is required"}

    namespace = input_data.get("namespace", "private")
    if namespace not in ("private", "collective"):
        namespace = "private"

    try:
        return host_call("memory.get", {"key": key, "namespace": namespace})
    except HostCallError as exc:
        return {"error": f"Memory read failed: {exc}"}
