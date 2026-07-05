"""T-B02 — tolerant tool-call parsing.

extract_json_object must find a skill_call/spawn_tasks JSON object wrapped in
prose, markdown fences, or sitting among other objects — and return None for
plain prose. _extract_skill_call/_merge_spawn_directives build on it.
"""
from __future__ import annotations

import json

from pigents.agent.graph import _extract_skill_call, _merge_spawn_directives
from pigents.agent.parsing import extract_json_object

CALL = {"skill_call": {"skill": "web_search", "input": {"query": "capital of France"}}}


# ---------------------------------------------------------------------------
# extract_json_object
# ---------------------------------------------------------------------------


def test_bare_json_object():
    assert extract_json_object(json.dumps(CALL), ("skill_call",)) == CALL


def test_prose_wrapped():
    text = f"Sure! I'll search for that.\n{json.dumps(CALL)}\nLet me know!"
    assert extract_json_object(text, ("skill_call",)) == CALL


def test_markdown_fenced():
    text = f"Sure! I'll search.\n```json\n{json.dumps(CALL)}\n```"
    assert extract_json_object(text, ("skill_call",)) == CALL


def test_plain_prose_returns_none():
    assert extract_json_object("The capital of France is Paris.", ("skill_call",)) is None


def test_empty_and_none_safe():
    assert extract_json_object("", ("skill_call",)) is None


def test_braces_inside_strings_do_not_break_scan():
    payload = {"skill_call": {"skill": "web_search", "input": {"query": 'what does "{x}" mean?'}}}
    text = f"Checking {{this}} first... {json.dumps(payload)}"
    assert extract_json_object(text, ("skill_call",)) == payload


def test_multi_object_returns_first_match():
    other = {"unrelated": 1}
    text = f"{json.dumps(other)} then {json.dumps(CALL)}"
    assert extract_json_object(text, ("skill_call",)) == CALL


def test_nested_match_inside_non_matching_outer():
    outer = {"wrapper": CALL}
    found = extract_json_object(json.dumps(outer), ("skill_call",))
    assert found == CALL


def test_unbalanced_braces_return_none():
    assert extract_json_object('{"skill_call": {"skill": "x"', ("skill_call",)) is None


def test_invalid_json_in_balanced_braces_returns_none():
    assert extract_json_object("{not json at all}", ("skill_call",)) is None


# ---------------------------------------------------------------------------
# _extract_skill_call
# ---------------------------------------------------------------------------


def test_skill_call_from_fenced_prose():
    text = f"Sure! I'll search.\n```json\n{json.dumps(CALL)}\n```"
    assert _extract_skill_call(text) == CALL["skill_call"]


def test_skill_call_plain_prose_is_empty():
    assert _extract_skill_call("Paris is the capital of France.") == {}


def test_skill_call_requires_skill_string():
    assert _extract_skill_call('{"skill_call": {"input": {}}}') == {}
    assert _extract_skill_call('{"skill_call": "web_search"}') == {}


# ---------------------------------------------------------------------------
# _merge_spawn_directives parsing tolerance (validation rules: test_spawn_guardrails)
# ---------------------------------------------------------------------------


def _state_with(spawned: list) -> dict:
    return {"spawned_tasks": spawned}


def test_spawn_directives_parsed_from_prose():
    directive = {"for_agent": "mac", "payload": {"description": "look into X"}}
    text = f"Delegating.\n```json\n{json.dumps({'spawn_tasks': [directive]})}\n```"
    valid, rejected = _merge_spawn_directives(_state_with([]), text, "dennis")
    assert valid == [directive]
    assert rejected == 0


def test_spawn_directives_plain_prose_keeps_preset():
    preset = [{"for_agent": "mac", "payload": {"description": "preset work"}}]
    valid, rejected = _merge_spawn_directives(_state_with(preset), "no JSON here", "dennis")
    assert valid == preset
    assert rejected == 0
