"""`pigents init` — .env generation (zero-infra: no DB, no Docker).

The bcrypt hash must be single-quoted in the generated file: docker compose
interpolates `$VAR` sequences inside env files, which would otherwise swallow
the salt+hash portion of `$2b$12$…` and silently break admin login.
"""
from __future__ import annotations

import stat

import bcrypt
import pytest

from pigents.cli import main


@pytest.fixture
def env_file(tmp_path, monkeypatch):
    out = tmp_path / ".env"
    monkeypatch.setenv("PIGENTS_INIT_ADMIN_PASSWORD", "s3cret-admin")
    with pytest.raises(SystemExit) as exc:
        main(["init", "--output", str(out), "--non-interactive"])
    assert exc.value.code == 0
    return out


def _parse_dotenv(text: str) -> dict[str, str]:
    values = {}
    for line in text.splitlines():
        if not line or line.startswith("#"):
            continue
        key, _, value = line.partition("=")
        # Mimic dotenv readers (python-dotenv, docker compose): matching
        # single quotes wrap a literal value.
        if len(value) >= 2 and value[0] == value[-1] == "'":
            value = value[1:-1]
        values[key] = value
    return values


def test_init_writes_0600_with_all_required_keys(env_file):
    assert stat.S_IMODE(env_file.stat().st_mode) == 0o600
    values = _parse_dotenv(env_file.read_text())
    for key in (
        "POSTGRES_PASSWORD",
        "PIGENTS_DATABASE_URL",
        "PIGENTS_MASTER_KEY",
        "PIGENTS_SESSION_SECRET",
        "PIGENTS_ADMIN_PASSWORD_HASH",
    ):
        assert values[key], f"{key} missing or empty"
    assert values["POSTGRES_PASSWORD"] in values["PIGENTS_DATABASE_URL"]


def test_init_admin_hash_is_quoted_and_compose_safe(env_file):
    raw_line = next(
        line
        for line in env_file.read_text().splitlines()
        if line.startswith("PIGENTS_ADMIN_PASSWORD_HASH=")
    )
    raw_value = raw_line.partition("=")[2]
    assert raw_value.startswith("'") and raw_value.endswith("'"), (
        "bcrypt hash must be single-quoted to survive docker compose "
        "env-file interpolation"
    )
    hash_value = _parse_dotenv(env_file.read_text())["PIGENTS_ADMIN_PASSWORD_HASH"]
    assert bcrypt.checkpw(b"s3cret-admin", hash_value.encode())
    # No other generated value may contain `$` (they would need quoting too).
    for key, value in _parse_dotenv(env_file.read_text()).items():
        if key != "PIGENTS_ADMIN_PASSWORD_HASH":
            assert "$" not in value, f"{key} contains $ but is not quoted"


def test_init_refuses_to_overwrite_without_force(env_file, monkeypatch):
    before = env_file.read_text()
    with pytest.raises(SystemExit) as exc:
        main(["init", "--output", str(env_file), "--non-interactive"])
    assert exc.value.code == 1
    assert env_file.read_text() == before

    with pytest.raises(SystemExit) as exc:
        main(["init", "--output", str(env_file), "--non-interactive", "--force"])
    assert exc.value.code == 0
    assert env_file.read_text() != before
