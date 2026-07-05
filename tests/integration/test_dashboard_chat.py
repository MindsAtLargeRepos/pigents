"""P12-01 — Chat tab on agent detail page (and later P12-02 through P12-06)."""
from __future__ import annotations

import asyncio
import json
import uuid
from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool
from starlette.testclient import TestClient

from pigents.db.session import _parse_dsn, build_engine

COLLECTIVE_ID = uuid.UUID("cccccccc-0000-0000-0000-000000120001")
AGENT_ID = uuid.UUID("aaaaaaaa-0000-0000-0000-000000120001")
# Dedicated agent for polling tests — isolated from messages seeded by other tests.
AGENT_ID_POLL = uuid.UUID("aaaaaaaa-0000-0000-0000-000000120002")
# Dedicated agent for the SSE stream test — needs a clean outbound history so the
# "earliest reply after ref" query isn't polluted by other tests' messages (T-E01).
AGENT_ID_STREAM = uuid.UUID("aaaaaaaa-0000-0000-0000-000000120003")


def _run(coro):  # type: ignore[no-untyped-def]
    return asyncio.run(coro)


@pytest.fixture(scope="module", autouse=True)
def seed(db_url: str, schema: None) -> None:  # noqa: ARG001
    async def _seed() -> None:
        eng = build_engine(db_url)
        try:
            async with eng.begin() as conn:
                await conn.execute(
                    text(
                        "INSERT INTO collectives (id, name, created_at)"
                        " VALUES (:id, 'p12-chat-collective', NOW())"
                        " ON CONFLICT (id) DO NOTHING"
                    ),
                    {"id": str(COLLECTIVE_ID)},
                )
                await conn.execute(
                    text(
                        "INSERT INTO agents"
                        " (id, collective_id, name, role, status, heartbeat_interval, created_at)"
                        " VALUES (:id, :cid, 'p12-chat-agent', 'tester', 'offline', 60, NOW())"
                        " ON CONFLICT (id) DO NOTHING"
                    ),
                    {"id": str(AGENT_ID), "cid": str(COLLECTIVE_ID)},
                )
                await conn.execute(
                    text(
                        "INSERT INTO agents"
                        " (id, collective_id, name, role, status, heartbeat_interval, created_at)"
                        " VALUES (:id, :cid, 'p12-poll-agent', 'tester', 'offline', 60, NOW())"
                        " ON CONFLICT (id) DO NOTHING"
                    ),
                    {"id": str(AGENT_ID_POLL), "cid": str(COLLECTIVE_ID)},
                )
                await conn.execute(
                    text(
                        "INSERT INTO agents"
                        " (id, collective_id, name, role, status, heartbeat_interval, created_at)"
                        " VALUES (:id, :cid, 'p12-stream-agent', 'tester', 'offline', 60, NOW())"
                        " ON CONFLICT (id) DO NOTHING"
                    ),
                    {"id": str(AGENT_ID_STREAM), "cid": str(COLLECTIVE_ID)},
                )
        finally:
            await eng.dispose()

    _run(_seed())


def _make_db_client(db_url: str):
    import pigents.dashboard.app as dashboard_app

    url, connect_args = _parse_dsn(db_url)
    engine = create_async_engine(url, poolclass=NullPool, connect_args=connect_args)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    dashboard_app.state.session_factory = factory
    return TestClient(dashboard_app.app, raise_server_exceptions=True), dashboard_app


