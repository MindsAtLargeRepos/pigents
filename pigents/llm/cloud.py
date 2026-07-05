from __future__ import annotations

from typing import Any

import anthropic
import openai

from pigents.llm.base import (
    CloudAPIError,
    CloudConnectionError,
    CloudEmptyResponseError,
    CloudModelNotFoundError,
    CloudRateLimitError,
    LLMClient,
)

# Client-side limits for cloud calls (T-A05): the SDKs handle bounded retries
# with backoff; the timeout keeps a hung request from holding a task open.
CLOUD_TIMEOUT_SECONDS = 60.0
CLOUD_MAX_RETRIES = 2
CLOUD_MAX_TOKENS = 4096


def _split_system(messages: list[dict[str, Any]]) -> tuple[str | None, list[dict[str, Any]]]:
    """Split an optional leading system message from the chat list."""
    if messages and messages[0].get("role") == "system":
        return messages[0]["content"], messages[1:]
    return None, messages


class AnthropicClient(LLMClient):
    def __init__(self, api_key: str, model: str = "claude-sonnet-4-6") -> None:
        self._client = anthropic.AsyncAnthropic(
            api_key=api_key,
            timeout=CLOUD_TIMEOUT_SECONDS,
            max_retries=CLOUD_MAX_RETRIES,
        )
        self._model = model

    async def complete(self, prompt: str) -> str:
        text, _ = await self.complete_with_usage(prompt)
        return text

    async def complete_with_usage(self, prompt: str) -> tuple[str, int]:
        return await self.chat([{"role": "user", "content": prompt}])

    async def chat(self, messages: list[dict[str, Any]]) -> tuple[str, int]:
        system, chat_messages = _split_system(messages)
        kwargs: dict[str, Any] = {
            "model": self._model,
            "max_tokens": CLOUD_MAX_TOKENS,
            "messages": chat_messages,
        }
        if system:
            kwargs["system"] = system
        # R3: classify by the SDK's typed exceptions only — never by message
        # text. NotFoundError/RateLimitError are APIStatusError subclasses, so
        # they must be caught first.
        try:
            message = await self._client.messages.create(**kwargs)
        except anthropic.NotFoundError as exc:
            raise CloudModelNotFoundError(
                f"Anthropic model {self._model!r} not found"
            ) from exc
        except anthropic.RateLimitError as exc:
            raise CloudRateLimitError("Anthropic rate limit exceeded") from exc
        except anthropic.APIConnectionError as exc:
            raise CloudConnectionError(f"Cannot reach Anthropic API: {exc}") from exc
        except anthropic.APIStatusError as exc:
            raise CloudAPIError(
                f"Anthropic API returned status {exc.status_code}"
            ) from exc

        # R3: a response may contain multiple content blocks (and non-text
        # blocks) — join every text block instead of assuming content[0].
        text = "".join(b.text for b in message.content if b.type == "text")
        if not text:
            raise CloudEmptyResponseError(
                f"Anthropic returned no text content for model {self._model!r} "
                f"(stop_reason={message.stop_reason!r})"
            )
        tokens = message.usage.input_tokens + message.usage.output_tokens
        return text, tokens


class OpenAIClient(LLMClient):
    def __init__(self, api_key: str, model: str = "gpt-4o") -> None:
        self._client = openai.AsyncOpenAI(
            api_key=api_key,
            timeout=CLOUD_TIMEOUT_SECONDS,
            max_retries=CLOUD_MAX_RETRIES,
        )
        self._model = model

    async def complete(self, prompt: str) -> str:
        text, _ = await self.complete_with_usage(prompt)
        return text

    async def complete_with_usage(self, prompt: str) -> tuple[str, int]:
        return await self.chat([{"role": "user", "content": prompt}])

    async def chat(self, messages: list[dict[str, Any]]) -> tuple[str, int]:
        # OpenAI accepts the system message inline in the messages list.
        try:
            response = await self._client.chat.completions.create(
                model=self._model,
                messages=messages,  # type: ignore[arg-type]
                max_tokens=CLOUD_MAX_TOKENS,
            )
        except openai.NotFoundError as exc:
            raise CloudModelNotFoundError(
                f"OpenAI model {self._model!r} not found"
            ) from exc
        except openai.RateLimitError as exc:
            raise CloudRateLimitError("OpenAI rate limit exceeded") from exc
        except openai.APIConnectionError as exc:
            raise CloudConnectionError(f"Cannot reach OpenAI API: {exc}") from exc
        except openai.APIStatusError as exc:
            raise CloudAPIError(
                f"OpenAI API returned status {exc.status_code}"
            ) from exc

        text = response.choices[0].message.content or "" if response.choices else ""
        if not text:
            raise CloudEmptyResponseError(
                f"OpenAI returned no text content for model {self._model!r}"
            )
        tokens = response.usage.total_tokens if response.usage else 0
        return text, tokens


def build_cloud_client(provider: str, model: str, api_key: str) -> LLMClient:
    if provider == "anthropic":
        return AnthropicClient(api_key=api_key, model=model)
    if provider == "openai":
        return OpenAIClient(api_key=api_key, model=model)
    raise ValueError(f"Unknown cloud provider: {provider!r}")
