"""LangGraph execution graph for one agent task cycle.

Graph nodes:
  load_context → escalation_decision → execute_local / execute_cloud
               → write_result → write_audit → END
  execute_* ⇄ use_skill  (tool loop, T-B03 — skill results feed back into the
               initiating executor, capped at MAX_TOOL_ITERATIONS)
  load_context → run_memory_extraction → write_result  (type=memory_extraction)
  load_context → run_housekeeping → write_result       (type=housekeeping, T-C05)

External resources (LLM clients, DB session factory) are injected via the
LangGraph RunnableConfig "configurable" mechanism so nodes stay pure functions.
"""
from __future__ import annotations

import json
import logging
import time
import uuid
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, cast

from langchain_core.runnables import RunnableConfig
from langgraph.graph import END, StateGraph
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import CursorResult, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from typing_extensions import TypedDict

from pigents.agent import metrics
from pigents.agent.parsing import extract_json_object
from pigents.db.models import Task
from pigents.llm.base import LLMClient
from pigents.llm.local import LocalLLMClient
from pigents.tasks.board import (
    complete_task,
    create_task,
    create_task_for_agent,
    fail_task,
)

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Graph state
# ---------------------------------------------------------------------------

class GraphState(TypedDict):
    task_id: str
    agent_id: str
    collective_id: str
    task_description: str
    # task type from payload (e.g. "message") — used to gate memory extraction
    task_type: str
    # assembled instruction-file context (P10-03); becomes the chat system message.
    # Must stay byte-identical across calls so Ollama can reuse its prompt-prefix
    # KV cache — never embed timestamps or per-task data here.
    system_context: str
    # persistent memories from agent_memory table, formatted for prompt injection
    agent_memories: str
    # structured prior exchanges for message tasks: [{"role": "human"|"assistant", "text": str}]
    conversation_history: list[dict[str, Any]]
    # set during escalation_decision
    escalate: bool
    escalation_reason: str
    # how the escalation decision was made (P11-02)
    escalation_method: str
    # set during execution
    llm_result: str
    tokens_used: int
    # subtasks to create after execution (list of {for_agent, payload})
    spawned_tasks: list[dict[str, Any]]
    # skill invocation parsed from LLM output: {"skill": str, "input": dict}
    skill_call: dict[str, Any]
    # JSON output returned by the skill subprocess
    skill_result: str
    # tool-loop exchange appended after the task message (T-B03):
    # assistant skill_call output + user-role tool results, in order
    tool_messages: list[dict[str, Any]]
    # completed skill invocations this task — capped at MAX_TOOL_ITERATIONS
    tool_iterations: int
    # which execute node initiated the current tool loop ("execute_local"/"execute_cloud")
    executor: str
    # spawn directives dropped by validation (T-B05), surfaced in the audit row
    spawn_rejected: int
    # set if an exception occurs
    error: str
    # per-node wall-clock durations in seconds — keys are node names, merged across nodes
    node_timings: Annotated[dict[str, float], lambda a, b: {**a, **b}]


# ---------------------------------------------------------------------------
# Helpers — resource extraction from config
# ---------------------------------------------------------------------------

def _session_factory(config: RunnableConfig) -> async_sessionmaker[AsyncSession]:
    return cast(async_sessionmaker[AsyncSession], config["configurable"]["session_factory"])


def _local_client(config: RunnableConfig) -> LocalLLMClient:
    return cast(LocalLLMClient, config["configurable"]["local_client"])


def _cloud_client(config: RunnableConfig) -> LLMClient | None:
    return cast("LLMClient | None", config["configurable"]["cloud_client"])


def _task_obj(config: RunnableConfig) -> Task:
    return cast(Task, config["configurable"]["task_obj"])


def _collective_id(config: RunnableConfig) -> uuid.UUID:
    return cast(uuid.UUID, config["configurable"]["collective_id"])


def _available_skills(config: RunnableConfig) -> dict[str, Any]:
    return config["configurable"].get("available_skills") or {}


def _agent_name(config: RunnableConfig) -> str:
    return config["configurable"].get("agent_name") or ""