def _make_mock_app():
    """Return a wired dashboard app with a mock session — no DB required."""
    import pigents.dashboard.app as dashboard_app

    agent = MagicMock()
    agent.id = uuid.uuid4()
    agent.name = "mock-agent"
    agent.role = "tester"
    agent.heartbeat_interval = 60
    agent.cloud_provider = None
    agent.cloud_model = None
    agent.cloud_api_key_encrypted = None
    agent.enabled_skills = []
    agent.local_model = None
    agent.local_context_budget = None

    mock_session = MagicMock()
    mock_session.__aenter__ = AsyncMock(return_value=mock_session)
    mock_session.__aexit__ = AsyncMock(return_value=False)

    call_count = [0]

    async def _execute(*_a, **_kw):  # type: ignore[no-untyped-def]
        i = call_count[0]
        call_count[0] += 1
        r = MagicMock()
        if i == 0:
            r.scalar_one_or_none.return_value = agent
        elif i == 3:
            r.mappings.return_value.one.return_value = {"local_tokens": 0, "cloud_tokens": 0}
        else:
            r.scalars.return_value.all.return_value = []
        return r

    mock_session.execute = _execute
    dashboard_app.state.session_factory = MagicMock(return_value=mock_session)
    return dashboard_app, agent


# ---------------------------------------------------------------------------
# P12-01 (a) — Chat tab button is rendered on the agent detail page
# ---------------------------------------------------------------------------

def test_chat_tab_button_rendered() -> None:
    app, agent = _make_mock_app()
    try:
        client = TestClient(app.app, raise_server_exceptions=True)
        resp = client.get(f"/agents/{agent.id}")
        assert resp.status_code == 200
        assert 'data-tab="chat"' in resp.text
        assert ">Chat<" in resp.text
    finally:
        app.state.session_factory = None


# ---------------------------------------------------------------------------
# P12-01 (b) — Chat send form points to the correct endpoint
# ---------------------------------------------------------------------------

def test_chat_send_form_rendered() -> None:
    app, agent = _make_mock_app()
    try:
        client = TestClient(app.app, raise_server_exceptions=True)
        resp = client.get(f"/agents/{agent.id}")
        assert resp.status_code == 200
        # Form now uses JS fetch — check the chat-form id and the endpoint in the script.
        assert 'id="chat-form"' in resp.text
        assert "/api/agents/" in resp.text
        assert "/chat" in resp.text
        assert 'name="text"' in resp.text
        assert "Send" in resp.text
    finally:
        app.state.session_factory = None


# ---------------------------------------------------------------------------
# P12-01 (c) — Empty state renders when no messages exist
# ---------------------------------------------------------------------------

def test_chat_empty_state_rendered() -> None:
    app, agent = _make_mock_app()
    try:
        client = TestClient(app.app, raise_server_exceptions=True)
        resp = client.get(f"/agents/{agent.id}")
        assert resp.status_code == 200
        assert "No messages yet" in resp.text
    finally:
        app.state.session_factory = None


# ---------------------------------------------------------------------------
# P12-01 (d) — Messages stored in DB appear in the chat history
# ---------------------------------------------------------------------------

def test_chat_history_shows_messages(db_url: str) -> None:
    async def _seed_messages() -> None:
        eng = build_engine(db_url)
        try:
            async with eng.begin() as conn:
                # Inbound (human → agent)
                await conn.execute(
                    text(
                        "INSERT INTO messages"
                        " (id, collective_id, to_agent_id, content, source, direction,"
                        "  platform, platform_chat_id, created_at)"
                        " VALUES (:id, :cid, :aid, CAST(:content AS jsonb), 'human', 'inbound',"
                        "  'dashboard', :chat_id, NOW() - interval '10 seconds')"
                        " ON CONFLICT DO NOTHING"
                    ),
                    {
                        "id": str(uuid.uuid4()),
                        "cid": str(COLLECTIVE_ID),
                        "aid": str(AGENT_ID),
                        "content": '{"text": "Hello, agent!"}',
                        "chat_id": f"dashboard-{AGENT_ID}",
                    },
                )
                # Outbound (agent → human)
                await conn.execute(
                    text(
                        "INSERT INTO messages"
                        " (id, collective_id, from_agent_id, content, source, direction,"
                        "  platform, platform_chat_id, created_at)"
                        " VALUES (:id, :cid, :aid, CAST(:content AS jsonb), 'agent', 'outbound',"
                        "  'dashboard', :chat_id, NOW())"
                        " ON CONFLICT DO NOTHING"
                    ),
                    {
                        "id": str(uuid.uuid4()),
                        "cid": str(COLLECTIVE_ID),
                        "aid": str(AGENT_ID),
                        "content": '{"text": "Hello, operator!"}',
                        "chat_id": f"dashboard-{AGENT_ID}",
                    },
                )
        finally:
            await eng.dispose()

    _run(_seed_messages())

    client, app = _make_db_client(db_url)
    try:
        resp = client.get(f"/agents/{AGENT_ID}")
        assert resp.status_code == 200
        assert "Hello, agent!" in resp.text
        assert "Hello, operator!" in resp.text
        assert "You" in resp.text           # inbound sender label
        assert "p12-chat-agent" in resp.text  # outbound sender label
    finally:
        app.state.session_factory = None


