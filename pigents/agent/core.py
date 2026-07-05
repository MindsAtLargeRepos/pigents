"""AgentCore — startup, heartbeat loop, graceful shutdown."""
from __future__ import annotations

import asyncio
import logging
import uuid
from datetime import UTC, datetime
from typing import Any

import ollama
from sqlalchemy import text

from pigents.agent.graph import GraphState, build_graph
from pigents.agent.instructions import (
    TRUNCATION_MARKER,
    build_system_context,
    load_instructions,
)
from pigents.agent.memory import load_memories_for_prompt
from pigents.agent.toolprompt import augment_system_context
from pigents.db.encryption import MasterKeyMissingError, decrypt
from pigents.db.notify import NotifyListener
from pigents.db.session import build_engine, build_session_factory
from pigents.llm.cloud import build_cloud_client
from pigents.llm.local import LocalLLMClient
from pigents.messaging.router import process_incoming_messages
from pigents.settings import AgentSettings
from pigents.signals import install_signal_handlers
from pigents.skills.loader import SkillManifest
from pigents.skills.registry import filter_enabled, sync_skills
from pigents.tasks.board import (
    checkout_message_tasks,
    checkout_pending_tasks,
    detect_orphaned_tasks,
    recover_timed_out_tasks,
    requeue_or_resume_orphaned,
    requeue_unrun_tasks,
)
from pigents.tasks.scheduler import check_due_schedules

logger = logging.getLogger(__name__)

# How long shutdown waits for the in-flight batch to finish on its own before
# cancelling the worker and requeueing whatever is left (R6).
SHUTDOWN_GRACE_SECONDS = 5.0


