"""R3 — cloud client: multi-block text extraction and typed error classification.

No network: the SDK client object inside AnthropicClient/OpenAIClient is
replaced with a mock. SDK exceptions are constructed with real httpx
request/response objects so subclass relationships behave exactly as in
production (NotFoundError/RateLimitError are APIStatusError subclasses and
must win the except-clause ordering).
"""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import anthropic
import httpx
import openai
import pytest

from pigents.llm.base import (
    CloudAPIError,
    CloudConnectionError,
    CloudEmptyResponseError,
    CloudModelNotFoundError,
    CloudRateLimitError,
)
from pigents.llm.cloud import AnthropicClient, OpenAIClient

pytestmark = pytest.mark.asyncio


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _http_response(status: int) -> httpx.Response:
    request = httpx.Request("POST", "https://api.example.invalid/v1/messages")
    return httpx.Response(status, request=request)


def _anthropic_message(*blocks, stop_reason: str = "end_turn") -> SimpleNamespace:
    return SimpleNamespace(
        content=list(blocks),
        stop_reason=stop_reason,
        usage=SimpleNamespace(input_tokens=10, output_tokens=5),
    )


def _text_block(text: str) -> SimpleNamespace:
    return SimpleNamespace(type="text", text=text)


def _tool_block() -> SimpleNamespace:
    return SimpleNamespace(type="tool_use", id="tu_1", name="t", input={})


def _make_anthropic(response=None, error=None) -> AnthropicClient:
    client = AnthropicClient(api_key="test-key")
    client._client = SimpleNamespace(
        messages=SimpleNamespace(
            create=AsyncMock(return_value=response, side_effect=error)
        )
    )
    return client


def _openai_response(content: str | None) -> SimpleNamespace:
    return SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=content))],
        usage=SimpleNamespace(total_tokens=42),
    )


def _make_openai(response=None, error=None) -> OpenAIClient:
    client = OpenAIClient(api_key="test-key")
    client._client = SimpleNamespace(
        chat=SimpleNamespace(
            completions=SimpleNamespace(
                create=AsyncMock(return_value=response, side_effect=error)
            )
        )
    )
    return client


# ---------------------------------------------------------------------------
# Text extraction (Anthropic)
# ---------------------------------------------------------------------------


async def test_anthropic_joins_all_text_blocks():
    client = _make_anthropic(
        _anthropic_message(_text_block("Hello "), _tool_block(), _text_block("world"))
    )
    text, tokens = await client.chat([{"role": "user", "content": "hi"}])
    assert text == "Hello world"
    assert tokens == 15


async def test_anthropic_empty_content_raises():
    client = _make_anthropic(_anthropic_message(stop_reason="max_tokens"))
    with pytest.raises(CloudEmptyResponseError, match="max_tokens"):
        await client.chat([{"role": "user", "content": "hi"}])


async def test_anthropic_only_tool_blocks_raises_empty():
    client = _make_anthropic(_anthropic_message(_tool_block()))
    with pytest.raises(CloudEmptyResponseError):
        await client.chat([{"role": "user", "content": "hi"}])


# ---------------------------------------------------------------------------
# Typed classification (Anthropic)
# ---------------------------------------------------------------------------


async def test_anthropic_not_found_classified():
    err = anthropic.NotFoundError(
        "model not found", response=_http_response(404), body=None
    )
    with pytest.raises(CloudModelNotFoundError):
        await _make_anthropic(error=err).chat([{"role": "user", "content": "hi"}])


async def test_anthropic_rate_limit_classified():
    err = anthropic.RateLimitError(
        "rate limited", response=_http_response(429), body=None
    )
    with pytest.raises(CloudRateLimitError):
        await _make_anthropic(error=err).chat([{"role": "user", "content": "hi"}])


async def test_anthropic_connection_error_classified():
    err = anthropic.APIConnectionError(
        request=httpx.Request("POST", "https://api.example.invalid")
    )
    with pytest.raises(CloudConnectionError):
        await _make_anthropic(error=err).chat([{"role": "user", "content": "hi"}])


async def test_anthropic_other_status_classified():
    err = anthropic.APIStatusError(
        "server error", response=_http_response(500), body=None
    )
    with pytest.raises(CloudAPIError):
        await _make_anthropic(error=err).chat([{"role": "user", "content": "hi"}])


async def test_anthropic_not_found_wins_over_api_status():
    """NotFoundError is an APIStatusError subclass — the specific class must win."""
    err = anthropic.NotFoundError(
        "model not found", response=_http_response(404), body=None
    )
    with pytest.raises(CloudModelNotFoundError) as excinfo:
        await _make_anthropic(error=err).chat([{"role": "user", "content": "hi"}])
    assert not isinstance(excinfo.value, CloudAPIError)


# ---------------------------------------------------------------------------
# OpenAI
# ---------------------------------------------------------------------------


async def test_openai_returns_text_and_tokens():
    client = _make_openai(_openai_response("Bonjour"))
    text, tokens = await client.chat([{"role": "user", "content": "hi"}])
    assert text == "Bonjour"
    assert tokens == 42


async def test_openai_empty_content_raises():
    client = _make_openai(_openai_response(None))
    with pytest.raises(CloudEmptyResponseError):
        await client.chat([{"role": "user", "content": "hi"}])


async def test_openai_not_found_classified():
    err = openai.NotFoundError(
        "model not found", response=_http_response(404), body=None
    )
    with pytest.raises(CloudModelNotFoundError):
        await _make_openai(error=err).chat([{"role": "user", "content": "hi"}])


async def test_openai_rate_limit_classified():
    err = openai.RateLimitError(
        "rate limited", response=_http_response(429), body=None
    )
    with pytest.raises(CloudRateLimitError):
        await _make_openai(error=err).chat([{"role": "user", "content": "hi"}])


async def test_openai_connection_error_classified():
    err = openai.APIConnectionError(
        request=httpx.Request("POST", "https://api.example.invalid")
    )
    with pytest.raises(CloudConnectionError):
        await _make_openai(error=err).chat([{"role": "user", "content": "hi"}])
