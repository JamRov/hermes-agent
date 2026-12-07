"""Tools a live session holds back although they are now usable.

A running conversation keeps its tools[] frozen so the provider prefix cache stays warm
(``agent.tool_snapshot``, #101367): a tool whose ``check_fn`` merely flipped to True (a credential
added, a sign-in finished, a service came back) never joins it. Nothing told the user, so the bot
went on without the tool. This module names those tools, so the surfaces can offer one reload.

Names only: nothing here reads, returns or logs a credential, an env var name or a URL.
"""

from __future__ import annotations

import re
from typing import Any, Iterable


_NAME_TOKEN = re.compile(r"[\w\-]+")


def ready_but_held(agent: Any) -> frozenset[str]:
    """Gated tools (registered with a ``check_fn``) that a fresh build for the agent's own toolset
    selection exposes and its live session exposes nowhere. Exposed means a top-level tool, or a name
    listed in a Tool Search bridge description: behind Tool Search a deferred tool is callable through
    the bridge, but a frozen listing that never names it leaves the model unaware of it. A gated tool
    the selection leaves out is in neither build, so it is never offered. Side agents and background
    forks (``_skip_mcp_refresh``: they keep the parent's tools[] for cache parity) never report."""
    if getattr(agent, "side_agent", False) or getattr(agent, "_skip_mcp_refresh", False):
        return frozenset()
    from tools import registry as registry_mod

    gated = {entry.name for entry in registry_mod.registry.get_all_entries() if entry.check_fn is not None}
    if not gated:
        return frozenset()
    fresh = _exposed_names(_fresh_tool_defs(agent), gated)
    return frozenset(fresh - _exposed_names(getattr(agent, "tools", None), gated))


def _fresh_tool_defs(agent: Any) -> list:
    """What the agent's next rebuild would carry: the refresh's own build (same selection, same
    surface), past the check_fn cache the caller shares."""
    from agent.tool_snapshot import _resolve_refresh_toolsets
    from tools.schemas import get_tool_definitions
    from tools.toolsets import agent_tool_surface

    enabled, disabled = _resolve_refresh_toolsets(agent, None, None)
    return agent_tool_surface(agent, list(
        get_tool_definitions(enabled_toolsets=enabled, disabled_toolsets=disabled, quiet_mode=True) or []))


def _exposed_names(defs: Any, candidates: set) -> set:
    """The *candidates* a tool list shows the model: top-level names, plus whole names a bridge
    tool's description lists."""
    from tools.tool_search_catalog import BRIDGE_TOOL_NAMES

    shown = set()
    for tool_def in defs or ():
        fn = (tool_def or {}).get("function") or {}
        name = fn.get("name") or ""
        shown.add(name)
        if name in BRIDGE_TOOL_NAMES:
            shown.update(_NAME_TOKEN.findall(str(fn.get("description") or "")))
    return shown & candidates


def toolsets_for(names: Iterable[str]) -> list[str]:
    """Sorted unique toolset names for ``names`` (unknown names are skipped)."""
    from tools.registry import registry

    return sorted({ts for ts in (registry.get_toolset_for_tool(n) for n in names) if ts})


# Session model_config keys. ``held``: what the last turn found held back (state the surfaces read).
# ``announced``: what a messaging offer already named, kept until a reload clears it, so a probe that
# blinks off and on never re-offers the same tools.
HELD_KEY = "tools_ready_held"
ANNOUNCED_KEY = "tools_ready_announced"


def _session_repo(agent: Any) -> Any:
    """The agent's persistence sessions repository, or None (no store: nothing is recorded)."""
    from agent.agent_init_session import agent_interface

    store = agent_interface(agent)
    return None if store is None else store.sessions


def held_names(sessions: Any, session_id: str) -> list[str]:
    """The held-back ready tools the session's last turn recorded."""
    return list(sessions.get_model_config_value(session_id, HELD_KEY, None) or [])


def note_tools_ready(agent: Any) -> frozenset[str]:
    """Per-turn: find the ready-but-held tools, record them on the session row when they changed,
    and keep them on the agent as ``_tools_ready_held``. Never raises: a failure leaves the
    session as it was and returns an empty set."""
    import logging

    try:
        held = ready_but_held(agent)
        agent._tools_ready_held = held
        sessions = _session_repo(agent)
        session_id = getattr(agent, "session_id", None)
        if held and auto_reload_enabled(agent):
            return _auto_reload(agent, held, sessions, session_id)
        if sessions is not None and session_id:
            current = sorted(held)
            if held_names(sessions, session_id) != current:
                sessions.patch_model_config(session_id, {HELD_KEY: current or None})
        return held
    except Exception:
        logging.getLogger(__name__).debug("tools-ready check skipped", exc_info=True)
        agent._tools_ready_held = frozenset()
        return frozenset()


