from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any


class CloudLLMError(Exception):
    """Base for classified cloud-provider failures (R3).

    Cloud clients map their SDK's typed exceptions onto this hierarchy so
    callers never have to substring-match provider error strings.
    """


class CloudModelNotFoundError(CloudLLMError):
    """The configured cloud model does not exist / is not accessible (HTTP 404)."""


class CloudRateLimitError(CloudLLMError):
    """The provider rate-limited the request after the SDK's own retries (HTTP 429)."""


class CloudConnectionError(CloudLLMError):
    """The provider API could not be reached (DNS, TLS, timeout, network)."""


class CloudAPIError(CloudLLMError):
    """Any other non-success API status from the provider."""


class CloudEmptyResponseError(CloudLLMError):
    """The provider returned a well-formed response containing no text."""


class LLMClient(ABC):
    @abstractmethod
    async def complete(self, prompt: str) -> str: ...

    async def complete_with_usage(self, prompt: str) -> tuple[str, int]:
        """Returns (text, total_tokens). Override to return real counts."""
        return await self.complete(prompt), 0

    @abstractmethod
    async def chat(self, messages: list[dict[str, Any]]) -> tuple[str, int]:
        """Chat-format completion. Returns (text, total_tokens).

        *messages* is a list of {"role": "system"|"user"|"assistant", "content": str}.
        An optional single system message must be first; implementations map it to
        their provider's native system mechanism.
        """
        ...
