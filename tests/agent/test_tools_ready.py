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


def _bridge(listed):
    """A Tool Search bridge tool whose description lists *listed* (what the model was shown)."""
    return {"type": "function", "function": {
        "name": "tool_search", "parameters": {},
        "description": "Search deferred tools. Available: " + ", ".join(listed) + "."}}


@pytest.fixture
def world(monkeypatch):
    """Fake registry entries, and the tool list a fresh build for the agent's selection serves."""
    from tools import registry as registry_mod
    from tools import schemas

    state = {"entries": [], "fresh": [], "calls": []}

    monkeypatch.setattr(registry_mod.registry, "get_all_entries", lambda: list(state["entries"]))
    monkeypatch.setattr(
        registry_mod.registry, "get_toolset_for_tool",
        lambda name: next((e.toolset for e in state["entries"] if e.name == name), None))

    def fresh_build(**kw):
        state["calls"].append(kw)
        return [d if isinstance(d, dict) else _tool(d) for d in state["fresh"]]

    monkeypatch.setattr(schemas, "get_tool_definitions", fresh_build)
    return state


def test_flipped_tool_reported(world):
    world["entries"] = [_entry("read_file", "file", None), _entry("ha_get_state", "homeassistant", lambda: True)]
    world["fresh"] = ["read_file", "ha_get_state"]
    agent = _agent(["read_file"])

    held = tools_ready.ready_but_held(agent)

    assert held == {"ha_get_state"}
    assert tools_ready.toolsets_for(held) == ["homeassistant"]


def test_unavailable_tool_not_reported(world):
    world["entries"] = [_entry("ha_get_state", "homeassistant", lambda: False)]
    world["fresh"] = ["read_file"]

    assert tools_ready.ready_but_held(_agent(["read_file"])) == frozenset()


def test_tool_without_check_fn_not_reported(world):
    world["entries"] = [_entry("late_tool", "late", None)]
    world["fresh"] = ["read_file", "late_tool"]

    assert tools_ready.ready_but_held(_agent(["read_file"])) == frozenset()


def test_tool_outside_session_selection_not_reported(world):
    """The fresh build is the agent's own selection: a gated tool from a toolset the session did not
    enable is not in it, so it is never offered (a reload could not add it)."""
    world["entries"] = [_entry("gui_tour", "desktop_ui", lambda: True)]
    world["fresh"] = ["read_file"]
    agent = _agent(["read_file"], enabled_toolsets=["file"], disabled_toolsets=["browser"])

    assert tools_ready.ready_but_held(agent) == frozenset()
    assert world["calls"][-1]["enabled_toolsets"] == ["file"]
    assert world["calls"][-1]["disabled_toolsets"] == ["browser"]


def test_tool_already_in_session_not_reported(world):
    world["entries"] = [_entry("ha_get_state", "homeassistant", lambda: True)]
    world["fresh"] = ["ha_get_state"]

    assert tools_ready.ready_but_held(_agent(["ha_get_state"])) == frozenset()


def test_deferred_tool_missing_from_listing_reported(world):
    """Behind Tool Search the session lists deferred tools in the bridge description; a frozen listing
    that omits a now-ready tool is why the model says it has no such tool."""
    world["entries"] = [_entry("ha_get_state", "homeassistant", lambda: True),
                        _entry("other_tool", "other", lambda: True)]
    world["fresh"] = ["read_file", _bridge(["other_tool", "ha_get_state"])]
    agent = _agent(["read_file"])
    agent.tools.append(_bridge(["other_tool"]))

    assert tools_ready.ready_but_held(agent) == {"ha_get_state"}

    agent.tools[-1] = _bridge(["other_tool", "ha_get_state"])  # after a rebuild lists it
    assert tools_ready.ready_but_held(agent) == frozenset()


def test_listing_matches_whole_names_only(world):
    world["entries"] = [_entry("ha_get_state", "homeassistant", lambda: True)]
    world["fresh"] = ["read_file", _bridge(["ha_get_state"])]
    agent = _agent(["read_file"])
    agent.tools.append(_bridge(["ha_get_states_history"]))

    assert tools_ready.ready_but_held(agent) == {"ha_get_state"}


def test_top_level_and_listed_both_count_as_exposed(world):
    world["entries"] = [_entry("ha_get_state", "homeassistant", lambda: True)]
    world["fresh"] = ["read_file", _bridge(["ha_get_state"])]

    assert tools_ready.ready_but_held(_agent(["read_file", "ha_get_state"])) == frozenset()


def test_side_agent_reports_nothing(world):
    world["entries"] = [_entry("ha_get_state", "homeassistant", lambda: True)]
    world["fresh"] = ["read_file", "ha_get_state"]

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


