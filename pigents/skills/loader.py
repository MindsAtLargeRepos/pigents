"""Skill discovery and sandboxed subprocess runner (Phase 2).

Discovery never executes skill code: the MANIFEST dict is extracted from the
file's AST with ``ast.literal_eval``, so a malicious or broken skill cannot
run anything inside the agent process just by sitting in the skills dir.

Execution is a locked-down subprocess:
- no credentials — input goes over **stdin** (never argv, so task data can't
  leak via ``ps``), and the environment is scrubbed to PATH/LANG/HOME;
- platform services only via the host-call protocol (``{"host_call": ...}``
  lines on stdout answered on stdin), validated against an allowlist and
  scoped to the calling agent by :class:`pigents.skills.host_api.HostAPI`;
- resource limits: 30 s CPU, 512 MB address space, 128 fds, 16 MB file
  writes, own session/process group (killed as a group on timeout), fresh
  temporary working directory.

This is *not* a container sandbox — skills are trusted-but-constrained code.
"""
from __future__ import annotations

import ast
import asyncio
import json
import logging
import os
import resource
import signal
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ValidationError

from pigents.skills.host_api import HostAPI, HostAPIError

logger = logging.getLogger(__name__)

# Runner script path — executed inside each isolated skill subprocess.
_RUNNER = Path(__file__).parent / "_runner.py"
SKILL_TIMEOUT = 30.0  # wall-clock seconds (includes host-call time)

RLIMIT_CPU_SECONDS = 30
RLIMIT_AS_BYTES = 512 * 1024 * 1024
RLIMIT_NOFILE = 128
RLIMIT_FSIZE_BYTES = 16 * 1024 * 1024

_STREAM_LIMIT = 1024 * 1024  # max bytes per protocol line


class SkillManifest(BaseModel):
    """Parsed content of a skill's MANIFEST dict."""

    name: str
    description: str
    input_schema: dict[str, Any] = {}
    output_schema: dict[str, Any] = {}
    path: Path

    model_config = {"arbitrary_types_allowed": True}


def scan_skills_dir(skills_dir: Path) -> list[SkillManifest]:
    """Return a manifest for every valid skill file in skills_dir (non-recursive).

    Files starting with '_' are skipped (internal helpers like _runner.py).
    Invalid files log a warning and are skipped rather than raising.
    """
    if not skills_dir.is_dir():
        logger.debug("Skills directory %s does not exist — no skills loaded", skills_dir)
        return []

    manifests: list[SkillManifest] = []
    for skill_file in sorted(skills_dir.glob("*.py")):
        if skill_file.name.startswith("_"):
            continue
        manifest = _load_manifest(skill_file)
        if manifest is not None:
            manifests.append(manifest)

    return manifests


def _load_manifest(skill_file: Path) -> SkillManifest | None:
    """Extract MANIFEST from the skill's AST without executing any of its code."""
    try:
        tree = ast.parse(skill_file.read_text(encoding="utf-8"))
    except (OSError, SyntaxError) as exc:
        logger.warning("Cannot parse skill %s: %s — skipping", skill_file, exc)
        return None

    raw: Any = None
    has_execute = False
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
            isinstance(t, ast.Name) and t.id == "MANIFEST" for t in node.targets
        ):
            try:
                raw = ast.literal_eval(node.value)
            except ValueError:
                logger.warning(
                    "Skill %s MANIFEST is not a literal dict — skipping", skill_file
                )
                return None
        elif (
            isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            and node.name == "execute"
        ):
            has_execute = True

    if not isinstance(raw, dict):
        logger.warning("Skill %s missing MANIFEST dict — skipping", skill_file)
        return None
    if not has_execute:
        logger.warning("Skill %s has no execute() function — skipping", skill_file)
        return None

    try:
        return SkillManifest(**raw, path=skill_file.resolve())
    except (ValidationError, TypeError) as exc:
        logger.warning("Skill %s has invalid MANIFEST: %s — skipping", skill_file, exc)
        return None


def _apply_rlimits() -> None:
    """preexec_fn: cap the skill subprocess before it executes anything."""
    resource.setrlimit(resource.RLIMIT_CPU, (RLIMIT_CPU_SECONDS, RLIMIT_CPU_SECONDS))
    resource.setrlimit(resource.RLIMIT_AS, (RLIMIT_AS_BYTES, RLIMIT_AS_BYTES))
    resource.setrlimit(resource.RLIMIT_NOFILE, (RLIMIT_NOFILE, RLIMIT_NOFILE))
    resource.setrlimit(resource.RLIMIT_FSIZE, (RLIMIT_FSIZE_BYTES, RLIMIT_FSIZE_BYTES))


