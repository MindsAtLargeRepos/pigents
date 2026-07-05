"""Shared test-session guards (applies to unit and integration suites).

Suite layout
------------
- ``tests/unit/`` — zero-infrastructure tests: no Postgres, no Ollama, no
  network. ``pytest tests/unit`` must pass on a bare checkout.
- ``tests/integration/`` — tests that need a real Postgres (and, for a few
  marked modules, a local Ollama). Start the database with
  ``docker compose -f docker-compose.test.yml up -d`` or point
  ``PIGENTS_TEST_DATABASE_URL`` at your own instance. All database fixtures
  live in ``tests/integration/conftest.py``.
"""
from __future__ import annotations

import os

# A quickstart-generated .env in the repo root must never leak into the test
# suite — disable .env loading before any pigents module is imported
# (pigents.settings reads PIGENTS_ENV_FILE at import time).
os.environ.setdefault("PIGENTS_ENV_FILE", "")