def _accum_timing(state: GraphState, node: str, elapsed: float) -> dict[str, float]:
    """Accumulate a node timing — tool-loop nodes run multiple times per task
    and the node_timings dict-merge reducer would otherwise overwrite, not sum."""
    prior = (state.get("node_timings") or {}).get(node, 0.0)
    return {node: round(prior + elapsed, 3)}


def _assemble_messages(state: GraphState) -> list[dict[str, Any]]:
    """Assemble the chat-format message list from all context layers (T-A01).

    Structure: one system message (instruction files only), then one
    user/assistant message per conversation_history entry, then the current
    task text as a user message, then any tool-loop exchange from
    tool_messages (T-B03). Empty sections are omitted.

    Agent memories are prefixed onto the *first user message*, not the system
    block (T-D02): memories change whenever extraction runs, and Ollama only
    reuses its prompt-prefix KV cache while the leading bytes of the prompt
    are identical to the previous call.
    """
    system_context = (state.get("system_context") or "").strip()
    agent_memories = (state.get("agent_memories") or "").strip()
    history: list[dict[str, Any]] = state.get("conversation_history") or []

    messages: list[dict[str, Any]] = []

    if system_context:
        messages.append({"role": "system", "content": system_context})

    for entry in history:
        role = "user" if entry.get("role") == "human" else "assistant"
        messages.append({"role": role, "content": entry.get("text", "")})

    messages.append({"role": "user", "content": state["task_description"]})

    if agent_memories:
        for msg in messages:
            if msg["role"] == "user":
                msg["content"] = (
                    f"What I remember:\n{agent_memories}\n\n{msg['content']}"
                )
                break

    messages.extend(state.get("tool_messages") or [])
    return messages


# ---------------------------------------------------------------------------
# Nodes
# ---------------------------------------------------------------------------

async def load_context(state: GraphState, config: RunnableConfig) -> dict[str, Any]:
    t0 = time.perf_counter()
    task = _task_obj(config)
    payload = task.payload if isinstance(task.payload, dict) else {}
    description = payload.get("description", str(task.payload))
    preset_spawns: list[dict[str, Any]] = payload.get("spawn_tasks", [])
    task_type: str = payload.get("type", "")
    history: list[dict[str, Any]] = payload.get("conversation_history") or []

    elapsed = time.perf_counter() - t0
    logger.debug("node load_context completed in %.3fs", elapsed)
    return {
        "task_description": description,
        "task_type": task_type,
        "conversation_history": history,
        "spawned_tasks": preset_spawns,
        "error": "",
        "node_timings": {"load_context": round(elapsed, 3)},
    }


_CLOUD_KEYWORDS: frozenset[str] = frozenset([
    "implement", "generate", "debug", "traceback", "refactor",
    "write a", "write me", "create a script", "fix this",
])


def _heuristic_escalation(description: str, task_type: str = "message") -> tuple[str, bool, str]:
    """Return (method, escalate, reason) for any task type (T-A03).

    Pure rule-based — never calls the LLM. Callers must apply the
    no-cloud-client and forced-cloud overrides before consulting this.
    """
    if task_type != "message":
        # Background tasks (scheduled/system/spawned): nobody is waiting on token
        # spend and quality matters more than cost — default to cloud.
        return (
            "heuristic_cloud",
            True,
            f"heuristic: non-message task type ({task_type or 'unknown'}) — default cloud",
        )

    lower = description.lower()
    has_complexity = "```" in description or any(kw in lower for kw in _CLOUD_KEYWORDS)

    if has_complexity:
        return "heuristic_cloud", True, "heuristic: high-complexity keyword or code block"
    if len(description) <= 500:
        return "heuristic_local", False, "heuristic: short simple message"
    # Long with no keywords: exactly where a 1B local model fails — go cloud.
    return "heuristic_cloud", True, "heuristic: long ambiguous message — default cloud"