class AgentCore:
    def __init__(self, settings: AgentSettings | None = None) -> None:
        self._settings = settings or AgentSettings()  # type: ignore[call-arg]  # env-driven
        self._shutdown = asyncio.Event()
        self._graph = build_graph()
        self._current_task_count = 0
        self._ollama_healthy = True
        # Effective context budget — may be overridden by agents.local_context_budget at startup.
        self._local_context_budget: int = self._settings.local_context_budget
        # R5 worker split: task execution runs in a background asyncio task so a
        # slow inference never stalls the heartbeat. The semaphore keeps it to
        # one task at a time; _unfinished_batch tracks checked-out tasks that
        # have not completed, for requeue on shutdown (R6).
        self._task_semaphore = asyncio.Semaphore(1)
        self._worker: asyncio.Task[None] | None = None
        self._unfinished_batch: list[Any] = []
        self._tasks_processed_since_heartbeat = 0

    # ------------------------------------------------------------------
    # Public entry point
    # ------------------------------------------------------------------

    async def run(self) -> None:
        settings = self._settings

        # pool_size=2/max_overflow=2 (4 total) is sufficient for the sequential heartbeat loop.
        engine = build_engine(settings.database_url, pool_size=2, max_overflow=2)
        session_factory = build_session_factory(engine)

        install_signal_handlers(self._shutdown)

        # Self-register by name: adopt an existing agents row or create one
        # seeded from the env defaults. The DB row is authoritative afterward.
        async with session_factory() as session:
            agent_id, collective_id = await _register_agent(settings, session)

        logger.info(
            "Agent %s (%s) starting — heartbeat every %ds",
            settings.agent_name,
            agent_id,
            settings.heartbeat_interval,
        )

        # Mark agent online, load DB config overrides, and recover orphaned
        # tasks. DB columns override the env seed defaults when set (P10-04).
        async with session_factory() as session:
            await _set_agent_status(session, agent_id, "online")
            enabled_skill_names = await _load_enabled_skills(agent_id, session)
            (
                db_local_model,
                db_local_context_budget,
                db_local_max_tokens,
            ) = await _load_local_config_overrides(agent_id, session)
            cloud_provider, cloud_model, cloud_key_encrypted = await _load_cloud_config(
                agent_id, session
            )
            orphaned = await detect_orphaned_tasks(agent_id, session)
            if orphaned:
                logger.warning("Found %d orphaned task(s) — requeuing", len(orphaned))
                await requeue_or_resume_orphaned(orphaned, session)

        effective_model = db_local_model or settings.local_model
        self._local_context_budget = (
            db_local_context_budget
            if db_local_context_budget is not None
            else settings.local_context_budget
        )

        effective_max_tokens = (
            db_local_max_tokens
            if db_local_max_tokens is not None
            else settings.local_max_tokens
        )
        local_client = LocalLLMClient(
            model=effective_model,
            host=settings.ollama_url,
            max_tokens=effective_max_tokens,
        )

        # Pre-load the model into Ollama VRAM at startup. This:
        #   (a) eliminates cold-start latency on the first real task
        #   (b) catches model-not-found (404) immediately rather than mid-task,
        #       falling back to the first installed model (T-C04)
        local_client = await _warmup_with_fallback(
            local_client,
            host=settings.ollama_url,
            max_tokens=effective_max_tokens,
            agent_id=agent_id,
            session_factory=session_factory,
        )

        cloud_client = _build_cloud_client_decrypted(
            provider=cloud_provider,
            model=cloud_model,
            key_encrypted=cloud_key_encrypted,
            log=logger,
        )

        # Sync skills directory to Postgres and resolve which are enabled for this agent.
        from pathlib import Path
        skills_dir = Path(settings.skills_dir)
        async with session_factory() as session:
            all_manifests = await sync_skills(skills_dir, session)
        available_skills: dict[str, SkillManifest] = filter_enabled(
            all_manifests, enabled_skill_names
        )
        if available_skills:
            logger.info("Skills available to this agent: %s", list(available_skills.keys()))
        else:
            logger.info("No skills enabled for this agent")

        notify_listener = NotifyListener(settings.database_url, agent_id)
        notify_task = asyncio.create_task(
            notify_listener.listen(self._shutdown),
            name=f"notify-listener-{agent_id}",
        )

        try:
            await self._heartbeat_loop(
                agent_id=agent_id,
                collective_id=collective_id,
                session_factory=session_factory,
                local_client=local_client,
                cloud_client=cloud_client,
                wake_event=notify_listener.wake_event,
                available_skills=available_skills,
            )
        finally:
            notify_task.cancel()
            try:
                await notify_task
            except (asyncio.CancelledError, Exception):
                pass
            async with session_factory() as session:
                await _set_agent_status(session, agent_id, "offline")
            await engine.dispose()
            logger.info("Agent %s shut down cleanly", settings.agent_name)

    # ------------------------------------------------------------------
    # Heartbeat loop
    # ------------------------------------------------------------------

    async def _heartbeat_loop(
        self,
        agent_id: uuid.UUID,
        collective_id: uuid.UUID,
        session_factory: Any,
        local_client: LocalLLMClient,
        cloud_client: Any,
        wake_event: asyncio.Event,
        available_skills: dict[str, Any],
    ) -> None:
        interval = self._settings.heartbeat_interval
        timeout_seconds = self._settings.task_timeout_seconds

        while not self._shutdown.is_set():
            # Stage A always runs, every interval, even while a task executes
            # (R5): a slow inference must never stall health checks, stale-task
            # requeue, or the scheduler tick. Tasks the worker currently holds
            # are excluded from timeout recovery — they are not stale, just slow.
            async def _do_recover() -> None:
                held = {t.id for t in self._unfinished_batch}
                async with session_factory() as session:
                    await recover_timed_out_tasks(
                        agent_id, timeout_seconds, session, exclude_ids=held
                    )

            async def _do_schedules() -> None:
                async with session_factory() as session:
                    spawned = await check_due_schedules(agent_id, collective_id, session)
                    if spawned:
                        logger.info("Scheduler spawned %d task(s) from due schedules", spawned)

            await asyncio.gather(
                self._check_and_update_ollama_health(local_client, agent_id, session_factory),
                _do_recover(),
                _do_schedules(),
            )

            # Stage B+C only when the worker is idle — claiming tasks we cannot
            # start would just age them toward timeout recovery. One session for
            # both, since each round-trip goes to a Postgres on another Pi (T-D04).
            if self._worker is None or self._worker.done():
                async with session_factory() as session:
                    enqueued = await process_incoming_messages(agent_id, collective_id, session)
                    if enqueued:
                        logger.info("Converted %d incoming message(s) to tasks", enqueued)
                    pending = await checkout_pending_tasks(agent_id, session)
                if pending:
                    self._worker = asyncio.create_task(
                        self._process_batch(
                            pending,
                            agent_id=agent_id,
                            collective_id=collective_id,
                            session_factory=session_factory,
                            local_client=local_client,
                            cloud_client=cloud_client,
                            available_skills=available_skills,
                        ),
                        name=f"task-worker-{agent_id}",
                    )
                    self._worker.add_done_callback(_log_worker_exception)

            tasks_processed = self._tasks_processed_since_heartbeat
            self._tasks_processed_since_heartbeat = 0
            worker_busy = self._worker is not None and not self._worker.done()
            async with session_factory() as session:
                await _write_heartbeat_and_set_status(
                    session,
                    agent_id,
                    tasks_processed,
                    status="busy" if worker_busy else "online",
                )
            # Only log heartbeats that did work — an idle hour should produce
            # near-silent logs (T-C06).
            if tasks_processed:
                logger.info("Heartbeat: %d task(s) processed this cycle", tasks_processed)

            await _sleep_until_wake(self._shutdown, wake_event, interval)

        await self._finish_worker_on_shutdown(session_factory)

    # ------------------------------------------------------------------
    # Worker: one checked-out batch, one task at a time (R5)
    # ------------------------------------------------------------------

    async def _process_batch(
        self,
        pending: list[Any],
        agent_id: uuid.UUID,
        collective_id: uuid.UUID,
        session_factory: Any,
        local_client: LocalLLMClient,
        cloud_client: Any,
        available_skills: dict[str, Any],
    ) -> None:
        """Execute one checked-out batch in priority order.

        Runs as a background asyncio task; the semaphore guarantees a single
        batch (and therefore a single LLM call) at a time even if a future
        change spawns overlapping workers. On cancellation (shutdown), every
        task that has not finished is requeued without burning an attempt (R6).
        """
        async with self._task_semaphore:
            self._unfinished_batch = list(pending)

            async def _exec(task: Any) -> None:
                self._current_task_count += 1
                async with session_factory() as session:
                    await _set_agent_status(session, agent_id, "busy")
                try:
                    await self._run_task(
                        task=task,
                        agent_id=agent_id,
                        collective_id=collective_id,
                        session_factory=session_factory,
                        local_client=local_client,
                        cloud_client=cloud_client,
                        available_skills=available_skills,
                        force_escalate=not self._ollama_healthy,
                    )
                    self._tasks_processed_since_heartbeat += 1
                except Exception:
                    logger.exception("Unhandled exception processing task %s", task.id)
                finally:
                    self._current_task_count -= 1
                # Reached only when the task ran to completion (or failed and
                # was handled) — a CancelledError skips this, keeping the task
                # in _unfinished_batch so shutdown requeues it (R6).
                if task in self._unfinished_batch:
                    self._unfinished_batch.remove(task)

            # Split by type so message tasks (human conversation) always run before
            # scheduled or system tasks within the same checkout batch.
            # memory_extraction tasks (T-A04) only run on idle cycles — they cost a
            # full local generation and must never delay a human reply.
            message_tasks = [t for t in pending if _is_message_task(t)]
            memory_tasks = [t for t in pending if _is_memory_extraction_task(t)]
            other_tasks = [
                t for t in pending
                if not _is_message_task(t) and not _is_memory_extraction_task(t)
            ]
            messages_this_cycle = len(message_tasks)

            try:
                for task in message_tasks:
                    if self._shutdown.is_set():
                        break
                    await _exec(task)

                for task in other_tasks:
                    if self._shutdown.is_set():
                        break
                    await _exec(task)
                    # After each non-message task, drain any message tasks that arrived
                    # via NOTIFY while we were busy — keeps conversation latency low.
                    if not self._shutdown.is_set():
                        async with session_factory() as session:
                            await process_incoming_messages(agent_id, collective_id, session)
                            urgent = await checkout_message_tasks(agent_id, session)
                        self._unfinished_batch.extend(urgent)
                        for msg_task in urgent:
                            if self._shutdown.is_set():
                                break
                            messages_this_cycle += 1
                            await _exec(msg_task)

                if memory_tasks and not (messages_this_cycle or self._shutdown.is_set()):
                    for mem_task in memory_tasks:
                        if self._shutdown.is_set():
                            break
                        await _exec(mem_task)
            except asyncio.CancelledError:
                # Shutdown cancelled us mid-task — requeue happens in finally.
                raise
            finally:
                # Anything still unfinished (deferred memory tasks, tasks skipped
                # by shutdown, the cancelled in-flight task) goes back to pending
                # without burning an attempt.
                leftover = list(self._unfinished_batch)
                if leftover:
                    async with session_factory() as session:
                        merged = [await session.merge(t) for t in leftover]
                        await requeue_unrun_tasks(merged, session)
                    logger.info("Requeued %d unfinished task(s)", len(leftover))
                self._unfinished_batch = []

    async def _finish_worker_on_shutdown(self, session_factory: Any) -> None:
        """Give the in-flight batch a short grace, then cancel it (R6).

        The worker's own finally-block requeues whatever did not finish, so a
        cancelled task is retried after restart instead of being lost.
        """
        worker = self._worker
        if worker is None or worker.done():
            return
        try:
            await asyncio.wait_for(asyncio.shield(worker), timeout=SHUTDOWN_GRACE_SECONDS)
            return
        except TimeoutError:
            logger.warning(
                "Worker still busy after %.0fs grace — cancelling and requeueing",
                SHUTDOWN_GRACE_SECONDS,
            )
        except Exception:
            logger.exception("Worker raised during shutdown grace period")
            return
        worker.cancel()
        try:
            await worker
        except asyncio.CancelledError:
            pass
        except Exception:
            logger.exception("Worker raised while cancelling on shutdown")

    # ------------------------------------------------------------------
    # Single-task execution
    # ------------------------------------------------------------------

    async def _run_task(
        self,
        task: Any,
        agent_id: uuid.UUID,
        collective_id: uuid.UUID,
        session_factory: Any,
        local_client: LocalLLMClient,
        cloud_client: Any,
        available_skills: dict[str, Any],
        force_escalate: bool = False,
    ) -> None:
        # Load instruction files every task cycle (not just at startup) so dashboard
        # edits take effect without a pod restart (P10-03).
        budget = self._local_context_budget
        async with session_factory() as session:
            instructions = await load_instructions(agent_id, session)
        system_context = await build_system_context(instructions, token_budget=budget)
        # T-B01: teach the model the skill-call protocol from the manifests —
        # never rely on a hand-written skills.md. Appended after budgeting:
        # the catalog is non-negotiable context, not trimmable guidance.
        system_context = augment_system_context(system_context, available_skills)

        # Load persistent agent memories for prompt injection.
        async with session_factory() as session:
            agent_memories = await load_memories_for_prompt(agent_id, collective_id, session)
        if TRUNCATION_MARKER in system_context:
            logger.warning(
                "Instruction context truncated to %d-token budget for task %s",
                budget,
                task.id,
            )
            async with session_factory() as session:
                await _write_agent_audit(
                    session,
                    agent_id,
                    "instruction_context_truncated",
                    {"task_id": str(task.id), "token_budget": budget},
                )

        initial_state = GraphState(
            task_id=str(task.id),
            agent_id=str(agent_id),
            collective_id=str(collective_id),
            task_description="",
            task_type="",
            system_context=system_context,
            agent_memories=agent_memories,
            conversation_history=[],
            escalate=False,
            escalation_reason="",
            escalation_method="",
            llm_result="",
            tokens_used=0,
            spawned_tasks=[],
            skill_call={},
            skill_result="",
            tool_messages=[],
            tool_iterations=0,
            executor="",
            spawn_rejected=0,
            error="",
            node_timings={},
        )
        runnable_config = {
            "configurable": {
                "session_factory": session_factory,
                "local_client": local_client,
                "cloud_client": cloud_client,
                "collective_id": collective_id,
                "task_obj": task,
                "agent_name": self._settings.agent_name,
                "available_skills": available_skills,
                "force_escalate": force_escalate,
            }
        }
        await self._graph.ainvoke(initial_state, config=runnable_config)

    async def _check_and_update_ollama_health(
        self,
        local_client: LocalLLMClient,
        agent_id: uuid.UUID,
        session_factory: Any,
    ) -> None:
        healthy = await local_client.health_check()
        if not healthy and self._ollama_healthy:
            self._ollama_healthy = False
            logger.warning("Ollama health check failed — switching to always-escalate mode")
            async with session_factory() as session:
                await _write_agent_audit(
                    session,
                    agent_id,
                    "ollama_unavailable",
                    {"reason": "health check timeout or connection error"},
                )
        elif healthy and not self._ollama_healthy:
            self._ollama_healthy = True
            logger.info("Ollama health check recovered — resuming normal escalation decisions")
            async with session_factory() as session:
                await _write_agent_audit(
                    session,
                    agent_id,
                    "ollama_recovered",
                    {"reason": "health check passed"},
                )


