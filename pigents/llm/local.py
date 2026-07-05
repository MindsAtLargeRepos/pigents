from __future__ import annotations

import asyncio
import logging
from typing import Any

import ollama

from pigents.llm.base import LLMClient

logger = logging.getLogger(__name__)

# Client-side cap on a single local inference. A wedged Ollama otherwise holds
# the task until the 600 s board timeout (T-A05).
LOCAL_CALL_TIMEOUT_SECONDS = 120

# Default generation cap — ~4 tok/s on a Pi 4 means 256 tokens ≈ 64 s worst case.
# Overridden per agent by agents.local_max_tokens (T-A02).
DEFAULT_MAX_TOKENS = 256


class LocalLLMTimeout(Exception):
    """A local Ollama call exceeded LOCAL_CALL_TIMEOUT_SECONDS."""


class LocalLLMClient(LLMClient):
    def __init__(
        self,
        model: str = "gemma3:1b",
        host: str | None = None,
        max_tokens: int = DEFAULT_MAX_TOKENS,
    ) -> None:
        self._model = model
        self._host = host or "http://localhost:11434"
        self._client = ollama.AsyncClient(host=host)
        self._max_tokens = max_tokens

    def _options(self) -> dict[str, Any]:
        return {"num_predict": self._max_tokens, "num_ctx": 4096, "temperature": 0.7}

    async def complete(self, prompt: str) -> str:
        text, _ = await self.complete_with_usage(prompt)
        return text

    async def complete_with_usage(self, prompt: str) -> tuple[str, int]:
        try:
            response = await asyncio.wait_for(
                self._client.generate(
                    model=self._model,
                    prompt=prompt,
                    keep_alive=-1,
                    options=self._options(),
                ),
                timeout=LOCAL_CALL_TIMEOUT_SECONDS,
            )
        except TimeoutError as exc:
            raise LocalLLMTimeout(
                f"Local generate on {self._host} ({self._model}) exceeded "
                f"{LOCAL_CALL_TIMEOUT_SECONDS}s"
            ) from exc
        tokens = (response.prompt_eval_count or 0) + (response.eval_count or 0)
        return (response.response or "").strip(), tokens

    async def chat(self, messages: list[dict[str, Any]]) -> tuple[str, int]:
        try:
            response = await asyncio.wait_for(
                self._client.chat(
                    model=self._model,
                    messages=messages,
                    keep_alive=-1,
                    options=self._options(),
                ),
                timeout=LOCAL_CALL_TIMEOUT_SECONDS,
            )
        except TimeoutError as exc:
            raise LocalLLMTimeout(
                f"Local chat on {self._host} ({self._model}) exceeded "
                f"{LOCAL_CALL_TIMEOUT_SECONDS}s"
            ) from exc
        tokens = (response.prompt_eval_count or 0) + (response.eval_count or 0)
        return (response.message.content or "").strip(), tokens

    async def warmup(self) -> None:
        """Pre-load the model into Ollama VRAM so first inference has no cold-start delay.

        Sends a trivial generate with keep_alive=-1 (hold in VRAM indefinitely).
        Raises immediately if the model is not found — catching config mismatches
        at startup rather than on the first real user message.
        """
        logger.info("Warming up model '%s' on %s", self._model, self._host)
        response = await self._client.generate(
            model=self._model,
            prompt="hi",
            keep_alive=-1,
            options={"num_predict": 1},
        )
        logger.info(
            "Model '%s' loaded and ready (%d tokens)", self._model, response.eval_count or 0
        )

    @property
    def model(self) -> str:
        return self._model

    async def list_models(self, timeout: float = 10.0) -> list[str]:
        """Return the model names installed on this client's Ollama host."""
        result = await asyncio.wait_for(self._client.list(), timeout=timeout)
        return [m.model for m in result.models if m.model]

    async def health_check(self, timeout: float = 5.0) -> bool:
        try:
            await asyncio.wait_for(self._client.list(), timeout=timeout)
            return True
        except Exception:
            return False
