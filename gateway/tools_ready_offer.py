"""Offer a reload in a messaging chat whose frozen tool list holds back tools that became ready.

After a turn's reply lands, a chat whose last turn recorded held-back tools (``agent.tools_ready``)
gets one prompt per set: Discord, Slack, Telegram and WhatsApp render the slash-confirm buttons,
other platforms get the prompt as text with the ``/approve`` ``/always`` ``/cancel`` replies.
Approve reloads this chat only: it releases the chat's tools[] freeze and appends the held tools to
its cached agent with the sent prefix kept (no MCP server restarts, no other chat touched). During a
running turn it rebuilds nothing and the set is offered again after the reply. Always also sets the
profile's ``approvals.tools_ready_auto_reload`` so later sets load by themselves before the turn.
"""

from __future__ import annotations

import asyncio
import logging
from contextlib import nullcontext
from pathlib import Path
from typing import Any, Optional

from agent.i18n import t

logger = logging.getLogger(__name__)


def schedule_tools_ready_offer(runner: Any, event: Any, *, session_key: str, session_id: Optional[str],
                               generation: Optional[int] = None) -> None:
    """Queue the offer to run after the turn's reply is delivered (the adapter's post-delivery
    callback, chained with any other), or as a background task where the adapter has none."""
    if not session_key or not session_id or getattr(event, "source", None) is None:
        return
    try:
        adapter = runner._delivery_adapter_for(event.source)
        register = getattr(adapter, "register_post_delivery_callback", None)
        offer = lambda: offer_tools_ready(runner, event, session_key=session_key, session_id=session_id)
        if callable(register):
            register(session_key, offer, generation=generation)
        else:
            runner._track_background_task(offer())
    except Exception:
        logger.debug("tools-ready offer scheduling failed", exc_info=True)


async def offer_tools_ready(runner: Any, event: Any, *, session_key: str, session_id: str) -> None:
    """Send the offer once per held set. Skipped while another slash confirm waits for this chat
    (the set is then not spent: the next turn offers it)."""
    from agent import tools_ready
    from approval.slash_confirm import get_pending

    try:
        if get_pending(session_key):
            return
        sessions = getattr(runner._persistence_for_key(session_key), "sessions", None)
        held = tools_ready.take_offer(sessions, session_id) if sessions is not None else None
        if not held:
            return

        async def _on_confirm(choice: str) -> str:
            if choice == "cancel":
                return t("gateway.tools_ready.cancelled")
            saved = _save_auto_reload(runner, event.source) if choice == "always" else False
            reloaded = await asyncio.to_thread(
                _reload_this_chat, runner, event.source, session_key, session_id, sessions)
            lines = [t("gateway.tools_ready.reloaded" if reloaded else "gateway.tools_ready.busy")]
            if saved:
                lines.append(t("gateway.tools_ready.always_followup"))
            return "\n\n".join(lines)

        message = t("gateway.tools_ready.prompt", toolsets=", ".join(tools_ready.toolsets_for(held)), n=len(held))
        fallback = await runner._request_slash_confirm(
            event=event, command="tools_ready", title=t("gateway.tools_ready.title"), message=message,
            handler=_on_confirm)
        if fallback:
            adapter = runner._delivery_adapter_for(event.source)
            if adapter is not None:
                await adapter.send(event.source.chat_id, fallback, metadata=runner._reply_metadata(event))
    except Exception:
        logger.debug("tools-ready offer failed", exc_info=True)


async def release_chat_freeze(runner: Any, event: Any) -> None:
    """Before a ``/reload mcp``: release the requesting chat's tools[] freeze and clear its
    tools-ready keys, so tools held back join it (a per-turn agent too). Never breaks the reload."""
    from agent.tools_ready import release_for_reload

    try:
        session_key = runner._session_key_for_source(event.source)
        entry = await runner.async_session_store.get_or_create_session(event.source)
        sessions = getattr(runner._persistence_for_key(session_key), "sessions", None)
        with _profile_scope(runner, event.source):
            release_for_reload(sessions, entry.session_id, busy=False)
    except Exception:
        logger.debug("tools freeze release before /reload mcp failed", exc_info=True)


def _profile_scope(runner: Any, source: Any):
    """Under multiplex, the runtime scope of the profile serving ``source`` (its config and registry)."""
    from hermes_constants import get_hermes_home_override

    if getattr(runner.config, "multiplex_profiles", False) and not get_hermes_home_override():
        from gateway.run import _profile_runtime_scope
        return _profile_runtime_scope(Path(runner._resolve_profile_home_for_source(source)), {})
    return nullcontext()


def _reload_this_chat(runner: Any, source: Any, session_key: str, session_id: str, sessions: Any) -> bool:
    """Approve for one chat: release its freeze, append its held tools to its cached agent (the sent
    prefix kept, one prompt-cache miss) and clear the keys. False while a turn runs: nothing is
    rebuilt mid-turn and the set stays unannounced, so the next reply offers it again."""
    from agent import tool_snapshot, tools_ready

    with _profile_scope(runner, source):
        tool_snapshot.release_tool_freeze(session_id)
        if runner._is_session_running(session_key):
            sessions.patch_model_config(session_id, {tools_ready.ANNOUNCED_KEY: None})
            return False
        agent = runner._cached_agent_for(session_key)
        if agent is not None:
            tool_snapshot.refresh_agent_mcp_tools(agent, quiet_mode=True, preserve_prefix=True, release_held=True)
        tools_ready.clear_tools_ready(sessions, session_id)
    return True


def _save_auto_reload(runner: Any, source: Any) -> bool:
    """Persist ``approvals.tools_ready_auto_reload: true`` in the profile serving ``source`` (under
    multiplex, inside that profile's runtime scope)."""
    from cli import save_config_value

    try:
        with _profile_scope(runner, source):
            return bool(save_config_value("approvals.tools_ready_auto_reload", True))
    except Exception as exc:
        logger.warning("Failed to persist tools_ready_auto_reload=true: %s", exc, exc_info=True)
        return False
