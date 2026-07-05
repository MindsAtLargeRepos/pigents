"""Write to agent-private or collective memory.

Runs in the skill sandbox: no DB access, no credentials. The write goes
through the host-call protocol and is scoped to the calling agent by the
agent process (see pigents.skills.host_api).
"""
from __future__ import annotations

from pigents.skills.sdk import HostCallError, host_call

MANIFEST = {
    "name": "write_memory",
    "description": (
        "Write a value to memory. "
        "namespace is 'private' (agent-only, default) or 'collective' (shared)."
    ),
    "input_schema": {"key": "str", "value": "any", "namespace": "str"},
    "output_schema": {"ok": "bool"},
}


def execute(input_data: dict) -> dict:
    key = str(input_data.get("key", "")).strip()
    if not key:
        return {"error": "key is required"}
    if "value" not in input_data:
        return {"error": "value is required"}

    namespace = input_data.get("namespace", "private")
    if namespace not in ("private", "collective"):
        namespace = "private"

    try:
        return host_call(
            "memory.set",
            {"key": key, "value": input_data["value"], "namespace": namespace},
        )
    except HostCallError as exc:
        return {"error": f"Memory write failed: {exc}"}