def test_auto_reload_adds_tools_before_turn(monkeypatch, world, sessions):
    world["entries"] = [_entry("ha_get_state", "homeassistant", lambda: True)]
    world["fresh"] = ["read_file", "ha_get_state"]
    monkeypatch.setattr(tools_ready, "auto_reload_enabled", lambda agent: True)
    monkeypatch.setattr(tool_snapshot, "release_tool_freeze", lambda sid: None)

    def fake_refresh(agent, **kw):
        assert kw.get("preserve_prefix") is True and kw.get("release_held") is True
        agent.tools.append(_tool("ha_get_state"))
        agent.valid_tool_names.add("ha_get_state")
        return {"ha_get_state"}

    monkeypatch.setattr(tool_snapshot, "refresh_agent_mcp_tools", fake_refresh)
    agent = _agent(["read_file"], session_id="s1")

    tools_ready.note_tools_ready(agent)

    assert "ha_get_state" in agent.valid_tool_names
    assert agent._tools_ready_loaded == ["ha_get_state"]
    assert sessions.config == {}


def test_auto_reload_deferred_tool_rebuilds_once_across_turns(monkeypatch, world, sessions):
    """A tool that lands deferred (listed in the bridge, not top-level) counts as loaded, so the next
    turn finds nothing held and does not rebuild again (one cache miss, not one per turn)."""
    world["entries"] = [_entry("ha_get_state", "homeassistant", lambda: True)]
    world["fresh"] = ["read_file", _bridge(["ha_get_state"])]
    monkeypatch.setattr(tools_ready, "auto_reload_enabled", lambda agent: True)
    monkeypatch.setattr(tool_snapshot, "release_tool_freeze", lambda sid: None)
    rebuilds = []

    def fake_refresh(agent, **kw):
        rebuilds.append(kw)
        agent.tools = [_tool("read_file"), _bridge(["ha_get_state"])]
        agent.valid_tool_names = {"read_file", "tool_search"}
        return {"tool_search"}

    monkeypatch.setattr(tool_snapshot, "refresh_agent_mcp_tools", fake_refresh)
    agent = _agent(["read_file"], session_id="s1")

    tools_ready.note_tools_ready(agent)
    assert agent._tools_ready_loaded == ["ha_get_state"]
    tools_ready.note_tools_ready(agent)

    assert len(rebuilds) == 1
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


def test_auto_reload_survives_a_flap_with_one_rebuild(monkeypatch, world, sessions):
    """Through the real refresh: a reload while another gated tool's check is briefly False must not
    drop that tool, or its flap back would be held again and cost a second rebuild."""
    from tools import registry as registry_mod
    from tools.toolsets import tool_selection_key

    world["entries"] = [_entry("read_file", "file", None),
                        _entry("browser_navigate", "browser", lambda: True),
                        _entry("ha_get_state", "homeassistant", lambda: True)]
    monkeypatch.setattr(tools_ready, "auto_reload_enabled", lambda agent: True)
    monkeypatch.setattr(tool_snapshot, "persist_agent_tool_names", lambda agent: None)
    rebuilds = []
    real_refresh = tool_snapshot.refresh_agent_mcp_tools
    monkeypatch.setattr(tool_snapshot, "refresh_agent_mcp_tools",
                        lambda agent, **kw: rebuilds.append(kw) or real_refresh(agent, **kw))
    agent = _agent(["read_file", "browser_navigate"], session_id="s1",
                   _tool_snapshot_generation=registry_mod.registry._generation,
                   _tool_snapshot_selection=tool_selection_key(None, None))

    world["fresh"] = ["read_file", "ha_get_state"]  # the key is added while the browser probe blips
    tools_ready.note_tools_ready(agent)
    assert agent._tools_ready_loaded == ["ha_get_state"]
    world["fresh"] = ["read_file", "browser_navigate", "ha_get_state"]  # the probe recovers
    tools_ready.note_tools_ready(agent)

    assert len(rebuilds) == 1
    assert [t["function"]["name"] for t in agent.tools] == ["read_file", "browser_navigate", "ha_get_state"]


def test_background_fork_never_reloads(monkeypatch, world, sessions):
    """A background review fork shares the parent's session id and must not touch tools[] (it keeps
    cache parity with the parent): it reports nothing and never releases the parent's pin."""
    world["entries"] = [_entry("ha_get_state", "homeassistant", lambda: True)]
    world["fresh"] = ["read_file", "ha_get_state"]
    monkeypatch.setattr(tools_ready, "auto_reload_enabled", lambda agent: True)
    monkeypatch.setattr(tool_snapshot, "release_tool_freeze", lambda sid: pytest.fail("released the pin"))
    agent = _agent(["read_file"], session_id="s1", _skip_mcp_refresh=True)

    assert tools_ready.note_tools_ready(agent) == frozenset()
