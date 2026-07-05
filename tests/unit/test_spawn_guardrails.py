"""T-B05 — validation of model-emitted spawn_tasks directives."""
from __future__ import annotations

import json

from pigents.agent.graph import MAX_SPAWNED_TASKS, _merge_spawn_directives


def _state(spawned: list | None = None) -> dict:
    return {"spawned_tasks": spawned or []}


def _llm_output(directives: list) -> str:
    return json.dumps({"spawn_tasks": directives})


def _valid(agent: str = "mac", description: str = "investigate X") -> dict:
    return {"for_agent": agent, "payload": {"description": description}}


def test_valid_directive_accepted():
    valid, rejected = _merge_spawn_directives(_state(), _llm_output([_valid()]), "dennis")
    assert valid == [_valid()]
    assert rejected == 0


def test_missing_description_rejected():
    bad = {"for_agent": "mac", "payload": {"note": "no description key"}}
    valid, rejected = _merge_spawn_directives(_state(), _llm_output([bad]), "dennis")
    assert valid == []
    assert rejected == 1


def test_missing_for_agent_rejected():
    bad = {"payload": {"description": "orphan work"}}
    valid, rejected = _merge_spawn_directives(_state(), _llm_output([bad]), "dennis")
    assert valid == []
    assert rejected == 1


def test_overlong_description_rejected():
    bad = _valid(description="x" * 2001)
    valid, rejected = _merge_spawn_directives(_state(), _llm_output([bad]), "dennis")
    assert valid == []
    assert rejected == 1


def test_non_dict_directive_rejected():
    valid, rejected = _merge_spawn_directives(
        _state(), _llm_output(["just a string", 42]), "dennis"
    )
    assert valid == []
    assert rejected == 2


def test_self_targeting_rejected():
    """dennis spawning dennis tasks is an infinite-loop risk."""
    valid, rejected = _merge_spawn_directives(
        _state(), _llm_output([_valid(agent="dennis")]), "dennis"
    )
    assert valid == []
    assert rejected == 1


def test_cap_at_max_spawned_tasks():
    directives = [_valid(description=f"task {i}") for i in range(MAX_SPAWNED_TASKS + 2)]
    valid, rejected = _merge_spawn_directives(_state(), _llm_output(directives), "dennis")
    assert len(valid) == MAX_SPAWNED_TASKS
    assert rejected == 2


def test_preset_directives_validated_too():
    preset = [{"for_agent": "mac", "payload": {}}]  # missing description
    valid, rejected = _merge_spawn_directives(_state(preset), "plain prose reply", "dennis")
    assert valid == []
    assert rejected == 1


def test_mixed_valid_and_invalid():
    directives = [
        _valid(),
        {"for_agent": "charlie"},  # no payload
        _valid(agent="charlie", description="second job"),
    ]
    valid, rejected = _merge_spawn_directives(_state(), _llm_output(directives), "dennis")
    assert len(valid) == 2
    assert rejected == 1