async def escalation_decision_node(state: GraphState, config: RunnableConfig) -> dict[str, Any]:
    t0 = time.perf_counter()

    # No cloud client — always local.
    if _cloud_client(config) is None:
        elapsed = time.perf_counter() - t0
        return {
            "escalate": False,
            "escalation_reason": "no cloud client configured",
            "escalation_method": "no_cloud_client",
            "node_timings": {"escalation_decision": round(elapsed, 3)},
        }

    # Ollama is unresponsive — force cloud.
    if config["configurable"].get("force_escalate"):
        elapsed = time.perf_counter() - t0
        return {
            "escalate": True,
            "escalation_reason": "ollama_unavailable — forced escalation to cloud",
            "escalation_method": "forced_cloud",
            "node_timings": {"escalation_decision": round(elapsed, 3)},
        }

    method, escalate, reason = _heuristic_escalation(
        state["task_description"], state.get("task_type") or ""
    )
    elapsed = time.perf_counter() - t0
    logger.debug("node escalation_decision heuristic=%s in %.3fs", method, elapsed)
    return {
        "escalate": escalate,
        "escalation_reason": reason,
        "escalation_method": method,
        "node_timings": {"escalation_decision": round(elapsed, 3)},
    }


async def execute_local(state: GraphState, config: RunnableConfig) -> dict[str, Any]:
    t0 = time.perf_counter()
    try:
        result, tokens = await _local_client(config).chat(_assemble_messages(state))
        elapsed = time.perf_counter() - t0
        metrics.record_tokens("local", tokens)
        logger.info("node execute_local completed in %.3fs (%d tokens)", elapsed, tokens)
        spawned, rejected = _merge_spawn_directives(state, result, _agent_name(config))
        return {
            "llm_result": result,
            "tokens_used": state.get("tokens_used", 0) + tokens,
            "executor": "execute_local",
            "spawned_tasks": spawned,
            "spawn_rejected": state.get("spawn_rejected", 0) + rejected,
            "skill_call": _extract_skill_call(result),
            "node_timings": _accum_timing(state, "execute_local", elapsed),
        }
    except Exception as exc:
        elapsed = time.perf_counter() - t0
        logger.exception(
            "Local execution failed for task %s after %.3fs", state["task_id"], elapsed
        )
        return {"error": str(exc), "node_timings": _accum_timing(state, "execute_local", elapsed)}


async def execute_cloud(state: GraphState, config: RunnableConfig) -> dict[str, Any]:
    t0 = time.perf_counter()
    messages = _assemble_messages(state)
    try:
        cloud = _cloud_client(config)
        if cloud is None:
            raise RuntimeError("cloud client not configured")
        result, tokens = await cloud.chat(messages)
        escalation_method = state.get("escalation_method", "")
    except Exception as cloud_exc:
        # T-A05: a degraded local answer beats a dead chat — one local attempt
        # before failing the task. Skipped when Ollama is already known-bad.
        logger.warning(
            "Cloud execution failed for task %s (%s) — attempting local fallback",
            state["task_id"],
            cloud_exc,
        )
        if config["configurable"].get("force_escalate"):
            elapsed = time.perf_counter() - t0
            return {
                "error": str(cloud_exc),
                "node_timings": _accum_timing(state, "execute_cloud", elapsed),
            }
        try:
            result, tokens = await _local_client(config).chat(messages)
            escalation_method = "cloud_fallback_local"
        except Exception:
            elapsed = time.perf_counter() - t0
            logger.exception(
                "Local fallback also failed for task %s after %.3fs", state["task_id"], elapsed
            )
            return {
                "error": str(cloud_exc),
                "node_timings": _accum_timing(state, "execute_cloud", elapsed),
            }

    elapsed = time.perf_counter() - t0
    # cloud_fallback_local means the cloud call failed and these tokens were
    # actually generated locally — attribute them to the right tier (T-F01).
    tier = "local" if escalation_method == "cloud_fallback_local" else "cloud"
    metrics.record_tokens(tier, tokens)
    logger.info("node execute_cloud completed in %.3fs (%d tokens)", elapsed, tokens)
    spawned, rejected = _merge_spawn_directives(state, result, _agent_name(config))
    return {
        "llm_result": result,
        "tokens_used": state.get("tokens_used", 0) + tokens,
        "escalation_method": escalation_method,
        "executor": "execute_cloud",
        "spawned_tasks": spawned,
        "spawn_rejected": state.get("spawn_rejected", 0) + rejected,
        "skill_call": _extract_skill_call(result),
        "node_timings": _accum_timing(state, "execute_cloud", elapsed),
    }


