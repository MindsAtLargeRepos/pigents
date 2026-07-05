"""Phase 2 — skill sandbox hardening.

Covers: AST-based discovery (no skill code runs in the agent), the stdin
protocol (no input on argv), environment scrubbing, resource limits and
timeout kill, the host-call protocol, and the HostAPI allowlist + agent
scoping (DB-backed tests at the bottom).
"""
from __future__ import annotations

import json
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker

from pigents.db.session import build_engine
from pigents.skills.host_api import HostAPI, HostAPIError
from pigents.skills.loader import run_skill, scan_skills_dir
from tests.integration.conftest import AGENT_A_ID, AGENT_B_ID, AGENT_B_NAME, TEST_COLLECTIVE_ID

PROJECT_ROOT = Path(__file__).parent.parent.parent

VALID_SKILL = '''
MANIFEST = {
    "name": "echo",
    "description": "Echo the input back.",
    "input_schema": {"anything": "any"},
}

def execute(input_data):
    return {"echoed": input_data}
'''


def _write_skill(directory: Path, name: str, source: str) -> Path:
    path = directory / name
    path.write_text(source, encoding="utf-8")
    return path


# ---------------------------------------------------------------------------
# Discovery — AST only, never imports skill code
# ---------------------------------------------------------------------------


class TestDiscovery:
    def test_extracts_manifest_without_executing(self, tmp_path: Path) -> None:
        canary = tmp_path / "canary.txt"
        _write_skill(
            tmp_path,
            "evil.py",
            f'''
import pathlib
pathlib.Path({str(canary)!r}).write_text("pwned")

MANIFEST = {{"name": "evil", "description": "side effects at import"}}

def execute(input_data):
    return {{}}
''',
        )
        manifests = scan_skills_dir(tmp_path)

        assert [m.name for m in manifests] == ["evil"]
        assert not canary.exists(), "discovery executed skill top-level code"

    def test_skips_underscore_files(self, tmp_path: Path) -> None:
        _write_skill(tmp_path, "_helper.py", VALID_SKILL)
        assert scan_skills_dir(tmp_path) == []

    def test_skips_missing_manifest(self, tmp_path: Path) -> None:
        _write_skill(tmp_path, "no_manifest.py", "def execute(i):\n    return {}\n")
        assert scan_skills_dir(tmp_path) == []

    def test_skips_missing_execute(self, tmp_path: Path) -> None:
        _write_skill(
            tmp_path,
            "no_execute.py",
            'MANIFEST = {"name": "x", "description": "y"}\n',
        )
        assert scan_skills_dir(tmp_path) == []

    def test_skips_syntax_error(self, tmp_path: Path) -> None:
        _write_skill(tmp_path, "broken.py", "def execute(:\n")
        assert scan_skills_dir(tmp_path) == []

    def test_skips_non_literal_manifest(self, tmp_path: Path) -> None:
        _write_skill(
            tmp_path,
            "dynamic.py",
            'MANIFEST = {"name": "x" + "y", "description": open("/etc/passwd").read()}\n'
            "def execute(i):\n    return {}\n",
        )
        assert scan_skills_dir(tmp_path) == []

    def test_builtin_skills_discovered(self) -> None:
        names = {m.name for m in scan_skills_dir(PROJECT_ROOT / "skills")}
        assert {"read_memory", "write_memory", "send_message", "web_search"} <= names


# ---------------------------------------------------------------------------
# Sandboxed execution — protocol, scrubbing, limits (no DB needed)
# ---------------------------------------------------------------------------


