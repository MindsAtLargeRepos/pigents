"""Send a message to another agent or broadcast to all agents.

Runs in the skill sandbox: no DB access, no credentials. Delivery goes
through the host-call protocol; the agent process resolves recipients within
the calling agent's collective (see pigents.skills.host_api).
"""
from __future__ import annotations

from pigents.skills.sdk import HostCallError, host_call

MANIFEST = {
    "name": "send_message",
    "description": (
        "Send a message to a named agent or broadcast to all agents in the collective. "
        "Omit to_agent (or set to null) to broadcast."
    ),
    "input_schema": {"to_agent": "str | null", "content": "str"},
    "output_schema": {"ok": "bool", "recipients": "list[str]"},
}


def execute(input_data: dict) -> dict:
    content = str(input_data.get("content", "")).strip()
    if not content:
        return {"error": "content is required"}

    to_agent = input_data.get("to_agent") or None

    try:
        return host_call("message.send", {"to_agent": to_agent, "content": content})
    except HostCallError as exc:
        return {"error": f"Messaging failed: {exc}"}