# Max skill invocations per task (T-B03). Pi-realistic: every loop iteration
# costs a full local inference, so two tool calls is already ~2× the latency.
MAX_TOOL_ITERATIONS = 2


async def use_skill(state: GraphState, config: RunnableConfig) -> dict[str, Any]:
    """Run a skill requested by the LLM in an isolated subprocess (P4-04, SKL-04).

    The result is appended to tool_messages and fed back to the executor that
    initiated the call (T-B03) — the model, not the human, sees the raw JSON.
    Skill errors (including unknown skills) take the same path so the model
    can recover or answer without the tool.
    """
    t0 = time.perf_counter()
    from pigents.skills.host_api import HostAPI
    from pigents.skills.loader import run_skill

    call = state.get("skill_call") or {}
    skill_name = call.get("skill", "")
    skill_input = dict(call.get("input") or {})

    available = _available_skills(config)
    if skill_name not in available:
        msg = f"Skill '{skill_name}' is not available to this agent"
        logger.warning(msg)
        result: dict[str, Any] = {"error": msg}
    else:
        # The skill subprocess gets no credentials or identity — platform
        # services go through the host-call API, scoped to this agent here.
        host_api = HostAPI(
            session_factory=_session_factory(config),
            agent_id=uuid.UUID(state["agent_id"]),
            collective_id=uuid.UUID(state["collective_id"]),
        )
        logger.info("Invoking skill '%s' for task %s", skill_name, state["task_id"])
        result = await run_skill(
            available[skill_name].path, skill_input, host_api=host_api
        )
        if "error" in result:
            logger.warning("Skill '%s' returned error: %s", skill_name, result["error"])

    skill_result_json = json.dumps(result)
    iterations = int(state.get("tool_iterations") or 0) + 1

    feedback = f"Tool result for {skill_name}: {skill_result_json}"
    if iterations >= MAX_TOOL_ITERATIONS:
        feedback += "\n\nAnswer the user now without using tools."

    tool_messages = list(state.get("tool_messages") or [])
    tool_messages.append({"role": "assistant", "content": state.get("llm_result", "")})
    tool_messages.append({"role": "user", "content": feedback})

    elapsed = time.perf_counter() - t0
    logger.info(
        "node use_skill '%s' completed in %.3fs (iteration %d/%d)",
        skill_name, elapsed, iterations, MAX_TOOL_ITERATIONS,
    )
    return {
        "skill_result": skill_result_json,
        "skill_call": {},
        "tool_messages": tool_messages,
        "tool_iterations": iterations,
        "node_timings": _accum_timing(state, "use_skill", elapsed),
    }


async def write_result(state: GraphState, config: RunnableConfig) -> dict[str, Any]:
    t0 = time.perf_counter()
    factory = _session_factory(config)
    task = _task_obj(config)
    async with factory() as session:
        task = await session.merge(task)
        payload = dict(task.payload) if isinstance(task.payload, dict) else {}
        if state.get("error"):
            await fail_task(task, state["error"], session)
        else:
            await complete_task(task, {"output": state.get("llm_result", "")}, session)
            platform = payload.get("platform")
            platform_chat_id = payload.get("platform_chat_id")
            if payload.get("type") == "message" and platform and platform_chat_id:
                from pigents.messaging.router import create_outbound_message
                await create_outbound_message(
                    content={"text": state.get("llm_result", "")},
                    platform=platform,
                    platform_chat_id=platform_chat_id,
                    collective_id=uuid.UUID(state["collective_id"]),
                    from_agent_id=uuid.UUID(state["agent_id"]),
                    session=session,
                    platform_thread_id=payload.get("platform_thread_id"),
                )
                await session.commit()
    elapsed = time.perf_counter() - t0
    logger.debug("node write_result completed in %.3fs", elapsed)
    return {"node_timings": {"write_result": round(elapsed, 3)}}