# ------------------------------------------------------------------
# Helpers
# ------------------------------------------------------------------

async def _sleep_until_wake(
    shutdown: asyncio.Event,
    wake_event: asyncio.Event,
    timeout: float,
) -> None:
    """Sleep until the heartbeat interval expires, a NOTIFY arrives, or shutdown fires."""
    wake_event.clear()
    shutdown_task = asyncio.create_task(shutdown.wait())
    notify_task = asyncio.create_task(wake_event.wait())
    try:
        done, pending = await asyncio.wait(
            [shutdown_task, notify_task],
            timeout=timeout,
            return_when=asyncio.FIRST_COMPLETED,
        )
    finally:
        for t in (shutdown_task, notify_task):
            t.cancel()


def _is_model_not_found(exc: Exception) -> bool:
    """True for Ollama's typed model-not-found error (ResponseError with HTTP 404).

    R3: classification is by exception type and status code only — never by
    substring-matching the error message.
    """
    return isinstance(exc, ollama.ResponseError) and exc.status_code == 404


async def _warmup_with_fallback(
    local_client: LocalLLMClient,
    host: str | None,
    max_tokens: int,
    agent_id: uuid.UUID,
    session_factory: Any,
) -> LocalLLMClient:
    """Warm up the configured model, falling back to the first installed model
    when it is not present on this node (T-C04).

    A missing model otherwise guarantees a 404 on every task — a working agent
    on the wrong model beats a dead agent on the right one. The swap is logged
    loudly and recorded as a local_model_fallback audit event.
    """
    try:
        await local_client.warmup()
        return local_client
    except Exception as exc:
        if not _is_model_not_found(exc):
            logger.warning(
                "Model warmup failed for '%s' on %s — will attempt inference anyway",
                local_client.model,
                host,
            )
            return local_client
        requested = local_client.model
        try:
            installed = await local_client.list_models()
        except Exception:
            installed = []
        if not installed:
            logger.error(
                "Model '%s' not found on %s and no installed models available — "
                "every local inference will fail until a model is pulled",
                requested,
                host,
            )
            return local_client
        fallback = installed[0]
        logger.error(
            "Model '%s' not found on %s — falling back to first installed model '%s'",
            requested,
            host,
            fallback,
        )
        async with session_factory() as session:
            await _write_agent_audit(
                session,
                agent_id,
                "local_model_fallback",
                {"requested_model": requested, "fallback_model": fallback},
            )
        client = LocalLLMClient(model=fallback, host=host, max_tokens=max_tokens)
        try:
            await client.warmup()
        except Exception:
            logger.warning(
                "Warmup of fallback model '%s' failed — will attempt inference anyway",
                fallback,
            )
        return client


