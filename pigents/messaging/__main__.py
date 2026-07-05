"""Unified gateway entrypoint (R8).

``pigents gateway --platform slack|telegram`` is the only way to start a
gateway; ``python -m pigents.messaging --platform ...`` reaches the same code.
The platform may also come from ``PIGENTS_GATEWAY_PLATFORM``; an explicit
``--platform`` flag wins.

Both platforms share the same lifecycle: modern loop signal handlers (R6) and
the unified no-identity behavior — warn + re-poll ``agent_bot_identities``
every 60 s, never exit, never idle silently.
"""
from __future__ import annotations

import argparse
import asyncio
import os


def run(platform: str | None = None) -> int:
    """Start the gateway for *platform* (or PIGENTS_GATEWAY_PLATFORM) and block."""
    if platform:
        os.environ["PIGENTS_GATEWAY_PLATFORM"] = platform

    from pigents.logging import setup_logging
    from pigents.settings import GatewaySettings

    settings = GatewaySettings()  # type: ignore[call-arg]  # env-driven
    setup_logging(settings.log_level)

    if settings.gateway_platform == "slack":
        from pigents.messaging.slack import amain
    else:
        from pigents.messaging.telegram import amain

    asyncio.run(amain(settings))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m pigents.messaging",
        description="Run a Pigents Slack or Telegram gateway process.",
    )
    parser.add_argument(
        "--platform",
        choices=["slack", "telegram"],
        default=None,
        help="overrides PIGENTS_GATEWAY_PLATFORM",
    )
    args = parser.parse_args(argv)
    return run(args.platform)


if __name__ == "__main__":
    raise SystemExit(main())
