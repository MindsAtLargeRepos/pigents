"""Isolated subprocess entry point for skill execution.

Called by loader.run_skill() as:
  python _runner.py <skill_path>

Protocol (newline-delimited JSON, Phase 2 — nothing sensitive ever on argv):
  1. The parent writes one line to stdin: the skill's input object.
  2. The skill may emit ``{"host_call": ...}`` lines on stdout and read the
     matching responses from stdin (see pigents.skills.sdk.host_call).
  3. The final stdout line is ``{"result": {...}}`` on success or
     ``{"error": "..."}`` on failure.
"""
from __future__ import annotations

import asyncio
import importlib.util
import inspect
import json
import sys
from pathlib import Path
from typing import NoReturn


def main() -> None:
    if len(sys.argv) < 2:
        _fail("Usage: _runner <skill_path>")

    skill_path = Path(sys.argv[1])
    line = sys.stdin.readline()
    try:
        input_data = json.loads(line)
    except json.JSONDecodeError as exc:
        _fail(f"Invalid input JSON on stdin: {exc}")
    if not isinstance(input_data, dict):
        _fail("Skill input must be a JSON object")

    spec = importlib.util.spec_from_file_location("_skill_module", skill_path)
    if spec is None or spec.loader is None:
        _fail(f"Cannot load skill from {skill_path}")

    module = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(module)
    except Exception as exc:
        _fail(f"Failed to import skill module: {exc}")

    execute_fn = getattr(module, "execute", None)
    if execute_fn is None:
        _fail("Skill module has no execute() function")

    try:
        if inspect.iscoroutinefunction(execute_fn):
            result = asyncio.run(execute_fn(input_data))
        else:
            result = execute_fn(input_data)
    except Exception as exc:
        _fail(f"execute() raised: {type(exc).__name__}: {exc}")

    if not isinstance(result, dict):
        _fail(f"execute() must return a dict, got {type(result).__name__}")

    print(json.dumps({"result": result}), flush=True)
    sys.exit(0)


def _fail(message: str) -> NoReturn:
    print(json.dumps({"error": message}), flush=True)
    sys.exit(1)


if __name__ == "__main__":
    main()
