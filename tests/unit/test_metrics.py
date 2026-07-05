"""Prometheus metrics — pure metric helpers (failure classification, node
label, token and task recording against the registry).

Manifest wiring (scrape annotations, metrics port) is asserted against the
deploy/k8s kustomize base once it exists.
"""
from __future__ import annotations

from prometheus_client import REGISTRY

from pigents.agent import metrics

# --- classify_failure -------------------------------------------------------

def test_classify_failure_buckets():
    assert metrics.classify_failure("") == "unknown"
    assert metrics.classify_failure("stale_message_dropped") == "stale_message"
    assert metrics.classify_failure("cancelled by user") == "cancelled"
    assert metrics.classify_failure("Request timed out") == "timeout"
    assert metrics.classify_failure("LocalLLMTimeout after 120s") == "timeout"
    assert metrics.classify_failure("model 'qwen2.5:1.5b' not found") == "model_not_found"
    assert metrics.classify_failure("HTTP 404") == "model_not_found"
    assert metrics.classify_failure("rate limit exceeded") == "rate_limit"
    assert metrics.classify_failure("Connection refused") == "connection"
    assert metrics.classify_failure("something weird happened") == "other"


def test_classify_failure_is_bounded():
    # Cardinality guard: only a small fixed set of labels may ever be produced.
    allowed = {
        "unknown", "stale_message", "cancelled", "timeout",
        "model_not_found", "rate_limit", "connection", "other",
    }
    samples = ["", "boom", "timed out", "404 not found", "weird\n\ttraceback xyz"]
    assert {metrics.classify_failure(s) for s in samples} <= allowed


# --- node_label -------------------------------------------------------------

def test_node_label_prefers_node_name_env(monkeypatch):
    monkeypatch.setenv("NODE_NAME", "rpi4a")
    assert metrics.node_label("dennis") == "rpi4a"


def test_node_label_falls_back_to_agent_name(monkeypatch):
    monkeypatch.delenv("NODE_NAME", raising=False)
    assert metrics.node_label("dennis") == "dennis"


def test_node_label_never_empty(monkeypatch):
    monkeypatch.delenv("NODE_NAME", raising=False)
    assert metrics.node_label("") == "unknown"


# --- counters/histograms ----------------------------------------------------

def test_record_tokens_increments_tier():
    before = REGISTRY.get_sample_value("pigents_llm_tokens_total", {"tier": "local"}) or 0.0
    metrics.record_tokens("local", 42)
    after = REGISTRY.get_sample_value("pigents_llm_tokens_total", {"tier": "local"})
    assert after == before + 42


def test_record_tokens_zero_is_noop():
    before = REGISTRY.get_sample_value("pigents_llm_tokens_total", {"tier": "cloud"}) or 0.0
    metrics.record_tokens("cloud", 0)
    after = REGISTRY.get_sample_value("pigents_llm_tokens_total", {"tier": "cloud"}) or 0.0
    assert after == before


def test_record_task_observes_duration():
    labels = {"method": "heuristic_local", "node": "rpi4a"}
    before = REGISTRY.get_sample_value("pigents_task_duration_seconds_count", labels) or 0.0
    metrics.record_task(method="heuristic_local", node="rpi4a", duration_seconds=12.5, error=None)
    after = REGISTRY.get_sample_value("pigents_task_duration_seconds_count", labels)
    assert after == before + 1


def test_record_task_counts_failure_with_reason():
    labels = {"reason": "timeout"}
    before = REGISTRY.get_sample_value("pigents_tasks_failed_total", labels) or 0.0
    metrics.record_task(
        method="forced_cloud", node="rpi4b", duration_seconds=1.0, error="Request timed out"
    )
    after = REGISTRY.get_sample_value("pigents_tasks_failed_total", labels)
    assert after == before + 1


def test_record_task_success_does_not_count_failure():
    total_before = sum(
        (REGISTRY.get_sample_value("pigents_tasks_failed_total", {"reason": r}) or 0.0)
        for r in ("unknown", "other", "timeout")
    )
    metrics.record_task(method="heuristic_local", node="rpi4c", duration_seconds=3.0, error=None)
    total_after = sum(
        (REGISTRY.get_sample_value("pigents_tasks_failed_total", {"reason": r}) or 0.0)
        for r in ("unknown", "other", "timeout")
    )
    assert total_after == total_before


