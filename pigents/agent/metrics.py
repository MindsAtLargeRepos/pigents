"""Prometheus metrics for the agent (T-F01).

The cluster's target monitoring stack is Prometheus + Grafana. These metrics
exist for *trend* analysis there; the audit_log → SQL → dashboard path is
unchanged and remains the source of per-task detail.

Three metrics, kept deliberately low-cardinality so a Pi-hosted Prometheus
isn't overwhelmed:

  * ``pigents_task_duration_seconds{method,node}`` — histogram of end-to-end
    task time. ``method`` is the audit ``escalation_method`` (heuristic_local,
    heuristic_cloud, forced_cloud, cloud_fallback_local, no_cloud_client, none);
    ``node`` is the physical node serving the agent.
  * ``pigents_llm_tokens_total{tier}`` — generated tokens by inference tier
    (``local`` / ``cloud``).
  * ``pigents_tasks_failed_total{reason}`` — failures bucketed into a fixed set
    of reasons (see :func:`classify_failure`).

prometheus_client serves the default registry from a background thread, which
coexists with the asyncio heartbeat loop without blocking it.
"""
from __future__ import annotations

import logging
import os

from prometheus_client import Counter, Histogram, start_http_server

logger = logging.getLogger(__name__)

DEFAULT_METRICS_PORT = 9100

# Buckets tuned for Pi-4 reality: a local reply runs tens of seconds (~4 tok/s),
# a cloud round-trip a few. The 120/180/300 tail catches wedged generations.
_DURATION_BUCKETS = (0.5, 1, 2, 5, 10, 15, 30, 60, 90, 120, 180, 300)

task_duration_seconds = Histogram(
    "pigents_task_duration_seconds",
    "End-to-end task processing time, by execution method and node.",
    labelnames=("method", "node"),
    buckets=_DURATION_BUCKETS,
)

llm_tokens_total = Counter(
    "pigents_llm_tokens_total",
    "Total LLM tokens generated, split by inference tier (local/cloud).",
    labelnames=("tier",),
)

tasks_failed_total = Counter(
    "pigents_tasks_failed_total",
    "Total tasks that ended in error, by categorised failure reason.",
    labelnames=("reason",),
)

_server_started = False


def node_label(agent_name: str) -> str:
    """Physical node serving the agent.

    ``NODE_NAME`` is injected via the Kubernetes downward API
    (``spec.nodeName``) in-cluster; the agent name is the dev/test fallback so
    the label is never empty.
    """
    return os.environ.get("NODE_NAME") or agent_name or "unknown"


def classify_failure(error: str) -> str:
    """Collapse an arbitrary error string into a bounded reason label.

    Raw error text (timeouts, tracebacks, model names) would explode the
    counter's cardinality, so map it onto a small fixed set.
    """
    e = (error or "").lower()
    if not e:
        return "unknown"
    if "stale_message" in e:
        return "stale_message"
    if "cancelled by user" in e:
        return "cancelled"
    if "timed out" in e or "timeout" in e:
        return "timeout"
    if "not found" in e or "404" in e:
        return "model_not_found"
    if "rate" in e and "limit" in e:
        return "rate_limit"
    if "connect" in e or "connection" in e:
        return "connection"
    return "other"


def record_tokens(tier: str, count: int) -> None:
    """Add ``count`` generated tokens to the ``tier`` (local/cloud) total."""
    if count:
        llm_tokens_total.labels(tier=tier).inc(count)


def record_task(method: str, node: str, duration_seconds: float, error: str | None) -> None:
    """Observe a finished task: always its duration, and a failure if it errored."""
    task_duration_seconds.labels(method=method or "none", node=node).observe(
        max(duration_seconds, 0.0)
    )
    if error:
        tasks_failed_total.labels(reason=classify_failure(error)).inc()


def start_metrics_server(port: int | None = None) -> None:
    """Start the Prometheus HTTP endpoint once.

    Idempotent and best-effort: a metrics port that can't bind must never stop
    the agent from doing its real work. Set ``PIGENTS_METRICS_PORT=0`` to
    disable.
    """
    global _server_started
    if _server_started:
        return
    p = port if port is not None else int(
        os.environ.get("PIGENTS_METRICS_PORT", DEFAULT_METRICS_PORT)
    )
    if p <= 0:
        logger.info("Metrics server disabled (port=%d)", p)
        return
    try:
        start_http_server(p)
        _server_started = True
        logger.info("Prometheus metrics available on :%d/metrics", p)
    except OSError as exc:
        logger.warning("Could not start metrics server on :%d — %s", p, exc)