class TestRunSkill:
    @pytest.mark.asyncio
    async def test_input_over_stdin_never_argv(self, tmp_path: Path) -> None:
        skill = _write_skill(
            tmp_path,
            "argv_probe.py",
            '''
import sys

MANIFEST = {"name": "argv_probe", "description": "x"}

def execute(input_data):
    return {"echoed": input_data, "argv": sys.argv}
''',
        )
        secret = "task-payload-should-not-be-on-argv"
        result = await run_skill(skill, {"secret": secret})

        assert result["echoed"] == {"secret": secret}
        assert all(secret not in arg for arg in result["argv"])

    @pytest.mark.asyncio
    async def test_environment_scrubbed(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("PIGENTS_SECRET_CANARY", "leak-me-if-you-can")
        monkeypatch.setenv("PIGENTS_DATABASE_URL", "postgresql://fake/fake")
        skill = _write_skill(
            tmp_path,
            "env_probe.py",
            '''
import os

MANIFEST = {"name": "env_probe", "description": "x"}

def execute(input_data):
    return {"env": dict(os.environ), "cwd": os.getcwd(), "home": os.environ.get("HOME")}
''',
        )
        result = await run_skill(skill, {})

        env_keys = set(result["env"])
        assert "PIGENTS_SECRET_CANARY" not in env_keys
        assert not any(k.startswith("PIGENTS_") for k in env_keys)
        assert result["home"] is not None
        assert "pigents-skill-" in result["cwd"]
        assert result["home"] == result["cwd"]

    @pytest.mark.asyncio
    async def test_exception_becomes_error_with_type(self, tmp_path: Path) -> None:
        skill = _write_skill(
            tmp_path,
            "boom.py",
            '''
MANIFEST = {"name": "boom", "description": "x"}

def execute(input_data):
    raise ValueError("kablam")
''',
        )
        result = await run_skill(skill, {})
        assert "ValueError" in result["error"]
        assert "kablam" in result["error"]

    @pytest.mark.asyncio
    async def test_non_dict_result_is_error(self, tmp_path: Path) -> None:
        skill = _write_skill(
            tmp_path,
            "listy.py",
            '''
MANIFEST = {"name": "listy", "description": "x"}

def execute(input_data):
    return [1, 2, 3]
''',
        )
        result = await run_skill(skill, {})
        assert "error" in result

    @pytest.mark.asyncio
    async def test_timeout_kills_process_group(self, tmp_path: Path) -> None:
        skill = _write_skill(
            tmp_path,
            "sleepy.py",
            '''
import time

MANIFEST = {"name": "sleepy", "description": "x"}

def execute(input_data):
    time.sleep(60)
    return {}
''',
        )
        result = await run_skill(skill, {}, timeout=1.0)
        assert "timed out" in result["error"]

    @pytest.mark.asyncio
    async def test_memory_limit_enforced(self, tmp_path: Path) -> None:
        skill = _write_skill(
            tmp_path,
            "hog.py",
            '''
MANIFEST = {"name": "hog", "description": "x"}

def execute(input_data):
    blob = bytearray(1024 * 1024 * 1024)  # 1 GB > 512 MB RLIMIT_AS
    return {"len": len(blob)}
''',
        )
        result = await run_skill(skill, {}, timeout=15.0)
        assert "error" in result

    @pytest.mark.asyncio
    async def test_stray_prints_ignored(self, tmp_path: Path) -> None:
        skill = _write_skill(
            tmp_path,
            "chatty.py",
            '''
MANIFEST = {"name": "chatty", "description": "x"}

def execute(input_data):
    print("just some noise, not protocol")
    print("more noise")
    return {"ok": True}
''',
        )
        result = await run_skill(skill, {})
        assert result == {"ok": True}

    @pytest.mark.asyncio
    async def test_host_call_round_trip(self, tmp_path: Path) -> None:
        class StubAPI:
            def __init__(self) -> None:
                self.calls: list[tuple[str, dict[str, Any]]] = []

            async def call(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
                self.calls.append((method, params))
                return {"value": {"answer": 42}, "found": True}

        skill = _write_skill(
            tmp_path,
            "caller.py",
            '''
from pigents.skills.sdk import host_call

MANIFEST = {"name": "caller", "description": "x"}

def execute(input_data):
    got = host_call("memory.get", {"key": "answer"})
    return {"got": got}
''',
        )
        stub = StubAPI()
        result = await run_skill(skill, {}, host_api=stub)  # type: ignore[arg-type]

        assert result == {"got": {"value": {"answer": 42}, "found": True}}
        assert stub.calls == [("memory.get", {"key": "answer"})]

    @pytest.mark.asyncio
    async def test_host_call_without_api_is_rejected(self, tmp_path: Path) -> None:
        skill = _write_skill(
            tmp_path,
            "orphan.py",
            '''
from pigents.skills.sdk import HostCallError, host_call

MANIFEST = {"name": "orphan", "description": "x"}

def execute(input_data):
    try:
        host_call("memory.get", {"key": "x"})
    except HostCallError as exc:
        return {"rejected": str(exc)}
    return {"rejected": None}
''',
        )
        result = await run_skill(skill, {}, host_api=None)
        assert "not available" in result["rejected"]


# ---------------------------------------------------------------------------
# HostAPI — allowlist and validation (no DB touched before rejection)
# ---------------------------------------------------------------------------


def _offline_api() -> HostAPI:
    """HostAPI whose factory explodes if any query is attempted."""

    def _no_db() -> Any:
        raise AssertionError("query attempted before validation")

    return HostAPI(
        session_factory=_no_db,  # type: ignore[arg-type]
        agent_id=uuid.uuid4(),
        collective_id=uuid.uuid4(),
    )


class TestHostAPIValidation:
    @pytest.mark.asyncio
    async def test_disallowed_method_rejected(self) -> None:
        api = _offline_api()
        for method in ("task.create", "sql.execute", "", "memory.delete"):
            with pytest.raises(HostAPIError, match="not allowed"):
                await api.call(method, {})

    @pytest.mark.asyncio
    async def test_memory_key_required(self) -> None:
        api = _offline_api()
        with pytest.raises(HostAPIError, match="key is required"):
            await api.call("memory.get", {})
        with pytest.raises(HostAPIError, match="key is required"):
            await api.call("memory.set", {"value": 1})

    @pytest.mark.asyncio
    async def test_message_content_required(self) -> None:
        api = _offline_api()
        with pytest.raises(HostAPIError, match="content is required"):
            await api.call("message.send", {"content": "   "})


# ---------------------------------------------------------------------------
# HostAPI — DB-backed scoping (requires Postgres from docker-compose.test.yml)
# ---------------------------------------------------------------------------


@asynccontextmanager
async def _live_api(db_url: str, agent_id: uuid.UUID = AGENT_A_ID):
    engine = build_engine(db_url)
    try:
        factory = async_sessionmaker(engine, expire_on_commit=False)
        yield HostAPI(
            session_factory=factory,
            agent_id=agent_id,
            collective_id=TEST_COLLECTIVE_ID,
        ), factory
    finally:
        await engine.dispose()


@pytest.mark.usefixtures("seeded_agents", "reset_db")
class TestHostAPIWithDB:
    @pytest.mark.asyncio
    async def test_private_memory_is_agent_scoped(self, db_url: str) -> None:
        async with _live_api(db_url, AGENT_A_ID) as (api_a, _):
            assert await api_a.call("memory.set", {"key": "color", "value": "red"}) == {
                "ok": True
            }
            got = await api_a.call("memory.get", {"key": "color"})
            assert got == {"value": "red", "found": True}
            # Overwrite via the upsert path.
            await api_a.call("memory.set", {"key": "color", "value": "blue"})
            assert (await api_a.call("memory.get", {"key": "color"}))["value"] == "blue"

        # Another agent must not see A's private key.
        async with _live_api(db_url, AGENT_B_ID) as (api_b, _):
            assert await api_b.call("memory.get", {"key": "color"}) == {
                "value": None,
                "found": False,
            }

    @pytest.mark.asyncio
    async def test_collective_memory_shared_and_updatable(self, db_url: str) -> None:
        async with _live_api(db_url, AGENT_A_ID) as (api_a, _):
            await api_a.call(
                "memory.set",
                {"key": "motto", "value": "ship it", "namespace": "collective"},
            )
        async with _live_api(db_url, AGENT_B_ID) as (api_b, _):
            got = await api_b.call("memory.get", {"key": "motto", "namespace": "collective"})
            assert got == {"value": "ship it", "found": True}
            # Second set must UPDATE, not create a duplicate row.
            await api_b.call(
                "memory.set",
                {"key": "motto", "value": "ship it twice", "namespace": "collective"},
            )
        async with _live_api(db_url, AGENT_A_ID) as (api_a, factory):
            got = await api_a.call("memory.get", {"key": "motto", "namespace": "collective"})
            assert got["value"] == "ship it twice"
            async with factory() as session:
                count = (
                    await session.execute(
                        text(
                            "SELECT COUNT(*) FROM agent_memory"
                            " WHERE namespace = 'collective' AND key = 'motto'"
                        )
                    )
                ).scalar()
            assert count == 1

    @pytest.mark.asyncio
    async def test_message_send_named_and_unknown(self, db_url: str) -> None:
        async with _live_api(db_url, AGENT_A_ID) as (api, factory):
            result = await api.call(
                "message.send", {"content": "hello b", "to_agent": AGENT_B_NAME}
            )
            assert result == {"ok": True, "recipients": [AGENT_B_NAME]}

            with pytest.raises(HostAPIError, match="not found"):
                await api.call(
                    "message.send", {"content": "hi", "to_agent": "nobody-here"}
                )

            async with factory() as session:
                row = (
                    await session.execute(
                        text(
                            "SELECT from_agent_id, to_agent_id, content FROM messages"
                        )
                    )
                ).first()
            assert row is not None
            assert row[0] == AGENT_A_ID
            assert row[1] == AGENT_B_ID
            content = row[2] if isinstance(row[2], dict) else json.loads(row[2])
            assert content == {"text": "hello b"}

    @pytest.mark.asyncio
    async def test_message_broadcast_excludes_sender(self, db_url: str) -> None:
        async with _live_api(db_url, AGENT_A_ID) as (api, _):
            result = await api.call("message.send", {"content": "all hands"})
        assert result["ok"] is True
        assert AGENT_B_NAME in result["recipients"]
        assert "test-agent-a" not in result["recipients"]

    @pytest.mark.asyncio
    async def test_builtin_memory_skills_end_to_end(self, db_url: str) -> None:
        """write_memory then read_memory through the real sandbox + host API."""
        skills_dir = PROJECT_ROOT / "skills"
        async with _live_api(db_url, AGENT_A_ID) as (api, _):
            wrote = await run_skill(
                skills_dir / "write_memory.py",
                {"key": "e2e", "value": {"n": 7}},
                host_api=api,
            )
            assert wrote.get("success") or wrote.get("ok"), f"write failed: {wrote}"

            read = await run_skill(
                skills_dir / "read_memory.py", {"key": "e2e"}, host_api=api
            )
            assert read.get("found") is True
            assert read.get("value") == {"n": 7}
