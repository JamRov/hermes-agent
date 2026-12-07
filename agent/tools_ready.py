"""Tools a live session holds back although they are now usable.

A running conversation keeps its tools[] frozen so the provider prefix cache stays warm
(``agent.tool_snapshot``, #101367): a tool whose ``check_fn`` merely flipped to True (a credential
added, a sign-in finished, a service came back) never joins it. Nothing told the user, so the bot
went on without the tool. This module names those tools, so the surfaces can offer one reload.

Names only: nothing here reads, returns or logs a credential, an env var name or a URL.
"""

from __future__ import annotations

from typing import Any, Iterable


def ready_but_held(agent: Any) -> frozenset[str]:
    """Registered tools the agent's toolset selection permits, missing from its session, gated by a
    ``check_fn`` that passes now. A tool without a ``check_fn`` missing from the session is a late
    registration, which the snapshot refresh appends by itself, so it is not reported. Side agents
    never report."""
    if getattr(agent, "side_agent", False):
        return frozenset()
    from agent import tool_snapshot
    from tools import registry as registry_mod

    session = set(getattr(agent, "valid_tool_names", None) or ())
    permitted = tool_snapshot._config_permitted_names(agent)
    held = set()
    for entry in registry_mod.registry.get_all_entries():
        if entry.check_fn is None or entry.name in session or entry.name not in permitted:
            continue
        if registry_mod._check_fn_cached(entry.check_fn):
            held.add(entry.name)
    return frozenset(held)


def toolsets_for(names: Iterable[str]) -> list[str]:
    """Sorted unique toolset names for ``names`` (unknown names are skipped)."""
    from tools.registry import registry

    return sorted({ts for ts in (registry.get_toolset_for_tool(n) for n in names) if ts})
