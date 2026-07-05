"""Centralized token estimation (R7).

One documented heuristic for the whole codebase: **tokens ≈ chars / divisor**,
default divisor 4, with coarse per-model-family adjustments. This is an
*estimate* used for context budgeting on Pi-class hardware — deliberately not
a real tokenizer, which would add a heavyweight dependency (and a per-model
vocabulary download) for a number that only gates prompt truncation.

If a model family routinely over/under-shoots its context window in practice,
tune its divisor here rather than sprinkling constants at call sites.
"""
from __future__ import annotations

import math

DEFAULT_CHARS_PER_TOKEN = 4.0

# Measured very roughly on English prose + light markdown. Matched by
# substring against the lowercased model name (e.g. "qwen2.5:1.5b" → "qwen").
MODEL_CHARS_PER_TOKEN: dict[str, float] = {
    "qwen": 3.6,
    "llama": 3.7,  # llama3 / tinyllama
    "gemma": 4.2,
    "claude": 3.8,
    "gpt": 4.0,
}


def chars_per_token(model: str | None = None) -> float:
    """Return the chars-per-token divisor for *model* (default when unknown)."""
    if model:
        lowered = model.lower()
        for family, divisor in MODEL_CHARS_PER_TOKEN.items():
            if family in lowered:
                return divisor
    return DEFAULT_CHARS_PER_TOKEN


def estimate_tokens(text: str, model: str | None = None) -> int:
    """Character-based token estimate for *text*, rounded up."""
    if not text:
        return 0
    return math.ceil(len(text) / chars_per_token(model))