def tools_ready_field(sessions: Any, session_id: Any, loaded: Iterable[str] = ()) -> dict | None:
    """``session.info``'s ``tools_ready``: the held tools the session row records, plus the ones an
    opted-in auto reload just added. None when there is neither (a full snapshot: the notice clears).
    Raises when the store cannot be read; callers then leave the key out (no news)."""
    held = held_names(sessions, session_id) if sessions is not None and session_id else []
    loaded = sorted(loaded)
    if not held and not loaded:
        return None
    return {"tools": sorted(held), "toolsets": toolsets_for([*held, *loaded]), "auto_loaded": loaded}


def with_loaded(field: dict | None, agent: Any) -> dict | None:
    """Add to ``field`` the tools the agent's auto reload loaded, consuming them (reported once)."""
    loaded = list(getattr(agent, "_tools_ready_loaded", None) or [])
    if not loaded:
        return field
    agent._tools_ready_loaded = None
    held = list((field or {}).get("tools") or [])
    return {"tools": held, "toolsets": toolsets_for([*held, *loaded]), "auto_loaded": sorted(loaded)}


def take_offer(sessions: Any, session_id: str) -> list[str] | None:
    """The held list to offer, once: when it holds a name no earlier offer named, record the union
    as announced and return the full held list; otherwise None."""
    held = held_names(sessions, session_id)
    announced = set(sessions.get_model_config_value(session_id, ANNOUNCED_KEY, None) or [])
    if not set(held) - announced:
        return None
    sessions.patch_model_config(session_id, {ANNOUNCED_KEY: sorted(announced | set(held))})
    return held


def clear_tools_ready(sessions: Any, session_id: str) -> None:
    """After a reload: the session has the tools, so neither key applies any more."""
    sessions.patch_model_config(session_id, {HELD_KEY: None, ANNOUNCED_KEY: None})


def release_for_reload(sessions: Any, session_id: str, *, busy: bool) -> None:
    """A reload asked for this session: release its tools[] freeze, and, unless the reload was
    deferred because a turn is running (``busy``), clear the tools-ready keys. A deferred reload
    keeps them, so the notice stays up until the tools really arrive."""
    from agent import tool_snapshot

    tool_snapshot.release_tool_freeze(session_id)
    if not busy and sessions is not None:
        clear_tools_ready(sessions, session_id)


def auto_reload_enabled(agent: Any) -> bool:
    """The profile's ``approvals.tools_ready_auto_reload`` (set by the offer's "Always" button)."""
    from contextlib import nullcontext

    from agent.runtime_scope import bind_profile_scope, owns_bound_scope
    from agent.system_prompt import _agent_home
    from hermes_cli.config import load_config_readonly

    home = _agent_home(agent)  # read only when tools are held, so a bind here is rare
    unbound = home is not None and not owns_bound_scope(home)
    with bind_profile_scope(home, hydrate_secrets=False) if unbound else nullcontext():
        approvals = (load_config_readonly() or {}).get("approvals") or {}
    return approvals.get("tools_ready_auto_reload") is True


def _auto_reload(agent: Any, held: frozenset[str], sessions: Any, session_id: Any) -> frozenset[str]:
    """Opted-in reload before the turn: release the freeze and append the held tools with the sent
    prefix kept (one cache miss; a tool whose check briefly fails is carried, so its flap back costs
    nothing), clear the keys, and leave the loaded names for the surfaces."""
    from agent import tool_snapshot

    if session_id:
        tool_snapshot.release_tool_freeze(session_id)
    tool_snapshot.refresh_agent_mcp_tools(agent, quiet_mode=True, preserve_prefix=True, release_held=True)
    still_held = ready_but_held(agent)  # a tool may land deferred: listed in the bridge, not top-level
    loaded = sorted(held - still_held)
    agent._tools_ready_loaded = loaded
    agent._tools_ready_held = still_held
    if sessions is not None and session_id:
        clear_tools_ready(sessions, session_id)
    return agent._tools_ready_held
