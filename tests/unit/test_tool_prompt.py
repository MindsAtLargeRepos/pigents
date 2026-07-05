"""T-B01 — tool catalog auto-injected into the system prompt from skill manifests."""
from __future__ import annotations

from pathlib import Path

from pigents.agent.toolprompt import augment_system_context, build_tool_catalog
from pigents.skills.loader import SkillManifest


def _web_search_manifest() -> SkillManifest:
    return SkillManifest(
        name="web_search",
        description="Search the web and return a list of result snippets.",
        input_schema={"query": "str"},
        output_schema={"results": "list[str]"},
        path=Path("skills/web_search.py"),
    )


def _read_memory_manifest() -> SkillManifest:
    return SkillManifest(
        name="read_memory",
        description="Read a stored value from memory.",
        input_schema={"key": "str", "namespace": "str"},
        path=Path("skills/read_memory.py"),
    )


def test_catalog_contains_name_description_and_json_contract():
    catalog = build_tool_catalog({"web_search": _web_search_manifest()})

    assert "web_search" in catalog
    assert "Search the web and return a list of result snippets." in catalog
    assert '"query": "str"' in catalog
    # The exact envelope the harness parses (T-B02) must be taught verbatim.
    assert '{"skill_call": {"skill": ' in catalog


def test_no_skills_means_no_catalog():
    assert build_tool_catalog({}) == ""
    assert augment_system_context("You are Dennis.", {}) == "You are Dennis."


def test_augmented_system_context_keeps_instructions_first():
    skills = {"web_search": _web_search_manifest()}
    augmented = augment_system_context("You are Dennis.", skills)
    assert augmented.startswith("You are Dennis.")
    assert "web_search" in augmented


def test_catalog_with_empty_instructions_stands_alone():
    skills = {"web_search": _web_search_manifest()}
    assert augment_system_context("", skills) == build_tool_catalog(skills)


def test_catalog_byte_identical_and_sorted():
    """KV-cache prefix reuse (T-A01) requires a deterministic catalog string."""
    skills = {
        "web_search": _web_search_manifest(),
        "read_memory": _read_memory_manifest(),
    }
    a = build_tool_catalog(skills)
    b = build_tool_catalog(dict(reversed(list(skills.items()))))
    assert a == b
    assert a.index("read_memory:") < a.index("web_search:")
