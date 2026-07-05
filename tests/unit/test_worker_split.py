"""R5/R6 — heartbeat/worker split and graceful-shutdown requeue.

Covers:
- Heartbeat writes keep happening while a slow task is executing (R5).
- The heartbeat write reports status 'busy' while the worker is running and
  'online' when idle (R5).
- Checkout is skipped while a worker is busy — no task hoarding (R5).
- Shutdown cancels a stuck worker after the grace period and requeues the
  in-flight task without burning an attempt (R6).
- install_signal_handlers registers SIGTERM/SIGINT on the running loop (R6).
"""
from __future__ import annotations

import asyncio
import signal
import uuid
from contextlib import ExitStack, asynccontextmanager, contextmanager
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

import pigents.agent.core as core_module
from pigents.agent.core import AgentCore
from pigents.signals import install_signal_handlers

_AGENT_ID = uuid.UUID("aaaaaaaa-0000-0000-0000-00000000ee01")
_COLLECTIVE_ID = uuid.UUID("cccccccc-0000-0000-0000-00000000ee01")


def _make_core() -> AgentCore:
    settings = MagicMock()
    settings.heartbeat_interval = 1
    settings.task_timeout_seconds = 60
    settings.local_context_budget = 4096
    core = AgentCore(settings=settings)

    async def _noop_health(local_client, agent_id, session_factory):  # noqa: ARG001
        pass

    core._check_and_update_ollama_health = _noop_health  # type: ignore[method-assign]
    return core


@asynccontextmanager
async def _null_session():
    session = AsyncMock()
    session.merge = AsyncMock(side_effect=lambda t: t)
    yield session


def _null_session_factory():
    return _null_session()


def _fake_task() -> MagicMock:
    task = MagicMock()
    task.id = uuid.uuid4()
    task.payload = {"type": "message"}
    return task


@contextmanager
def _loop_patches(checkout, heartbeat_write, sleep, requeue=None):
    """Enter the standard patch set for driving _heartbeat_loop with mocks."""

    async def _noop_recover(agent_id, timeout, session, exclude_ids=None):  # noqa: ARG001
        pass

    async def _noop_schedules(agent_id, collective_id, session):  # noqa: ARG001
        return 0

    async def _noop_messages(agent_id, collective_id, session):  # noqa: ARG001
        return 0

    patches = [
        patch("pigents.agent.core.recover_timed_out_tasks", _noop_recover),
        patch("pigents.agent.core.check_due_schedules", _noop_schedules),
        patch("pigents.agent.core.process_incoming_messages", _noop_messages),
        patch("pigents.agent.core.checkout_pending_tasks", checkout),
        patch("pigents.agent.core.checkout_message_tasks", AsyncMock(return_value=[])),
        patch("pigents.agent.core._write_heartbeat_and_set_status", heartbeat_write),
        patch(
            "pigents.agent.core.requeue_unrun_tasks",
            requeue if requeue is not None else AsyncMock(),
        ),
        patch("pigents.agent.core._set_agent_status", AsyncMock()),
        patch("pigents.agent.core._sleep_until_wake", sleep),
    ]
    with ExitStack() as stack:
        for p in patches:
            stack.enter_context(p)
        yield


async def _run_loop(core: AgentCore) -> None:
    await core._heartbeat_loop(
        agent_id=_AGENT_ID,
        collective_id=_COLLECTIVE_ID,
        session_factory=_null_session_factory,
        local_client=MagicMock(),
        cloud_client=None,
        wake_event=asyncio.Event(),
        available_skills={},
    )


def _single_batch_checkout(*tasks):
    """checkout mock that hands out *tasks* on the first call, [] afterwards."""
    handed_out = [False]

    async def checkout(agent_id, session):  # noqa: ARG001
        if handed_out[0]:
            return []
        handed_out[0] = True
        return list(tasks)

    return checkout


# ---------------------------------------------------------------------------
# R5: heartbeat keeps beating while a task executes
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_heartbeat_continues_while_task_runs():
    """Multiple heartbeat writes land while one slow task is still executing."""
    core = _make_core()
    task_started = asyncio.Event()
    task_release = asyncio.Event()

    async def slow_run_task(**kwargs):  # noqa: ARG001
        task_started.set()
        await task_release.wait()

    core._run_task = slow_run_task  # type: ignore[method-assign]

    heartbeat_write = AsyncMock()
    cycles = [0]

    async def mock_sleep(shutdown, wake, timeout):  # noqa: ARG001
        # Let the worker actually start, then run further heartbeat cycles
        # while it is still blocked, then release it and shut down.
        await task_started.wait()
        cycles[0] += 1
        if cycles[0] >= 4:
            task_release.set()
            shutdown.set()
        await asyncio.sleep(0)

    with _loop_patches(_single_batch_checkout(_fake_task()), heartbeat_write, mock_sleep):
        await asyncio.wait_for(_run_loop(core), timeout=5)

    assert heartbeat_write.await_count >= 4
    busy_writes = [
        c for c in heartbeat_write.await_args_list if c.kwargs.get("status") == "busy"
    ]
    assert len(busy_writes) >= 3, (
        f"Expected ≥3 'busy' heartbeat writes while the task ran; "
        f"calls: {heartbeat_write.await_args_list}"
    )


