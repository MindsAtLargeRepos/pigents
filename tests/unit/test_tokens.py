"""R7 — centralized token estimation and the 60 s instruction cache TTL."""
from __future__ import annotations

import pigents.agent.instructions as instr_module
from pigents.llm.tokens import (
    DEFAULT_CHARS_PER_TOKEN,
    MODEL_CHARS_PER_TOKEN,
    chars_per_token,
    estimate_tokens,
)


def test_default_divisor_is_four_chars_per_token():
    assert estimate_tokens("a" * 400) == 100


def test_rounds_up():
    assert estimate_tokens("abc") == 1
    assert estimate_tokens("abcde") == 2


def test_empty_string_is_zero_tokens():
    assert estimate_tokens("") == 0


def test_unknown_model_uses_default_divisor():
    assert chars_per_token("some-exotic-model") == DEFAULT_CHARS_PER_TOKEN
    assert estimate_tokens("a" * 400, model="some-exotic-model") == 100


def test_model_family_matched_by_substring():
    # e.g. the default local model "qwen2.5:1.5b" must hit the "qwen" divisor.
    assert chars_per_token("qwen2.5:1.5b") == MODEL_CHARS_PER_TOKEN["qwen"]
    assert chars_per_token("claude-sonnet-4-6") == MODEL_CHARS_PER_TOKEN["claude"]
    assert chars_per_token("TinyLlama") == MODEL_CHARS_PER_TOKEN["llama"]


def test_model_divisor_changes_estimate():
    text = "a" * 360
    assert estimate_tokens(text, model="qwen2.5:1.5b") == 100  # 360 / 3.6
    assert estimate_tokens(text) == 90  # 360 / 4


def test_instruction_cache_ttl_is_60s():
    """R7: dashboard instruction edits must propagate within one minute."""
    assert instr_module._CACHE_TTL == 60.0
