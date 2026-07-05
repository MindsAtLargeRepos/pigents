"""P9-07 — unit tests for TelegramGateway._make_inbound_handler and _bot_for.

Tests:
- Inbound DM handler routes to the bound agent_id via target_agent_id (no prefix parsing).
- Non-text and missing-message updates are dropped without routing.
- Two handlers for different agents each route to their own agent_id.
- _bot_for() returns the correct bot for a given from_agent_id.
- _bot_for() falls back to any available bot when agent has no identity.
- _bot_for() returns None when no apps are loaded.
"""
from __future__ import annotations

import asyncio
import uuid
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, MagicMock, patch

if TYPE_CHECKING:
    from pigents.messaging.telegram import TelegramGateway


def _make_gateway() -> TelegramGateway:
    from pigents.messaging.telegram import TelegramGateway

    gw = TelegramGateway.__new__(TelegramGateway)
    gw._db_dsn = "postgresql+asyncpg://test"
    gw._collective_id = uuid.uuid4()
    gw._apps = {}
    gw._shutdown = asyncio.Event()
    gw._engine = MagicMock()
    gw._session_factory = MagicMock()
    return gw


def _make_update(chat_id: int = 12345, text: str = "hello", thread_id: int | None = None) -> MagicMock:
    """Build a minimal Telegram Update mock with a private text message."""
    update = MagicMock()
    update.message = MagicMock()
    update.message.text = text
    update.message.chat_id = chat_id
    update.message.message_thread_id = thread_id
    return update


def _attach_mock_session(gw: TelegramGateway) -> None:
    mock_session = AsyncMock()
    mock_session.__aenter__ = AsyncMock(return_value=mock_session)
    mock_session.__aexit__ = AsyncMock(return_value=False)
    gw._session_factory = MagicMock(return_value=mock_session)


class TestInboundHandler:
    def test_routes_dm_to_bound_agent(self) -> None:
        """Inbound DM is routed to the agent bound at handler creation via target_agent_id."""
        gw = _make_gateway()
        agent_id = uuid.uuid4()
        handler = gw._make_inbound_handler(agent_id)
        routed: list[dict] = []

        async def fake_route(**kwargs) -> list:  # type: ignore[type-arg]
            routed.append(kwargs)
            return []

        _attach_mock_session(gw)
        update = _make_update(chat_id=99999, text="what are you working on?")
        context = MagicMock()

        with patch("pigents.messaging.telegram.route_human_message", side_effect=fake_route):
            asyncio.run(handler(update, context))

        assert len(routed) == 1
        assert routed[0]["target_agent_id"] == agent_id
        assert routed[0]["platform_chat_id"] == "99999"
        assert routed[0]["platform"] == "telegram"
        assert routed[0]["message_text"] == "what are you working on?"

    def test_no_prefix_parsing_needed(self) -> None:
        """Handler routes to bound agent even when message has no @Name prefix."""
        gw = _make_gateway()
        agent_id = uuid.uuid4()
        handler = gw._make_inbound_handler(agent_id)
        routed: list[dict] = []

        async def fake_route(**kwargs) -> list:  # type: ignore[type-arg]
            routed.append(kwargs)
            return []

        _attach_mock_session(gw)
        update = _make_update(text="plain message with no prefix at all")
        context = MagicMock()

        with patch("pigents.messaging.telegram.route_human_message", side_effect=fake_route):
            asyncio.run(handler(update, context))

        assert len(routed) == 1
        assert routed[0]["target_agent_id"] == agent_id

    def test_missing_message_dropped(self) -> None:
        """Updates with no message are silently dropped."""
        gw = _make_gateway()
        agent_id = uuid.uuid4()
        handler = gw._make_inbound_handler(agent_id)
        routed: list[dict] = []

        async def fake_route(**kwargs) -> list:  # type: ignore[type-arg]
            routed.append(kwargs)
            return []

        update = MagicMock()
        update.message = None
        context = MagicMock()

        with patch("pigents.messaging.telegram.route_human_message", side_effect=fake_route):
            asyncio.run(handler(update, context))

        assert routed == []

    def test_missing_text_dropped(self) -> None:
        """Updates where message.text is falsy are silently dropped."""
        gw = _make_gateway()
        agent_id = uuid.uuid4()
        handler = gw._make_inbound_handler(agent_id)
        routed: list[dict] = []

        async def fake_route(**kwargs) -> list:  # type: ignore[type-arg]
            routed.append(kwargs)
            return []

        update = _make_update()
        update.message.text = ""
        context = MagicMock()

        with patch("pigents.messaging.telegram.route_human_message", side_effect=fake_route):
            asyncio.run(handler(update, context))

        assert routed == []

    def test_thread_id_forwarded(self) -> None:
        """Thread ID from the update message is forwarded to route_human_message."""
        gw = _make_gateway()
        agent_id = uuid.uuid4()
        handler = gw._make_inbound_handler(agent_id)
        routed: list[dict] = []

        async def fake_route(**kwargs) -> list:  # type: ignore[type-arg]
            routed.append(kwargs)
            return []

        _attach_mock_session(gw)
        update = _make_update(thread_id=42)
        context = MagicMock()

        with patch("pigents.messaging.telegram.route_human_message", side_effect=fake_route):
            asyncio.run(handler(update, context))

        assert routed[0]["platform_thread_id"] == "42"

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
        context = MagicMock()

        with patch("pigents.messaging.telegram.route_human_message", side_effect=fake_route):
            asyncio.run(handler_a(_make_update(chat_id=111), context))
            asyncio.run(handler_b(_make_update(chat_id=222), context))

        assert len(routed) == 2
        assert routed[0]["target_agent_id"] == agent_a
        assert routed[0]["platform_chat_id"] == "111"
        assert routed[1]["target_agent_id"] == agent_b
        assert routed[1]["platform_chat_id"] == "222"


class TestBotFor:
    def _make_mock_app(self) -> MagicMock:
        app = MagicMock()
        app.bot = MagicMock()
        return app

    def test_returns_correct_bot_for_known_agent(self) -> None:
        """_bot_for returns the bot registered for the given agent_id."""
        gw = _make_gateway()
        agent_a = uuid.uuid4()
        agent_b = uuid.uuid4()
        app_a = self._make_mock_app()
        app_b = self._make_mock_app()
        gw._apps = {agent_a: app_a, agent_b: app_b}

        assert gw._bot_for(agent_a) is app_a.bot
        assert gw._bot_for(agent_b) is app_b.bot

    def test_falls_back_to_any_bot_for_unknown_agent(self) -> None:
        """_bot_for returns any available bot when the agent has no registered app."""
        gw = _make_gateway()
        agent_a = uuid.uuid4()
        app_a = self._make_mock_app()
        gw._apps = {agent_a: app_a}

        unknown = uuid.uuid4()
        result = gw._bot_for(unknown)
        assert result is app_a.bot

    def test_falls_back_when_agent_id_is_none(self) -> None:
        """_bot_for(None) returns any available bot."""
        gw = _make_gateway()
        agent_a = uuid.uuid4()
        app_a = self._make_mock_app()
        gw._apps = {agent_a: app_a}

        result = gw._bot_for(None)
        assert result is app_a.bot

    def test_returns_none_when_no_apps(self) -> None:
        """_bot_for returns None when no apps are loaded."""
        gw = _make_gateway()
        gw._apps = {}

        assert gw._bot_for(uuid.uuid4()) is None
        assert gw._bot_for(None) is None
