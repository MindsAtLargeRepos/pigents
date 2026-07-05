"""Graceful-shutdown signal wiring shared by agent and gateway processes (R6).

Replaces the deprecated ``asyncio.get_event_loop()`` + ``signal.signal``
pattern: handlers are registered on the *running* loop, so they fire on the
loop thread and can set asyncio primitives directly.
"""
from __future__ import annotations

import asyncio
import logging
import signal

logger = logging.getLogger(__name__)


def install_signal_handlers(shutdown: asyncio.Event) -> None:
    """Set *shutdown* on SIGTERM/SIGINT. Must be called with a running loop.

    Falls back to ``signal.signal`` on platforms where the loop does not
    support ``add_signal_handler`` (e.g. Windows).
    """
    loop = asyncio.get_running_loop()

    def _handle(signum: int) -> None:
        logger.info("Received signal %d — initiating graceful shutdown", signum)
        shutdown.set()

    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(sig, _handle, sig)
        except (NotImplementedError, RuntimeError):
            signal.signal(
                sig,
                lambda signum, _frame: loop.call_soon_threadsafe(_handle, signum),
            )
