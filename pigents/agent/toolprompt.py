"""Tool catalog injection for the system prompt (T-B01).

Builds a deterministic text block describing every skill enabled for the
agent plus the exact JSON envelope the model must emit to invoke one. The
output must stay byte-identical across calls for a fixed skill set so the
Ollama prompt-prefix KV cache keeps working — skills are sorted by name and
nothing time- or task-dependent is embedded.
"""
from __future__ import annotations

import json

from pigents.skills.loader import SkillManifest

_PROTOCOL = """\
## Tools

You can use the tools listed below. To use a tool, reply with ONLY this JSON \
object and no other text:
{"skill_call": {"skill": "<tool name>", "input": {<arguments matching the tool's input schema>}}}
You will receive the tool result in the next message. Then answer the user in \
plain language — never show raw JSON to the user.

Example:
User: What is the capital of France? Look it up.
You: {"skill_call": {"skill": "web_search", "input": {"query": "capital of France"}}}

Available tools:"""


def build_tool_catalog(available_skills: dict[str, SkillManifest]) -> str:
    """Return the tool-protocol block for the system prompt, or "" if no skills."""
    if not available_skills:
        return ""
    lines = [_PROTOCOL]
    for name in sorted(available_skills):
        m = available_skills[name]
        lines.append(
            f"- {m.name}: {m.description} Input: {json.dumps(m.input_schema, sort_keys=True)}"
        )
    return "\n".join(lines)


def augment_system_context(system_context: str, available_skills: dict[str, SkillManifest]) -> str:
    """Append the tool catalog to the assembled instruction context.

    With no skills enabled the context is returned unchanged — the protocol
    block would only waste context-window tokens.
    """
    catalog = build_tool_catalog(available_skills)
    if not catalog:
        return system_context
    if not system_context.strip():
        return catalog
    return f"{system_context}\n\n{catalog}"