# ---------------------------------------------------------------------------
# P12-06 (a) — POST /api/agents/{id}/chat creates an inbound Message row
# ---------------------------------------------------------------------------

def test_chat_post_creates_message_row(db_url: str) -> None:
    """POST to the chat endpoint creates a platform='dashboard' inbound Message and fires NOTIFY."""
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
    from sqlalchemy.pool import NullPool

    import pigents.dashboard.app as dashboard_app

    url, connect_args = _parse_dsn(db_url)
    engine = create_async_engine(url, poolclass=NullPool, connect_args=connect_args)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    dashboard_app.state.session_factory = factory

    client = TestClient(dashboard_app.app, raise_server_exceptions=True)
    try:
        resp = client.post(
            f"/api/agents/{AGENT_ID}/chat",
            data={"text": "P12-02 test message"},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert "message_id" in body
        message_id = uuid.UUID(body["message_id"])

        # Verify the row was actually written to the DB.
        async def _check() -> None:
            eng = build_engine(db_url)
            try:
                async with eng.connect() as conn:
                    row = (await conn.execute(
                        text(
                            "SELECT direction, platform, platform_chat_id, source, content"
                            " FROM messages WHERE id = :mid"
                        ),
                        {"mid": str(message_id)},
                    )).mappings().one()
                assert row["direction"] == "inbound"
                assert row["platform"] == "dashboard"
                assert row["platform_chat_id"] == f"dashboard-{AGENT_ID}"
                assert row["source"] == "human"
                assert row["content"]["text"] == "P12-02 test message"
            finally:
                await eng.dispose()

        _run(_check())
    finally:
        dashboard_app.state.session_factory = None


# ---------------------------------------------------------------------------
# P12-03 / P12-06 (b) — GET /api/agents/{id}/chat/since returns outbound reply
# ---------------------------------------------------------------------------

def test_chat_since_returns_reply(db_url: str) -> None:
    """GET /chat/since returns the outbound reply HTML fragment after the agent responds."""
    inbound_id = uuid.uuid4()
    outbound_id = uuid.uuid4()

    async def _seed() -> None:
        eng = build_engine(db_url)
        try:
            async with eng.begin() as conn:
                await conn.execute(
                    text(
                        "INSERT INTO messages"
                        " (id, collective_id, to_agent_id, content, source, direction,"
                        "  platform, platform_chat_id, created_at)"
                        " VALUES (:id, :cid, :aid, CAST(:content AS jsonb), 'human', 'inbound',"
                        "  'dashboard', :chat_id, NOW() - interval '5 seconds')"
                        " ON CONFLICT DO NOTHING"
                    ),
                    {
                        "id": str(inbound_id),
                        "cid": str(COLLECTIVE_ID),
                        "aid": str(AGENT_ID_POLL),
                        "content": '{"text": "Are you there?"}',
                        "chat_id": f"dashboard-{AGENT_ID_POLL}",
                    },
                )
                await conn.execute(
                    text(
                        "INSERT INTO messages"
                        " (id, collective_id, from_agent_id, content, source, direction,"
                        "  platform, platform_chat_id, created_at)"
                        " VALUES (:id, :cid, :aid, CAST(:content AS jsonb), 'agent', 'outbound',"
                        "  'dashboard', :chat_id, NOW())"
                        " ON CONFLICT DO NOTHING"
                    ),
                    {
                        "id": str(outbound_id),
                        "cid": str(COLLECTIVE_ID),
                        "aid": str(AGENT_ID_POLL),
                        "content": '{"text": "Yes, I am here!"}',
                        "chat_id": f"dashboard-{AGENT_ID_POLL}",
                    },
                )
        finally:
            await eng.dispose()

    _run(_seed())

    client, app = _make_db_client(db_url)
    try:
        resp = client.get(f"/api/agents/{AGENT_ID_POLL}/chat/since?after={inbound_id}")
        assert resp.status_code == 200
        assert "Yes, I am here!" in resp.text
        assert resp.text.strip() != ""
    finally:
        app.state.session_factory = None


def test_chat_since_empty_when_no_reply(db_url: str) -> None:
    """GET /chat/since returns an empty body when no reply has arrived yet."""
    inbound_id = uuid.uuid4()

    async def _seed() -> None:
        eng = build_engine(db_url)
        try:
            async with eng.begin() as conn:
                await conn.execute(
                    text(
                        "INSERT INTO messages"
                        " (id, collective_id, to_agent_id, content, source, direction,"
                        "  platform, platform_chat_id, created_at)"
                        " VALUES (:id, :cid, :aid, CAST(:content AS jsonb), 'human', 'inbound',"
                        "  'dashboard', :chat_id, NOW())"
                        " ON CONFLICT DO NOTHING"
                    ),
                    {
                        "id": str(inbound_id),
                        "cid": str(COLLECTIVE_ID),
                        "aid": str(AGENT_ID_POLL),
                        "content": '{"text": "No reply expected"}',
                        "chat_id": f"dashboard-{AGENT_ID_POLL}",
                    },
                )
        finally:
            await eng.dispose()

    _run(_seed())

    client, app = _make_db_client(db_url)
    try:
        resp = client.get(f"/api/agents/{AGENT_ID_POLL}/chat/since?after={inbound_id}")
        assert resp.status_code == 200
        assert resp.text.strip() == ""
    finally:
        app.state.session_factory = None


def test_chat_since_unknown_message_id(db_url: str) -> None:
    """GET /chat/since returns 404 for an unknown message_id."""
    client, app = _make_db_client(db_url)
    try:
        resp = client.get(f"/api/agents/{AGENT_ID_POLL}/chat/since?after={uuid.uuid4()}")
        assert resp.status_code == 404
    finally:
        app.state.session_factory = None


# ---------------------------------------------------------------------------
# T-E01 — SSE chat stream and live task-status endpoint
# ---------------------------------------------------------------------------

def test_chat_stream_emits_existing_reply(db_url: str) -> None:
    """GET /chat/stream short-circuits with an `event: reply` frame when the
    agent's reply already exists (raced the POST→connect window)."""
    inbound_id = uuid.uuid4()
    outbound_id = uuid.uuid4()

    async def _seed() -> None:
        eng = build_engine(db_url)
        try:
            async with eng.begin() as conn:
                await conn.execute(
                    text(
                        "INSERT INTO messages"
                        " (id, collective_id, to_agent_id, content, source, direction,"
                        "  platform, platform_chat_id, created_at)"
                        " VALUES (:id, :cid, :aid, CAST(:content AS jsonb), 'human', 'inbound',"
                        "  'dashboard', :chat_id, NOW() - interval '3 seconds')"
                        " ON CONFLICT DO NOTHING"
                    ),
                    {
                        "id": str(inbound_id),
                        "cid": str(COLLECTIVE_ID),
                        "aid": str(AGENT_ID_STREAM),
                        "content": '{"text": "stream me"}',
                        "chat_id": f"dashboard-{AGENT_ID_STREAM}",
                    },
                )
                await conn.execute(
                    text(
                        "INSERT INTO messages"
                        " (id, collective_id, from_agent_id, content, source, direction,"
                        "  platform, platform_chat_id, created_at)"
                        " VALUES (:id, :cid, :aid, CAST(:content AS jsonb), 'agent', 'outbound',"
                        "  'dashboard', :chat_id, NOW())"
                        " ON CONFLICT DO NOTHING"
                    ),
                    {
                        "id": str(outbound_id),
                        "cid": str(COLLECTIVE_ID),
                        "aid": str(AGENT_ID_STREAM),
                        "content": '{"text": "**streamed** reply"}',
                        "chat_id": f"dashboard-{AGENT_ID_STREAM}",
                    },
                )
        finally:
            await eng.dispose()

    _run(_seed())

    client, app = _make_db_client(db_url)
    try:
        resp = client.get(f"/api/agents/{AGENT_ID_STREAM}/chat/stream?after={inbound_id}")
        assert resp.status_code == 200
        assert "text/event-stream" in resp.headers["content-type"]
        assert "event: reply" in resp.text
        assert "**streamed** reply" in resp.text
        assert "event: done" in resp.text
    finally:
        app.state.session_factory = None


def test_chat_stream_unknown_message_emits_error(db_url: str) -> None:
    """GET /chat/stream emits an `event: error` frame for an unknown message id
    (and closes immediately rather than blocking on a LISTEN connection)."""
    client, app = _make_db_client(db_url)
    try:
        resp = client.get(f"/api/agents/{AGENT_ID_POLL}/chat/stream?after={uuid.uuid4()}")
        assert resp.status_code == 200
        assert "event: error" in resp.text
    finally:
        app.state.session_factory = None


def test_chat_status_reports_task_state(db_url: str) -> None:
    """GET /chat/status maps the linked task's status to a UI state, and reports
    `queued` when no task has been spawned for the message yet."""
    inbound_id = uuid.uuid4()
    task_id = uuid.uuid4()

    async def _seed() -> None:
        eng = build_engine(db_url)
        try:
            async with eng.begin() as conn:
                await conn.execute(
                    text(
                        "INSERT INTO tasks"
                        " (id, collective_id, assigned_agent_id, payload, status, created_at)"
                        " VALUES (:id, :cid, :aid, CAST(:payload AS jsonb), 'in_progress', NOW())"
                        " ON CONFLICT DO NOTHING"
                    ),
                    {
                        "id": str(task_id),
                        "cid": str(COLLECTIVE_ID),
                        "aid": str(AGENT_ID_POLL),
                        "payload": json.dumps(
                            {"type": "message", "message_id": str(inbound_id)}
                        ),
                    },
                )
        finally:
            await eng.dispose()

    _run(_seed())

    client, app = _make_db_client(db_url)
    try:
        # Linked task is in_progress → running.
        resp = client.get(f"/api/agents/{AGENT_ID_POLL}/chat/status?after={inbound_id}")
        assert resp.status_code == 200
        assert resp.json()["state"] == "running"

        # No task for this message id yet → queued.
        resp2 = client.get(f"/api/agents/{AGENT_ID_POLL}/chat/status?after={uuid.uuid4()}")
        assert resp2.status_code == 200
        assert resp2.json()["state"] == "queued"
    finally:
        app.state.session_factory = None


# ---------------------------------------------------------------------------
# P12-06 (c) — Dashboard messages do not emit pigents_mirror NOTIFY
# ---------------------------------------------------------------------------

def test_dashboard_messages_do_not_emit_mirror_notify(db_url: str) -> None:
    """route_human_message and create_outbound_message with platform='dashboard' must not
    emit pigents_mirror NOTIFY — dashboard chats are internal operator interactions."""
    import asyncpg

    async def _check() -> list[str]:
        raw_dsn = db_url.replace("postgresql+asyncpg://", "postgresql://", 1)
        payloads: list[str] = []

        from pigents.db.session import build_engine, build_session_factory
        from pigents.messaging.router import create_outbound_message, route_human_message

        conn = await asyncpg.connect(raw_dsn)
        try:
            await conn.add_listener("pigents_mirror", lambda *args: payloads.append(args[3]))

            eng = build_engine(db_url)
            sf = build_session_factory(eng)
            try:
                # Inbound dashboard message
                async with sf() as session:
                    await route_human_message(
                        message_text="hello from dashboard",
                        platform="dashboard",
                        platform_chat_id=f"dashboard-{AGENT_ID}",
                        collective_id=COLLECTIVE_ID,
                        session=session,
                        target_agent_id=AGENT_ID,
                    )
                    await session.commit()

                # Outbound dashboard response
                async with sf() as session:
                    await create_outbound_message(
                        content={"text": "dashboard reply"},
                        platform="dashboard",
                        platform_chat_id=f"dashboard-{AGENT_ID}",
                        collective_id=COLLECTIVE_ID,
                        from_agent_id=AGENT_ID,
                        session=session,
                    )
                    await session.commit()
            finally:
                await eng.dispose()

            # Give Postgres time to deliver any accidental NOTIFYs.
            await asyncio.sleep(0.5)
        finally:
            await conn.close()

        return payloads

    received = _run(_check())
    assert received == [], (
        f"pigents_mirror NOTIFY was emitted for dashboard message(s): {received}"
    )


# ---------------------------------------------------------------------------
# P12-06 (d) — Chat history returns messages in chronological order
# ---------------------------------------------------------------------------

def test_chat_history_chronological_order(db_url: str) -> None:
    """Agent detail page renders dashboard messages in ascending created_at order."""
    msg_a_id = uuid.uuid4()
    msg_b_id = uuid.uuid4()

    async def _seed() -> None:
        eng = build_engine(db_url)
        try:
            async with eng.begin() as conn:
                await conn.execute(
                    text(
                        "INSERT INTO messages"
                        " (id, collective_id, to_agent_id, content, source, direction,"
                        "  platform, platform_chat_id, created_at)"
                        " VALUES (:id, :cid, :aid, CAST(:content AS jsonb), 'human', 'inbound',"
                        "  'dashboard', :chat_id, NOW() - interval '20 seconds')"
                        " ON CONFLICT DO NOTHING"
                    ),
                    {
                        "id": str(msg_a_id),
                        "cid": str(COLLECTIVE_ID),
                        "aid": str(AGENT_ID),
                        "content": '{"text": "First message"}',
                        "chat_id": f"dashboard-{AGENT_ID}",
                    },
                )
                await conn.execute(
                    text(
                        "INSERT INTO messages"
                        " (id, collective_id, from_agent_id, content, source, direction,"
                        "  platform, platform_chat_id, created_at)"
                        " VALUES (:id, :cid, :aid, CAST(:content AS jsonb), 'agent', 'outbound',"
                        "  'dashboard', :chat_id, NOW() - interval '10 seconds')"
                        " ON CONFLICT DO NOTHING"
                    ),
                    {
                        "id": str(msg_b_id),
                        "cid": str(COLLECTIVE_ID),
                        "aid": str(AGENT_ID),
                        "content": '{"text": "Second message"}',
                        "chat_id": f"dashboard-{AGENT_ID}",
                    },
                )
        finally:
            await eng.dispose()

    _run(_seed())

    client, app = _make_db_client(db_url)
    try:
        resp = client.get(f"/agents/{AGENT_ID}")
        assert resp.status_code == 200
        first_pos = resp.text.find("First message")
        second_pos = resp.text.find("Second message")
        assert first_pos != -1 and second_pos != -1
        assert first_pos < second_pos, "Messages should appear in ascending order"
    finally:
        app.state.session_factory = None