async def spawn_subtasks(state: GraphState, config: RunnableConfig) -> dict[str, Any]:
    """Create tasks for other agents declared in spawned_tasks (TSK-07)."""
    t0 = time.perf_counter()
    directives = state.get("spawned_tasks") or []
    if not directives:
        elapsed = time.perf_counter() - t0
        return {"node_timings": {"spawn_subtasks": round(elapsed, 3)}}

    factory = _session_factory(config)
    collective_id = _collective_id(config)
    parent_task_id = uuid.UUID(state["task_id"])
    creator_id = uuid.UUID(state["agent_id"])

    async with factory() as session:
        for directive in directives:
            for_agent = directive.get("for_agent")
            payload = directive.get("payload") or {}
            if not for_agent:
                logger.warning(
                    "spawn_subtasks: directive missing for_agent, skipping: %s", directive
                )
                continue
            try:
                task = await create_task_for_agent(
                    for_agent_name=for_agent,
                    collective_id=collective_id,
                    session=session,
                    created_by_agent_id=creator_id,
                    parent_task_id=parent_task_id,
                    payload=payload,
                )
                logger.info(
                    "Spawned task %s for agent %r (parent %s)", task.id, for_agent, parent_task_id
                )
            except ValueError:
                logger.warning("spawn_subtasks: unknown agent %r — skipping", for_agent)
    elapsed = time.perf_counter() - t0
    return {"node_timings": {"spawn_subtasks": round(elapsed, 3)}}


async def write_audit(state: GraphState, config: RunnableConfig) -> dict[str, Any]:
    t0 = time.perf_counter()
    factory = _session_factory(config)
    timings = dict(state.get("node_timings") or {})
    response_time_ms = round(sum(timings.values()) * 1000)
    async with factory() as session:
        await session.execute(
            text(
                "INSERT INTO audit_log (agent_id, event_type, details, recorded_at) "
                "VALUES (:agent_id, :event_type, :details, :now)"
            ),
            {
                "agent_id": state["agent_id"],
                "event_type": "task_completed" if not state.get("error") else "task_failed",
                "details": json.dumps(
                    {
                        "task_id": state["task_id"],
                        "escalate": state.get("escalate"),
                        "escalation_reason": state.get("escalation_reason"),
                        "escalation_method": state.get("escalation_method"),
                        "tokens_used": state.get("tokens_used", 0),
                        "tool_iterations": state.get("tool_iterations", 0),
                        "spawn_rejected": state.get("spawn_rejected", 0),
                        "error": state.get("error") or None,
                        "node_timings": timings,
                        "response_time_ms": response_time_ms,
                    }
                ),
                "now": datetime.now(UTC),
            },
        )
        await session.commit()
    # Emit Prometheus metrics for trend analysis in Grafana (T-F01). write_audit
    # is the single terminal node every task path reaches, so duration and
    # failure are counted exactly once here.
    metrics.record_task(
        method=state.get("escalation_method") or "none",
        node=metrics.node_label(_agent_name(config)),
        duration_seconds=response_time_ms / 1000,
        error=state.get("error") or None,
    )
    elapsed = time.perf_counter() - t0
    timings["write_audit"] = round(elapsed, 3)
    total = sum(timings.values())
    logger.info(
        "Task %s complete — total %.3fs | %s",
        state["task_id"],
        total,
        " | ".join(f"{k}={v:.3f}s" for k, v in timings.items()),
    )
    return {}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _extract_skill_call(llm_result: str) -> dict[str, Any]:
    """Parse {"skill_call": {"skill": str, "input": dict}} from LLM output, or return {}.

    Tolerant of surrounding prose and markdown fences (T-B02) — small models
    always wrap the JSON in chatter no matter what the prompt says.
    """
    parsed = extract_json_object(llm_result or "", ("skill_call",))
    if parsed:
        call = parsed.get("skill_call")
        if isinstance(call, dict) and isinstance(call.get("skill"), str):
            return call
    return {}


# --- Spawn/delegation guardrails (T-B05) -----------------------------------

# Hard cap on tasks one parent task may spawn — a small model that learns the
# protocol will happily fan out unbounded work.
MAX_SPAWNED_TASKS = 3


