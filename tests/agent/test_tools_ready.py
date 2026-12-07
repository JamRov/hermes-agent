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


class _Sessions:
    """The two persistence calls the bookkeeping uses: a model_config read and a merge patch."""

    def __init__(self):
        self.config = {}
        self.patches = 0

    def get_model_config_value(self, session_id, key, default=None):
        return self.config.get(key, default)

    def patch_model_config(self, session_id, patch):
        self.patches += 1
        for key, value in patch.items():
            if value is None:
                self.config.pop(key, None)
            else:
                self.config[key] = value


@pytest.fixture
def sessions(monkeypatch):
    store = _Sessions()
    monkeypatch.setattr(tools_ready, "_session_repo", lambda agent: store)
    return store


def _hold(monkeypatch, names):
    monkeypatch.setattr(tools_ready, "ready_but_held", lambda agent: frozenset(names))


def test_note_persists_only_on_change(monkeypatch, sessions):
    _hold(monkeypatch, {"ha_get_state"})
    agent = _agent(["read_file"], session_id="s1")

    assert tools_ready.note_tools_ready(agent) == {"ha_get_state"}
    assert tools_ready.note_tools_ready(agent) == {"ha_get_state"}

    assert sessions.patches == 1
    assert tools_ready.held_names(sessions, "s1") == ["ha_get_state"]
    assert agent._tools_ready_held == {"ha_get_state"}


def test_take_offer_once_per_set(sessions):
    sessions.config["tools_ready_held"] = ["ha_get_state"]

    assert tools_ready.take_offer(sessions, "s1") == ["ha_get_state"]
    assert tools_ready.take_offer(sessions, "s1") is None

    sessions.config["tools_ready_held"] = ["ha_get_state", "ha_list_entities"]
    assert tools_ready.take_offer(sessions, "s1") == ["ha_get_state", "ha_list_entities"]


def test_offer_not_repeated_after_flap(monkeypatch, sessions):
    agent = _agent(["read_file"], session_id="s1")
    _hold(monkeypatch, {"ha_get_state"})
    tools_ready.note_tools_ready(agent)
    assert tools_ready.take_offer(sessions, "s1") == ["ha_get_state"]

    _hold(monkeypatch, set())
    tools_ready.note_tools_ready(agent)
    _hold(monkeypatch, {"ha_get_state"})
    tools_ready.note_tools_ready(agent)

    assert tools_ready.take_offer(sessions, "s1") is None


def test_clear_removes_both_keys(sessions):
    sessions.config.update(tools_ready_held=["a"], tools_ready_announced=["a"])

    tools_ready.clear_tools_ready(sessions, "s1")

    assert sessions.config == {}


def test_note_never_raises(monkeypatch, sessions):
    _hold(monkeypatch, {"ha_get_state"})

    def boom(*a, **k):
        raise RuntimeError("store down")

    monkeypatch.setattr(sessions, "patch_model_config", boom)

    assert tools_ready.note_tools_ready(_agent(["read_file"], session_id="s1")) == frozenset()


def test_reload_releases_freeze_and_clears_tools_ready(monkeypatch, sessions):
    released = []
    monkeypatch.setattr(tool_snapshot, "release_tool_freeze", lambda sid: released.append(sid))
    sessions.config.update(tools_ready_held=["a"], tools_ready_announced=["a"])

    tools_ready.release_for_reload(sessions, "s1", busy=False)

    assert released == ["s1"]
    assert sessions.config == {}


def test_reload_busy_keeps_notice(monkeypatch, sessions):
    monkeypatch.setattr(tool_snapshot, "release_tool_freeze", lambda sid: None)
    sessions.config.update(tools_ready_held=["a"])

    tools_ready.release_for_reload(sessions, "s1", busy=True)

    assert sessions.config == {"tools_ready_held": ["a"]}


def test_auto_reload_adds_tools_before_turn(monkeypatch, sessions):
    _hold(monkeypatch, {"ha_get_state"})
    monkeypatch.setattr(tools_ready, "auto_reload_enabled", lambda agent: True)
    monkeypatch.setattr(tool_snapshot, "release_tool_freeze", lambda sid: None)

    def fake_refresh(agent, **kw):
        assert kw.get("preserve_prefix") is False
        agent.valid_tool_names.add("ha_get_state")
        return {"ha_get_state"}

    monkeypatch.setattr(tool_snapshot, "refresh_agent_mcp_tools", fake_refresh)
    agent = _agent(["read_file"], session_id="s1")

    tools_ready.note_tools_ready(agent)

    assert "ha_get_state" in agent.valid_tool_names
    assert agent._tools_ready_loaded == ["ha_get_state"]
    assert sessions.config == {}


def test_auto_reload_off_by_default(monkeypatch, sessions):
    _hold(monkeypatch, {"ha_get_state"})
    monkeypatch.setattr(tools_ready, "auto_reload_enabled", lambda agent: False)
    agent = _agent(["read_file"], session_id="s1")
    before = list(agent.tools)

    tools_ready.note_tools_ready(agent)

    assert agent.tools == before
    assert not getattr(agent, "_tools_ready_loaded", None)
    assert sessions.config == {"tools_ready_held": ["ha_get_state"]}


def test_auto_reload_setting_defaults_false():
    from hermes_cli.config_defaults import DEFAULT_CONFIG

    assert DEFAULT_CONFIG["approvals"]["tools_ready_auto_reload"] is False