def _log_worker_exception(task: asyncio.Task[None]) -> None:
    """Done-callback for the batch worker — surfaces crashes the loop never awaits."""
    if task.cancelled():
        return
    exc = task.exception()
    if exc is not None:
        logger.error("Task worker crashed: %r", exc, exc_info=exc)


async def _load_local_config_overrides(
    agent_id: uuid.UUID, session: Any
) -> tuple[str | None, int | None, int | None]:
    """Return (local_model, local_context_budget, local_max_tokens) from the agents table.

    Any of the three may be None (fall back to the env seed defaults).
    """
    result = await session.execute(
        text(
            "SELECT local_model, local_context_budget, local_max_tokens "
            "FROM agents WHERE id = :id"
        ),
        {"id": str(agent_id)},
    )
    row = result.one()
    return row[0], row[1], row[2]


async def _load_enabled_skills(agent_id: uuid.UUID, session: Any) -> list[str]:
    result = await session.execute(
        text("SELECT enabled_skills FROM agents WHERE id = :id"),
        {"id": str(agent_id)},
    )
    row = result.one()
    return list(row[0]) if row[0] else []


async def _register_agent(
    settings: AgentSettings, session: Any
) -> tuple[uuid.UUID, uuid.UUID]:
    """Self-register by unique agent name; return (agent_id, collective_id).

    An existing row (seeded, dashboard-created, or from a previous run) is
    adopted as-is — its id, collective, and config columns win. Otherwise a
    new row is inserted into the oldest collective (created as "default" if
    none exists), seeded with this process's env defaults.
    """
    result = await session.execute(
        text("SELECT id, collective_id FROM agents WHERE name = :name"),
        {"name": settings.agent_name},
    )
    row = result.one_or_none()
    if row is not None:
        return uuid.UUID(str(row[0])), uuid.UUID(str(row[1]))

    result = await session.execute(
        text("SELECT id FROM collectives ORDER BY created_at LIMIT 1")
    )
    crow = result.one_or_none()
    if crow is not None:
        collective_id = uuid.UUID(str(crow[0]))
    else:
        collective_id = uuid.uuid4()
        await session.execute(
            text(
                "INSERT INTO collectives (id, name, created_at)"
                " VALUES (:id, 'default', :now)"
                " ON CONFLICT (name) DO NOTHING"
            ),
            {"id": str(collective_id), "now": datetime.now(UTC)},
        )

    await session.execute(
        text(
            "INSERT INTO agents (id, collective_id, name, role, status,"
            " heartbeat_interval, local_model, local_context_budget,"
            " local_max_tokens, cloud_provider, cloud_model, created_at)"
            " VALUES (:id, :cid, :name, :role, 'offline', :interval, :model,"
            " :budget, :max_tokens, :cloud_provider, :cloud_model, :now)"
            " ON CONFLICT (name) DO NOTHING"
        ),
        {
            "id": str(uuid.uuid4()),
            "cid": str(collective_id),
            "name": settings.agent_name,
            "role": settings.agent_role,
            "interval": settings.heartbeat_interval,
            "model": settings.local_model,
            "budget": settings.local_context_budget,
            "max_tokens": settings.local_max_tokens,
            "cloud_provider": settings.cloud_provider,
            "cloud_model": settings.cloud_model,
            "now": datetime.now(UTC),
        },
    )
    await session.commit()

    # Re-select instead of trusting our own INSERT: a concurrent process
    # registering the same name may have won the ON CONFLICT race.
    result = await session.execute(
        text("SELECT id, collective_id FROM agents WHERE name = :name"),
        {"name": settings.agent_name},
    )
    row = result.one()
    logger.info("Registered agent %r (id=%s)", settings.agent_name, row[0])
    return uuid.UUID(str(row[0])), uuid.UUID(str(row[1]))