class _SpawnPayload(BaseModel):
    model_config = {"extra": "allow"}

    description: str = Field(min_length=1, max_length=2000)


class _SpawnDirective(BaseModel):
    for_agent: str = Field(min_length=1, max_length=100)
    payload: _SpawnPayload


def _merge_spawn_directives(
    state: GraphState, llm_result: str, agent_name: str
) -> tuple[list[dict[str, Any]], int]:
    """Merge pre-configured spawn_tasks with directives embedded in the LLM output.

    The LLM can embed a JSON object anywhere in its output (prose/fences
    tolerated, T-B02) with a "spawn_tasks" key:
      {"spawn_tasks": [{"for_agent": "dennis", "payload": {"description": "..."}}]}

    Every directive — preset or model-emitted — is validated (T-B05):
    for_agent and payload.description are required and length-capped,
    self-targeting is refused (infinite-loop risk), and the total is capped at
    MAX_SPAWNED_TASKS. Returns (valid_directives, rejected_count).
    """
    candidates: list[dict[str, Any]] = list(state.get("spawned_tasks") or [])
    parsed = extract_json_object(llm_result or "", ("spawn_tasks",))
    if parsed:
        llm_spawns = parsed.get("spawn_tasks") or []
        if isinstance(llm_spawns, dict):
            llm_spawns = [llm_spawns]
        if isinstance(llm_spawns, list):
            candidates.extend(llm_spawns)

    valid: list[dict[str, Any]] = []
    rejected = 0
    for directive in candidates:
        if not isinstance(directive, dict):
            logger.warning("spawn directive rejected (not an object): %r", directive)
            rejected += 1
            continue
        try:
            model = _SpawnDirective(**directive)
        except (ValidationError, TypeError) as exc:
            logger.warning("spawn directive rejected (invalid): %s — %s", directive, exc)
            rejected += 1
            continue
        if agent_name and model.for_agent == agent_name:
            logger.warning(
                "spawn directive rejected (self-targeting agent %r)", agent_name
            )
            rejected += 1
            continue
        if len(valid) >= MAX_SPAWNED_TASKS:
            logger.warning(
                "spawn directive rejected (cap of %d reached): %s",
                MAX_SPAWNED_TASKS,
                directive,
            )
            rejected += 1
            continue
        valid.append(directive)
    return valid, rejected


# ---------------------------------------------------------------------------
# Memory extraction (T-A04: low-priority board task, off the hot path)
# ---------------------------------------------------------------------------

_EXTRACTION_PROMPT = """\
Human said: {user_message}
You replied: {agent_response}

Extract stable facts about the user worth remembering (name, role, preferences, corrections).
Output ONLY a JSON array on one line. No markdown. No explanation.
Use snake_case keys. If nothing notable: []
Example: [{{"key":"user_name","value":"Alice"}},{{"key":"user_role","value":"developer"}}]"""


async def _do_memory_extraction(
    user_message: str,
    agent_response: str,
    agent_id: uuid.UUID,
    collective_id: uuid.UUID,
    local_client: LocalLLMClient,
    session_factory: Any,
) -> int:
    """Extract memorable user facts from one exchange and persist to agent_memory.

    Returns the number of facts written. Parse failures write nothing — the
    surrounding task's retry/audit machinery handles real errors.
    """
    from pigents.agent.memory import AgentMemory

    prompt = _EXTRACTION_PROMPT.format(
        user_message=user_message[:400],
        agent_response=agent_response[:400],
    )
    raw = await local_client.complete(prompt)
    raw = raw.strip().removeprefix("```json").removeprefix("```").removesuffix("```").strip()
    try:
        facts = json.loads(raw)
    except json.JSONDecodeError:
        logger.debug("Memory extraction: unparseable output for agent %s", agent_id)
        return 0
    if not isinstance(facts, list) or not facts:
        return 0
    mem = AgentMemory(agent_id, collective_id, session_factory)
    written = 0
    for fact in facts:
        if not isinstance(fact, dict):
            continue
        key = str(fact.get("key", "")).strip().lower().replace(" ", "_")
        value = fact.get("value")
        if key and value is not None:
            await mem.write(key, str(value))
            written += 1
    if written:
        logger.info("Memory extraction: stored %d fact(s) for agent %s", written, agent_id)
    return written


