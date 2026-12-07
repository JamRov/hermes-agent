"""Tests for ``agent.tools_ready``: telling a live session which held-back tools are now usable.

The tools[] freeze (``agent.tool_snapshot``) keeps a tool out of a running conversation when only its
``check_fn`` flipped (a credential added, a sign-in finished). ``ready_but_held`` names those tools so
the user can be offered a reload instead of the session silently lacking them.
"""

import types

import pytest

from agent import tools_ready
from agent import tool_snapshot


def _tool(name):
    return {"type": "function", "function": {"name": name, "description": "", "parameters": {}}}


def _agent(tool_names, **extra):
    a = types.SimpleNamespace()
    a.tools = [_tool(n) for n in tool_names]
    a.valid_tool_names = set(tool_names)
    a.enabled_toolsets = None
    a.disabled_toolsets = None
    for key, value in extra.items():
        setattr(a, key, value)
    return a


def _entry(name, toolset, check):
    return types.SimpleNamespace(name=name, toolset=toolset, check_fn=check)


@pytest.fixture
def world(monkeypatch):
    """Fake registry entries, a permitted-name set and uncached check verdicts."""
    from tools import registry as registry_mod

    state = {"entries": [], "permitted": None}

    monkeypatch.setattr(registry_mod.registry, "get_all_entries", lambda: list(state["entries"]))
    monkeypatch.setattr(
        registry_mod.registry, "get_toolset_for_tool",
        lambda name: next((e.toolset for e in state["entries"] if e.name == name), None))
    monkeypatch.setattr(registry_mod, "_check_fn_cached", lambda fn: bool(fn()))
    monkeypatch.setattr(
        tool_snapshot, "_config_permitted_names",
        lambda agent: set(state["permitted"]) if state["permitted"] is not None
        else {e.name for e in state["entries"]} | set(agent.valid_tool_names))
    return state


def test_flipped_tool_reported(world):
    world["entries"] = [_entry("read_file", "file", None), _entry("ha_get_state", "homeassistant", lambda: True)]
    agent = _agent(["read_file"])

    held = tools_ready.ready_but_held(agent)

    assert held == {"ha_get_state"}
    assert tools_ready.toolsets_for(held) == ["homeassistant"]


def test_unavailable_tool_not_reported(world):
    world["entries"] = [_entry("ha_get_state", "homeassistant", lambda: False)]

    assert tools_ready.ready_but_held(_agent(["read_file"])) == frozenset()


def test_tool_without_check_fn_not_reported(world):
    world["entries"] = [_entry("late_tool", "late", None)]

    assert tools_ready.ready_but_held(_agent(["read_file"])) == frozenset()


def test_excluded_toolset_not_reported(world):
    world["entries"] = [_entry("ha_get_state", "homeassistant", lambda: True)]
    world["permitted"] = {"read_file"}

    assert tools_ready.ready_but_held(_agent(["read_file"])) == frozenset()


def test_tool_already_in_session_not_reported(world):
    world["entries"] = [_entry("ha_get_state", "homeassistant", lambda: True)]

    assert tools_ready.ready_but_held(_agent(["ha_get_state"])) == frozenset()


def test_side_agent_reports_nothing(world):
    world["entries"] = [_entry("ha_get_state", "homeassistant", lambda: True)]

    assert tools_ready.ready_but_held(_agent(["read_file"], side_agent=True)) == frozenset()
