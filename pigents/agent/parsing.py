"""Tolerant extraction of JSON directives from LLM output (T-B02).

Small local models wrap their JSON in prose and markdown fences no matter how
firmly the prompt forbids it. These helpers scan the raw output for the first
balanced ``{...}`` object that parses as JSON and contains one of the keys the
caller cares about, instead of requiring the entire output to be valid JSON.
"""
from __future__ import annotations

import json
from typing import Any


def extract_json_object(text: str, required_keys: tuple[str, ...]) -> dict[str, Any] | None:
    """Return the first JSON object in *text* containing any of *required_keys*.

    Scans for balanced ``{...}`` spans (string- and escape-aware, so braces
    inside JSON strings don't confuse the count), attempts to parse each one,
    and returns the first dict that holds at least one required key. Markdown
    fences and surrounding prose are ignored naturally — the scan only looks
    at brace structure. Returns None if no such object exists.
    """
    if not text:
        return None
    i = 0
    n = len(text)
    while i < n:
        if text[i] == "{":
            end = _find_balanced_end(text, i)
            if end is not None:
                try:
                    parsed = json.loads(text[i : end + 1])
                except json.JSONDecodeError:
                    parsed = None
                if isinstance(parsed, dict) and any(k in parsed for k in required_keys):
                    return parsed
            # Step one char (not past the span) so nested objects still get tried
            # when the outer object lacks the key or fails to parse.
        i += 1
    return None


def _find_balanced_end(text: str, start: int) -> int | None:
    """Return the index of the ``}`` closing the ``{`` at *start*, or None."""
    depth = 0
    in_string = False
    escape = False
    for j in range(start, len(text)):
        c = text[j]
        if in_string:
            if escape:
                escape = False
            elif c == "\\":
                escape = True
            elif c == '"':
                in_string = False
        elif c == '"':
            in_string = True
        elif c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                return j
    return None