async def run_memory_extraction(state: GraphState, config: RunnableConfig) -> dict[str, Any]:
    """Process a type=memory_extraction task: one local generation, facts to agent_memory.

    Runs only on idle heartbeats (the core loop requeues these while message
    tasks are flowing), so it never queues a human reply behind housekeeping.
    """
    t0 = time.perf_counter()
    task = _task_obj(config)
    payload = task.payload if isinstance(task.payload, dict) else {}
    exchange = payload.get("exchange") or {}
    try:
        written = await _do_memory_extraction(
            user_message=str(exchange.get("user_message", "")),
            agent_response=str(exchange.get("agent_response", "")),
            agent_id=uuid.UUID(state["agent_id"]),
            collective_id=uuid.UUID(state["collective_id"]),
            local_client=_local_client(config),
            session_factory=_session_factory(config),
        )
        elapsed = time.perf_counter() - t0
        logger.info("node run_memory_extraction completed in %.3fs (%d facts)", elapsed, written)
        return {
            "llm_result": f"memory_extraction: stored {written} fact(s)",
            "node_timings": {"run_memory_extraction": round(elapsed, 3)},
        }
    except Exception as exc:
        elapsed = time.perf_counter() - t0
        logger.exception("Memory extraction task %s failed after %.3fs", state["task_id"], elapsed)
        return {"error": str(exc), "node_timings": {"run_memory_extraction": round(elapsed, 3)}}


async def extract_memory(state: GraphState, config: RunnableConfig) -> dict[str, Any]:
    """Enqueue a low-priority memory_extraction task after a chat reply (T-A04).

    No NOTIFY — the task rides the next idle heartbeat instead of stealing the
    single-threaded Ollama from the user's next message.
    """
    t0 = time.perf_counter()

    if state.get("task_type") != "message" or not (state.get("llm_result") or "").strip():
        elapsed = time.perf_counter() - t0
        return {"node_timings": {"extract_memory": round(elapsed, 3)}}

    factory = _session_factory(config)
    agent_id = uuid.UUID(state["agent_id"])
    try:
        async with factory() as session:
            await create_task(
                collective_id=uuid.UUID(state["collective_id"]),
                session=session,
                assigned_agent_id=agent_id,
                created_by_agent_id=agent_id,
                payload={
                    "type": "memory_extraction",
                    "description": "Extract memorable facts from the last exchange",
                    "exchange": {
                        "user_message": state["task_description"][:400],
                        "agent_response": state["llm_result"][:400],
                    },
                },
                max_attempts=1,
                notify=False,
            )
    except Exception:
        logger.warning(
            "Failed to enqueue memory_extraction task for agent %s", agent_id, exc_info=True
        )
    elapsed = time.perf_counter() - t0
    logger.debug("node extract_memory enqueued board task in %.3fs", elapsed)
    return {"node_timings": {"extract_memory": round(elapsed, 3)}}


# ---------------------------------------------------------------------------
# Housekeeping (T-C05: retention for append-only tables, no LLM call)
# ---------------------------------------------------------------------------

# Retention windows in days, applied by the daily housekeeping schedule.
HOUSEKEEPING_RETENTION_DAYS = {
    "heartbeat_log": 7,
    "audit_log": 90,
    "messages": 30,  # delivered outbound messages only
}

_HOUSEKEEPING_STATEMENTS = {
    "heartbeat_log": "DELETE FROM heartbeat_log WHERE recorded_at < :cutoff",
    "audit_log": "DELETE FROM audit_log WHERE recorded_at < :cutoff",
    "messages": (
        "DELETE FROM messages WHERE delivered_at IS NOT NULL AND delivered_at < :cutoff"
    ),
}