def _kill_group(proc: asyncio.subprocess.Process) -> None:
    """SIGKILL the skill's whole process group (it runs in its own session)."""
    try:
        os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


async def _respond(proc: asyncio.subprocess.Process, payload: dict[str, Any]) -> None:
    assert proc.stdin is not None
    proc.stdin.write((json.dumps(payload) + "\n").encode())
    await proc.stdin.drain()


async def run_skill(
    skill_path: Path,
    input_data: dict[str, Any],
    host_api: HostAPI | None = None,
    timeout: float = SKILL_TIMEOUT,
) -> dict[str, Any]:
    """Run a skill in a sandboxed subprocess.

    Returns the skill's result dict, or {"error": "..."} on any failure without
    propagating exceptions to the caller.
    """
    try:
        input_json = json.dumps(input_data)
    except (TypeError, ValueError) as exc:
        return {"error": f"Cannot serialize skill input: {exc}"}

    with tempfile.TemporaryDirectory(prefix="pigents-skill-") as workdir:
        env = {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "LANG": os.environ.get("LANG", "C.UTF-8"),
            "HOME": workdir,
        }
        try:
            proc = await asyncio.create_subprocess_exec(
                sys.executable,
                str(_RUNNER),
                str(skill_path),
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                cwd=workdir,
                env=env,
                start_new_session=True,
                preexec_fn=_apply_rlimits,
                limit=_STREAM_LIMIT,
            )
        except Exception as exc:
            return {"error": f"Failed to launch skill subprocess: {exc}"}

        # Drain stderr concurrently so a chatty skill can't deadlock on a full
        # pipe while we wait for protocol lines on stdout.
        assert proc.stderr is not None
        stderr_task = asyncio.create_task(proc.stderr.read())
        try:
            return await asyncio.wait_for(
                _drive(proc, input_json, host_api, skill_path, stderr_task),
                timeout=timeout,
            )
        except TimeoutError:
            _kill_group(proc)
            await proc.wait()
            return {"error": f"Skill timed out after {timeout}s"}
        finally:
            if proc.returncode is None:
                _kill_group(proc)
                await proc.wait()
            stderr_task.cancel()


async def _drive(
    proc: asyncio.subprocess.Process,
    input_json: str,
    host_api: HostAPI | None,
    skill_path: Path,
    stderr_task: asyncio.Task[bytes],
) -> dict[str, Any]:
    """Send the input, answer host calls, and return the final result."""
    assert proc.stdin is not None and proc.stdout is not None

    t0 = time.perf_counter()
    proc.stdin.write((input_json + "\n").encode())
    await proc.stdin.drain()

    while True:
        raw = await proc.stdout.readline()
        if not raw:
            return await _eof_result(proc, skill_path, stderr_task)

        try:
            message = json.loads(raw)
        except json.JSONDecodeError:
            # Stray print from the skill — not part of the protocol.
            logger.debug("Skill %s wrote non-JSON line: %r", skill_path.name, raw[:200])
            continue
        if not isinstance(message, dict):
            continue

        if "host_call" in message:
            call = message["host_call"] if isinstance(message["host_call"], dict) else {}
            call_id = call.get("id")
            method = str(call.get("method", ""))
            params = call.get("params")
            if host_api is None:
                await _respond(
                    proc, {"id": call_id, "error": "host calls are not available"}
                )
                continue
            try:
                result = await host_api.call(
                    method, params if isinstance(params, dict) else {}
                )
                await _respond(proc, {"id": call_id, "result": result})
            except HostAPIError as exc:
                await _respond(proc, {"id": call_id, "error": str(exc)})
            continue

        if "result" in message or "error" in message:
            await proc.wait()
            elapsed = time.perf_counter() - t0
            if "error" in message:
                logger.warning(
                    "Skill %s failed in %.3fs: %s",
                    skill_path.name, elapsed, message["error"],
                )
                return {"error": str(message["error"])}
            result = message["result"]
            if not isinstance(result, dict):
                return {"error": "Skill produced a non-object result"}
            return result


async def _eof_result(
    proc: asyncio.subprocess.Process,
    skill_path: Path,
    stderr_task: asyncio.Task[bytes],
) -> dict[str, Any]:
    """The skill exited without a final protocol line."""
    stderr = await stderr_task
    await proc.wait()
    stderr_text = stderr.decode(errors="replace").strip()
    logger.warning(
        "Skill subprocess exited %s for %s without a result: %s",
        proc.returncode, skill_path.name, stderr_text,
    )
    return {"error": f"Skill process failed (exit {proc.returncode})"}
