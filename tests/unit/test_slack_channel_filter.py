"""P9-04/P9-11 — unit tests for SlackGateway._make_inbound_handler and _client_for.

Tests that:
- The handler routes inbound DMs to the bound agent_id via target_agent_id (no prefix parsing).
- Bot messages (bot_id set) are always dropped.
- System subtypes (edits, deletes, joins) are always dropped.
- Two handlers for different agents each route to their own agent_id.
- _client_for() returns the correct client for a given from_agent_id (outbound delivery, P9-11b).
- _client_for() falls back to any available client when agent has no registered app.
- _client_for() returns None when no apps are loaded.
"""
from __future__ import annotations

import asyncio
import uuid
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, MagicMock, patch

if TYPE_CHECKING:
    from pigents.messaging.slack import SlackGateway


def _make_gateway() -> SlackGateway:
    from pigents.messaging.slack import SlackGateway

    gw = SlackGateway.__new__(SlackGateway)
    gw._db_dsn = "postgresql+asyncpg://test"
    gw._collective_id = uuid.uuid4()
    gw._mirror_channel = None
    gw._apps = {}
    gw._handlers = []
    gw._shutdown = asyncio.Event()
    gw._engine = MagicMock()
    gw._session_factory = MagicMock()
    return gw


def _make_event(channel: str, text: str = "hello") -> dict:
    return {
        "event": {
            "type": "message",
            "text": text,
            "channel": channel,
            "ts": "1234567890.000001",
        }
    }


def _attach_mock_session(gw) -> None:  # type: ignore[no-untyped-def]
    mock_session = AsyncMock()
    mock_session.__aenter__ = AsyncMock(return_value=mock_session)
    mock_session.__aexit__ = AsyncMock(return_value=False)
    gw._session_factory = MagicMock(return_value=mock_session)


class TestInboundHandler:
    def test_routes_dm_to_bound_agent(self) -> None:
        """Inbound DM is routed to the agent bound to the handler via target_agent_id."""
        gw = _make_gateway()
        agent_id = uuid.uuid4()
        handler = gw._make_inbound_handler(agent_id)
        routed: list[dict] = []

        async def fake_route(**kwargs) -> list:  # type: ignore[type-arg]
            routed.append(kwargs)
            return []

        _attach_mock_session(gw)
        with patch("pigents.messaging.slack.route_human_message", side_effect=fake_route):
            asyncio.run(handler(_make_event("D_CHANNEL")))

        assert len(routed) == 1
        assert routed[0]["target_agent_id"] == agent_id
        assert routed[0]["platform_chat_id"] == "D_CHANNEL"

    def test_bot_message_ignored(self) -> None:
        """Messages with bot_id set are always dropped regardless of agent binding."""
        gw = _make_gateway()
        agent_id = uuid.uuid4()
        handler = gw._make_inbound_handler(agent_id)
        routed: list[dict] = []

        async def fake_route(**kwargs) -> list:  # type: ignore[type-arg]
            routed.append(kwargs)
            return []

        body = {"event": {"text": "hi", "channel": "D_CHANNEL", "bot_id": "B123"}}
        with patch("pigents.messaging.slack.route_human_message", side_effect=fake_route):
            asyncio.run(handler(body))

        assert routed == []

    def test_subtype_message_ignored(self) -> None:
        """Messages with subtype (edits, joins, etc.) are always dropped."""
        gw = _make_gateway()
        agent_id = uuid.uuid4()
        handler = gw._make_inbound_handler(agent_id)
        routed: list[dict] = []

        async def fake_route(**kwargs) -> list:  # type: ignore[type-arg]
            routed.append(kwargs)
            return []

        body = {"event": {"text": "hi", "channel": "D_CHANNEL", "subtype": "message_changed"}}
        with patch("pigents.messaging.slack.route_human_message", side_effect=fake_route):
            asyncio.run(handler(body))

        assert routed == []

    def test_distinct_agents_use_distinct_handlers(self) -> None:
        """Two handlers for different agents each route to their own agent_id."""
        gw = _make_gateway()
        agent_a = uuid.uuid4()
        agent_b = uuid.uuid4()
        handler_a = gw._make_inbound_handler(agent_a)
        handler_b = gw._make_inbound_handler(agent_b)
        routed: list[dict] = []

        async def fake_route(**kwargs) -> list:  # type: ignore[type-arg]
            routed.append(kwargs)
            return []

        _attach_mock_session(gw)
        with patch("pigents.messaging.slack.route_human_message", side_effect=fake_route):
            asyncio.run(handler_a(_make_event("DA_CHANNEL")))
            asyncio.run(handler_b(_make_event("DB_CHANNEL")))

        assert len(routed) == 2
        assert routed[0]["target_agent_id"] == agent_a
        assert routed[0]["platform_chat_id"] == "DA_CHANNEL"
        assert routed[1]["target_agent_id"] == agent_b
        assert routed[1]["platform_chat_id"] == "DB_CHANNEL"


class TestClientFor:
    """P9-11b — outbound delivery selects the client matching from_agent_id."""

    def _make_mock_app(self) -> MagicMock:
        app = MagicMock()
        app.client = MagicMock()
        return app

    def test_returns_correct_client_for_known_agent(self) -> None:
        """_client_for returns the client registered for the given agent_id."""
        gw = _make_gateway()
        agent_a = uuid.uuid4()
        agent_b = uuid.uuid4()
        app_a = self._make_mock_app()
        app_b = self._make_mock_app()
        gw._apps = {agent_a: app_a, agent_b: app_b}

        assert gw._client_for(agent_a) is app_a.client
        assert gw._client_for(agent_b) is app_b.client

    def test_falls_back_to_any_client_for_unknown_agent(self) -> None:
        """_client_for returns any available client when agent has no registered app."""
        gw = _make_gateway()
        agent_a = uuid.uuid4()
        app_a = self._make_mock_app()
        gw._apps = {agent_a: app_a}

        unknown = uuid.uuid4()
        result = gw._client_for(unknown)
        assert result is app_a.client

    def test_falls_back_when_agent_id_is_none(self) -> None:
        """_client_for(None) returns any available client."""
        gw = _make_gateway()
        agent_a = uuid.uuid4()
        app_a = self._make_mock_app()
        gw._apps = {agent_a: app_a}

        result = gw._client_for(None)
        assert result is app_a.client

    def test_returns_none_when_no_apps(self) -> None:
        """_client_for returns None when no apps are loaded."""
        gw = _make_gateway()
        gw._apps = {}

        assert gw._client_for(uuid.uuid4()) is None
        assert gw._client_for(None) is None