async def _load_cloud_config(
    agent_id: uuid.UUID, session: Any
) -> tuple[str | None, str | None, str | None]:
    """Return (cloud_provider, cloud_model, cloud_api_key_encrypted) from the agents row."""
    result = await session.execute(
        text(
            "SELECT cloud_provider, cloud_model, cloud_api_key_encrypted"
            " FROM agents WHERE id = :id"
        ),
        {"id": str(agent_id)},
    )
    row = result.one()
    return row[0], row[1], row[2]


async def _set_agent_status(session: Any, agent_id: uuid.UUID, status: str) -> None:
    await session.execute(
        text(
            "UPDATE agents SET status = :status, last_heartbeat_at = :now WHERE id = :id"
        ),
        {"status": status, "now": datetime.now(UTC), "id": str(agent_id)},
    )
    await session.commit()


def _build_cloud_client_decrypted(
    provider: str | None,
    model: str | None,
    key_encrypted: str | None,
    log: logging.Logger,
) -> Any:
    """Decrypt the stored API key and build the cloud LLM client.

    Fail-closed: without a master key or with an undecryptable value the agent
    runs local-only — the stored value is never treated as plaintext.
    """
    if not key_encrypted or not provider or not model:
        return None
    try:
        api_key = decrypt(key_encrypted)
    except MasterKeyMissingError:
        log.error(
            "PIGENTS_MASTER_KEY not set — cannot decrypt the stored cloud API key; "
            "cloud escalation disabled"
        )
        return None
    except ValueError:
        log.error("Failed to decrypt cloud API key — cloud LLM will be unavailable")
        return None
    return build_cloud_client(provider=provider, model=model, api_key=api_key)


