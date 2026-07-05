"""Application-level symmetric encryption for secrets at rest.

Values are encrypted with Fernet (AES-128-CBC + HMAC-SHA256) and stored with
an ``enc:v1:`` prefix so encrypted and plaintext values can never be confused.
The master key is read from the PIGENTS_MASTER_KEY environment variable at
call time so it is never written to disk or stored in Postgres.

Fail-closed contract:
- ``encrypt``/``decrypt`` raise :class:`MasterKeyMissingError` when no master
  key is configured. There is no plaintext fallback anywhere.
- ``decrypt`` raises ``ValueError`` on values without the ``enc:v1:`` prefix
  (nothing plaintext is ever silently passed through) and on wrong-key or
  corrupted ciphertext.

Generate a master key with ``pigents init`` (or ``generate_key()`` here).
"""
from __future__ import annotations

import os

from cryptography.fernet import Fernet, InvalidToken

ENC_PREFIX = "enc:v1:"


class MasterKeyMissingError(RuntimeError):
    """PIGENTS_MASTER_KEY is not configured but a secret operation needs it."""

    def __init__(self) -> None:
        super().__init__(
            "PIGENTS_MASTER_KEY is not set. Generate one with `pigents init` "
            "and export it before storing or reading secrets."
        )


def _get_fernet() -> Fernet:
    key = os.environ.get("PIGENTS_MASTER_KEY", "")
    if not key:
        raise MasterKeyMissingError()
    return Fernet(key.encode())


def is_encrypted(value: str) -> bool:
    """True if the value carries the ``enc:v1:`` prefix."""
    return value.startswith(ENC_PREFIX)


def encrypt(plaintext: str) -> str:
    """Encrypt plaintext with PIGENTS_MASTER_KEY. Returns ``enc:v1:<fernet>``."""
    return ENC_PREFIX + _get_fernet().encrypt(plaintext.encode()).decode()


def decrypt(stored: str) -> str:
    """Decrypt an ``enc:v1:``-prefixed value with PIGENTS_MASTER_KEY.

    Raises MasterKeyMissingError when no key is configured, ValueError when
    the value has no ``enc:v1:`` prefix or was not produced by the current key.
    """
    if not is_encrypted(stored):
        raise ValueError(
            "Value is not an enc:v1: token — refusing to treat stored data as "
            "plaintext. Re-save the secret with a master key configured."
        )
    token = stored.removeprefix(ENC_PREFIX)
    try:
        return _get_fernet().decrypt(token.encode()).decode()
    except InvalidToken as exc:
        raise ValueError("Decryption failed — wrong key or corrupted ciphertext") from exc


def generate_key() -> str:
    """Generate a fresh Fernet key suitable for PIGENTS_MASTER_KEY."""
    return Fernet.generate_key().decode()