@pytest.mark.asyncio
async def test_idle_heartbeat_reports_online():
    """With no tasks, the heartbeat write reports status 'online'."""
    core = _make_core()
    heartbeat_write = AsyncMock()

    async def mock_sleep(shutdown, wake, timeout):  # noqa: ARG001
        shutdown.set()

    with _loop_patches(_single_batch_checkout(), heartbeat_write, mock_sleep):
        await asyncio.wait_for(_run_loop(core), timeout=5)

    assert heartbeat_write.await_count == 1
    assert heartbeat_write.await_args_list[0].kwargs.get("status") == "online"


@pytest.mark.asyncio
async def test_no_checkout_while_worker_busy():
    """The loop must not claim new tasks while the worker is executing a batch."""
    core = _make_core()
    task_started = asyncio.Event()
    task_release = asyncio.Event()

    async def slow_run_task(**kwargs):  # noqa: ARG001
        task_started.set()
        await task_release.wait()

    core._run_task = slow_run_task  # type: ignore[method-assign]

    checkout_calls = [0]

    async def checkout(agent_id, session):  # noqa: ARG001
        checkout_calls[0] += 1
        return [_fake_task()] if checkout_calls[0] == 1 else []

    cycles = [0]

    async def mock_sleep(shutdown, wake, timeout):  # noqa: ARG001
        await task_started.wait()
        cycles[0] += 1
        if cycles[0] >= 3:
            task_release.set()
            shutdown.set()
        await asyncio.sleep(0)

    with _loop_patches(checkout, AsyncMock(), mock_sleep):
        await asyncio.wait_for(_run_loop(core), timeout=5)

    assert checkout_calls[0] == 1, (
        f"Checkout ran {checkout_calls[0]} times — busy cycles must skip Stage B/C"
    )


# ---------------------------------------------------------------------------
# R6: shutdown cancels the worker and requeues the in-flight task
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_shutdown_cancels_stuck_worker_and_requeues(monkeypatch):
    """A worker stuck past the grace period is cancelled; its task is requeued."""
    monkeypatch.setattr(core_module, "SHUTDOWN_GRACE_SECONDS", 0.05)
    core = _make_core()

    task_started = asyncio.Event()

    async def stuck_run_task(**kwargs):  # noqa: ARG001
        task_started.set()
        await asyncio.Event().wait()  # never completes

    core._run_task = stuck_run_task  # type: ignore[method-assign]

    stuck_task = _fake_task()
    requeue = AsyncMock()

    async def mock_sleep(shutdown, wake, timeout):  # noqa: ARG001
        await task_started.wait()  # ensure the task is genuinely in flight
        shutdown.set()

    with _loop_patches(_single_batch_checkout(stuck_task), AsyncMock(), mock_sleep,
                       requeue=requeue):
        await asyncio.wait_for(_run_loop(core), timeout=5)

    requeue.assert_awaited_once()
    requeued_tasks = requeue.await_args.args[0]
    assert stuck_task in requeued_tasks, "In-flight task was not requeued on shutdown"
    assert core._worker is not None and core._worker.cancelled()


@pytest.mark.asyncio
async def test_shutdown_waits_for_fast_worker(monkeypatch):
    """A worker that finishes within the grace period is not cancelled and
    nothing is requeued."""
    monkeypatch.setattr(core_module, "SHUTDOWN_GRACE_SECONDS", 2.0)
    core = _make_core()

    task_started = asyncio.Event()

    async def quick_run_task(**kwargs):  # noqa: ARG001
        task_started.set()
        await asyncio.sleep(0.01)

    core._run_task = quick_run_task  # type: ignore[method-assign]

    requeue = AsyncMock()

    async def mock_sleep(shutdown, wake, timeout):  # noqa: ARG001
        await task_started.wait()  # shutdown only once the task is in flight
        shutdown.set()

    with _loop_patches(_single_batch_checkout(_fake_task()), AsyncMock(), mock_sleep,
                       requeue=requeue):
        await asyncio.wait_for(_run_loop(core), timeout=5)

    requeue.assert_not_awaited()
    assert core._worker is not None and not core._worker.cancelled()
    assert core._tasks_processed_since_heartbeat == 1  # next heartbeat reports it


# ---------------------------------------------------------------------------
# R6: signal handlers registered on the running loop
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_install_signal_handlers_uses_running_loop():
    shutdown = asyncio.Event()
    loop = asyncio.get_running_loop()
    with patch.object(loop, "add_signal_handler") as add_handler:
        install_signal_handlers(shutdown)
    registered = {c.args[0] for c in add_handler.call_args_list}
    assert registered == {signal.SIGTERM, signal.SIGINT}


@pytest.mark.asyncio
async def test_signal_handler_sets_shutdown_event():
    shutdown = asyncio.Event()
    loop = asyncio.get_running_loop()
    captured: dict[int, tuple] = {}

    def fake_add(sig, callback, *args):
        captured[sig] = (callback, args)

    with patch.object(loop, "add_signal_handler", side_effect=fake_add):
        install_signal_handlers(shutdown)

    callback, args = captured[signal.SIGTERM]
    callback(*args)
    assert shutdown.is_set()
