"""Ollama node probing for the dashboard: installed models + reachability."""
from __future__ import annotations

import asyncio
import time

import ollama as _ollama

_FALLBACK_LOCAL_MODELS: list[str] = [
    "gemma3:1b",
    "qwen2.5:1.5b",
    "qwen2.5:3b",
    "llama3.2:1b",
    "llama3.2:3b",
    "mistral:7b",
]


async def fetch_installed_models(host: str | None) -> list[str] | None:
    """Return sorted model names actually installed on the given Ollama host.

    Returns None when the host is unset or unreachable — callers that need a
    hard answer (validation, T-C04) must treat None as "could not verify".
    """
    if not host:
        return None
    try:
        client = _ollama.AsyncClient(host=host)
        result = await asyncio.wait_for(client.list(), timeout=5.0)
        return sorted(m.model for m in result.models if m.model)
    except Exception:
        return None


async def fetch_ollama_models(host: str | None) -> list[str]:
    """Return sorted model names available on the given Ollama host.

    Falls back to _FALLBACK_LOCAL_MODELS if the host is unset or unreachable.
    """
    models = await fetch_installed_models(host)
    return models if models else _FALLBACK_LOCAL_MODELS


# T-E03: per-node Ollama reachability for the overview cluster strip. A 2 s
# probe with a 30 s cache so the every-30s strip refresh never blocks on a dead
# node and never hammers a live one.
_OLLAMA_REACH_TTL = 30.0
_reach_cache: dict[str, tuple[float, bool]] = {}


async def ollama_reachable(host: str) -> bool:
    """True if the Ollama host answered /api/tags within 2 s (cached 30 s)."""
    now = time.monotonic()
    cached = _reach_cache.get(host)
    if cached is not None and now - cached[0] < _OLLAMA_REACH_TTL:
        return cached[1]
    ok = False
    try:
        client = _ollama.AsyncClient(host=host)
        await asyncio.wait_for(client.list(), timeout=2.0)
        ok = True
    except Exception:
        ok = False
    _reach_cache[host] = (now, ok)
    return ok