async def _write_agent_audit(
    session: Any,
    agent_id: uuid.UUID,
    event_type: str,
    details: dict,  # type: ignore[type-arg]
) -> None:
    import json as _json

    await session.execute(
        text(
            "INSERT INTO audit_log (agent_id, event_type, details, recorded_at) "
            "VALUES (:agent_id, :event_type, :details, :now)"
        ),
        {
            "agent_id": str(agent_id),
            "event_type": event_type,
            "details": _json.dumps(details),
            "now": datetime.now(UTC),
        },
    )
    await session.commit()


def _is_message_task(task: Any) -> bool:
    """Return True if this task originated from a human message (type=message in payload)."""
    payload = task.payload if isinstance(task.payload, dict) else {}
    return payload.get("type") == "message"


def _is_memory_extraction_task(task: Any) -> bool:
    """Return True for low-priority memory_extraction housekeeping tasks (T-A04)."""
    payload = task.payload if isinstance(task.payload, dict) else {}
    return payload.get("type") == "memory_extraction"


async def _write_heartbeat_and_set_status(
    session: Any, agent_id: uuid.UUID, tasks_processed: int, status: str = "online"
) -> None:
    """Update agent status and write heartbeat log in a single session and commit."""
    now = datetime.now(UTC)
    await session.execute(
        text(
            "UPDATE agents SET status = :status, last_heartbeat_at = :now WHERE id = :id"
        ),
        {"status": status, "now": now, "id": str(agent_id)},
    )
    await session.execute(
        text(
            "INSERT INTO heartbeat_log (agent_id, status, tasks_processed, recorded_at) "
            "VALUES (:agent_id, 'ok', :tasks_processed, :now)"
        ),
        {"agent_id": str(agent_id), "tasks_processed": tasks_processed, "now": now},
    )
    await session.commit()
