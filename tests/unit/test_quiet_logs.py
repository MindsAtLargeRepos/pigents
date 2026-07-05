"""T-C06 — quiet the logs: httpx INFO noise silenced at agent startup."""
from __future__ import annotations

import logging

from pigents.logging import setup_logging


def test_setup_logging_silences_httpx_info():
    setup_logging()
    assert logging.getLogger("httpx").level == logging.WARNING
    # Each request would otherwise log one INFO line — verify they're filtered.
    assert not logging.getLogger("httpx").isEnabledFor(logging.INFO)