async def run_housekeeping(state: GraphState, config: RunnableConfig) -> dict[str, Any]:
    """Process a type=housekeeping task: delete expired rows from append-only tables.

    Pure SQL — never touches the LLM, so it can run as a daily schedule without
    competing for the single-threaded Ollama.
    """
    t0 = time.perf_counter()
    factory = _session_factory(config)
    now = datetime.now(UTC)
    deleted: dict[str, int] = {}
    try:
        async with factory() as session:
            for table, days in HOUSEKEEPING_RETENTION_DAYS.items():
                cutoff = now - timedelta(days=days)
                result = await session.execute(
                    text(_HOUSEKEEPING_STATEMENTS[table]), {"cutoff": cutoff}
                )
                deleted[table] = cast(CursorResult[Any], result).rowcount or 0
            await session.commit()
        elapsed = time.perf_counter() - t0
        summary = ", ".join(f"{table}={count}" for table, count in deleted.items())
        logger.info("node run_housekeeping completed in %.3fs (%s)", elapsed, summary)
        return {
            "llm_result": f"housekeeping: deleted {summary}",
            "node_timings": {"run_housekeeping": round(elapsed, 3)},
        }
    except Exception as exc:
        elapsed = time.perf_counter() - t0
        logger.exception("Housekeeping task %s failed after %.3fs", state["task_id"], elapsed)
        return {"error": str(exc), "node_timings": {"run_housekeeping": round(elapsed, 3)}}


# ---------------------------------------------------------------------------
# Routing
# ---------------------------------------------------------------------------

def _route_after_load(state: GraphState) -> str:
    if state.get("task_type") == "memory_extraction":
        return "run_memory_extraction"
    if state.get("task_type") == "housekeeping":
        return "run_housekeeping"
    return "escalation_decision"


def _route_after_escalation(state: GraphState) -> str:
    return "execute_cloud" if state.get("escalate") else "execute_local"


def _route_after_execute(state: GraphState) -> str:
    if state.get("error"):
        return "write_result"
    if state.get("skill_call") and int(state.get("tool_iterations") or 0) < MAX_TOOL_ITERATIONS:
        return "use_skill"
    return "write_result"


def _route_after_skill(state: GraphState) -> str:
    """Loop back into the executor that initiated the tool call (T-B03)."""
    return state.get("executor") or "execute_local"


# ---------------------------------------------------------------------------
# Graph factory
# ---------------------------------------------------------------------------

def build_graph() -> Any:
    builder: StateGraph[GraphState] = StateGraph(GraphState)

    builder.add_node("load_context", load_context)
    builder.add_node("escalation_decision", escalation_decision_node)
    builder.add_node("execute_local", execute_local)
    builder.add_node("execute_cloud", execute_cloud)
    builder.add_node("use_skill", use_skill)
    builder.add_node("run_memory_extraction", run_memory_extraction)
    builder.add_node("run_housekeeping", run_housekeeping)
    builder.add_node("write_result", write_result)
    builder.add_node("spawn_subtasks", spawn_subtasks)
    builder.add_node("write_audit", write_audit)
    builder.add_node("extract_memory", extract_memory)

    builder.set_entry_point("load_context")
    builder.add_conditional_edges(
        "load_context",
        _route_after_load,
        {
            "escalation_decision": "escalation_decision",
            "run_memory_extraction": "run_memory_extraction",
            "run_housekeeping": "run_housekeeping",
        },
    )
    builder.add_conditional_edges(
        "escalation_decision",
        _route_after_escalation,
        {"execute_local": "execute_local", "execute_cloud": "execute_cloud"},
    )
    builder.add_conditional_edges(
        "execute_local",
        _route_after_execute,
        {"use_skill": "use_skill", "write_result": "write_result"},
    )
    builder.add_conditional_edges(
        "execute_cloud",
        _route_after_execute,
        {"use_skill": "use_skill", "write_result": "write_result"},
    )
    builder.add_conditional_edges(
        "use_skill",
        _route_after_skill,
        {"execute_local": "execute_local", "execute_cloud": "execute_cloud"},
    )
    builder.add_edge("run_memory_extraction", "write_result")
    builder.add_edge("run_housekeeping", "write_result")
    builder.add_edge("write_result", "spawn_subtasks")
    builder.add_edge("spawn_subtasks", "write_audit")
    builder.add_edge("write_audit", "extract_memory")
    builder.add_edge("extract_memory", END)

    return builder.compile()
