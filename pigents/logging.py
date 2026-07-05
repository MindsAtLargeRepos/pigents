"""Shared logging setup for every Pigents process."""
from __future__ import annotations

import logging


def setup_logging(level: str = "INFO") -> None:
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    # httpx logs one INFO line per request — the 60 s Ollama health check alone
    # would drown real signal (task latencies, escalations) in noise.
    logging.getLogger("httpx").setLevel(logging.WARNING)
