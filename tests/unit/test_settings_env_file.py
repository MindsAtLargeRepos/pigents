"""PIGENTS_ENV_FILE — .env loading override (zero-infra)."""
from __future__ import annotations

from pigents.settings import _env_file_path


def test_defaults_to_cwd_dotenv(monkeypatch):
    monkeypatch.delenv("PIGENTS_ENV_FILE", raising=False)
    assert _env_file_path() == ".env"


def test_custom_path(monkeypatch):
    monkeypatch.setenv("PIGENTS_ENV_FILE", "/etc/pigents/.env")
    assert _env_file_path() == "/etc/pigents/.env"


def test_empty_disables_dotenv(monkeypatch):
    monkeypatch.setenv("PIGENTS_ENV_FILE", "")
    assert _env_file_path() is None
