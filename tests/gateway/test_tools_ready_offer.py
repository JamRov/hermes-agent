"""The messaging-platform offer to reload when tools a chat holds back became ready."""

from __future__ import annotations

import contextlib
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from agent import tools_ready
from gateway import tools_ready_offer
from gateway.config import Platform
from gateway.platforms.event import MessageEvent
from gateway.session import SessionSource

SESSION_KEY = "agent:main:telegram:dm:c1"


class _Sessions:
    def __init__(self, config=None):
        self.config = dict(config or {})

    def get_model_config_value(self, _sid, key, default=None):
        return self.config.get(key, default)

    def patch_model_config(self, _sid, patch):
        for key, value in patch.items():
            if value is None:
                self.config.pop(key, None)
            else:
                self.config[key] = value


def _event() -> MessageEvent:
    source = SessionSource(platform=Platform.TELEGRAM, user_id="u1", chat_id="c1", user_name="t", chat_type="dm")
    return MessageEvent(text="hi", source=source, message_id="m1")


def _runner(sessions, *, multiplex=False, fallback=None, busy=False, agents=None):
    adapter = MagicMock()
    adapter.send = AsyncMock()
    return SimpleNamespace(
        config=SimpleNamespace(multiplex_profiles=multiplex),
        adapter=adapter,
        _persistence_for_key=lambda _key: SimpleNamespace(sessions=sessions),
        _request_slash_confirm=AsyncMock(return_value=fallback),
        _delivery_adapter_for=lambda _source: adapter,
        _reply_metadata=lambda _event: {"thread": "t1"},
        _execute_mcp_reload=AsyncMock(side_effect=AssertionError("a profile-wide MCP reload")),
        _is_session_running=lambda _key: busy,
        _cached_agent_for=lambda key: (agents or {}).get(key),
        _resolve_profile_home_for_source=lambda _source: "/profiles/personal",
    )


@pytest.fixture
def snapshot(monkeypatch):
    """Records what the Approve path does to the tools[] freeze and to cached agents."""
    from agent import tool_snapshot
    calls = {"released": [], "refreshed": []}
    monkeypatch.setattr(tool_snapshot, "release_tool_freeze", lambda sid: calls["released"].append(sid))
    monkeypatch.setattr(tool_snapshot, "refresh_agent_mcp_tools",
                        lambda agent, **kw: calls["refreshed"].append((agent, kw)) or set())
    return calls


@pytest.fixture(autouse=True)
def _setup(monkeypatch):
    monkeypatch.setattr(tools_ready, "toolsets_for", lambda names: sorted({n.split("_")[0] for n in names}))
    from approval import slash_confirm
    monkeypatch.setattr(slash_confirm, "get_pending", lambda _key: None)


async def _offer(runner):
    await tools_ready_offer.offer_tools_ready(runner, _event(), session_key=SESSION_KEY, session_id="s1")


def _handler(runner):
    return runner._request_slash_confirm.call_args.kwargs["handler"]


@pytest.mark.asyncio
async def test_offer_sent_once_per_set():
    sessions = _Sessions({tools_ready.HELD_KEY: ["ha_get_state", "ha_list_entities"]})
    runner = _runner(sessions)
    await _offer(runner)
    await _offer(runner)
    assert runner._request_slash_confirm.await_count == 1
    kwargs = runner._request_slash_confirm.call_args.kwargs
    assert kwargs["command"] == "tools_ready"
    assert kwargs["title"] == "New tools ready"
    assert kwargs["message"].startswith("ha (2 tools) are ready for this chat. Reload to use them.")


@pytest.mark.asyncio
async def test_offer_skipped_when_confirm_pending(monkeypatch):
    from approval import slash_confirm
    monkeypatch.setattr(slash_confirm, "get_pending", lambda _key: {"command": "reload"})
    sessions = _Sessions({tools_ready.HELD_KEY: ["ha_get_state"]})
    runner = _runner(sessions)
    await _offer(runner)
    runner._request_slash_confirm.assert_not_awaited()
    assert tools_ready.ANNOUNCED_KEY not in sessions.config  # not spent: offered after the pending prompt


@pytest.mark.asyncio
async def test_offer_skipped_when_nothing_held():
    runner = _runner(_Sessions())
    await _offer(runner)
    runner._request_slash_confirm.assert_not_awaited()


@pytest.mark.asyncio
async def test_text_fallback_sent_to_the_chat():
    sessions = _Sessions({tools_ready.HELD_KEY: ["ha_get_state"]})
    runner = _runner(sessions, fallback="the prompt as text")
    await _offer(runner)
    runner.adapter.send.assert_awaited_once_with("c1", "the prompt as text", metadata={"thread": "t1"})


@pytest.mark.asyncio
async def test_once_reloads_only_this_chat(snapshot):
    """Approve releases this chat's freeze and appends its held tools (prefix kept); another chat of
    the profile and its MCP servers are untouched."""
    sessions = _Sessions({tools_ready.HELD_KEY: ["ha_get_state"]})
    mine, other = object(), object()
    runner = _runner(sessions, agents={SESSION_KEY: mine, "agent:main:telegram:dm:c2": other})
    await _offer(runner)
    reply = await _handler(runner)("once")
    assert snapshot["released"] == ["s1"]
    assert [agent for agent, _kw in snapshot["refreshed"]] == [mine]
    assert snapshot["refreshed"][0][1]["preserve_prefix"] is True
    assert snapshot["refreshed"][0][1]["release_held"] is True
    assert not sessions.config  # held and announced cleared
    assert reply == "Reloaded. The new tools are available from your next message."


@pytest.mark.asyncio
async def test_once_while_busy_waits_for_the_turn(snapshot):
    """A tap during a running turn rebuilds nothing mid-turn; the set is offered again after it."""
    from agent.i18n import t

    sessions = _Sessions({tools_ready.HELD_KEY: ["ha_get_state"]})
    runner = _runner(sessions, busy=True, agents={SESSION_KEY: object()})
    await _offer(runner)
    reply = await _handler(runner)("once")
    assert snapshot["refreshed"] == []
    assert sessions.config == {tools_ready.HELD_KEY: ["ha_get_state"]}  # not spent: offered again
    assert reply == t("gateway.tools_ready.busy")


@pytest.mark.asyncio
async def test_always_saves_setting_in_profile_scope(monkeypatch, snapshot):
    import cli
    import gateway.run as gateway_run

    scopes, saved = [], []

    @contextlib.contextmanager
    def _scope(home, *_a, **_k):
        scopes.append(str(home))
        yield

    monkeypatch.setattr(gateway_run, "_profile_runtime_scope", _scope)
    monkeypatch.setattr(cli, "save_config_value", lambda key, value: saved.append((key, value, list(scopes))) or True)
    sessions = _Sessions({tools_ready.HELD_KEY: ["ha_get_state"]})
    runner = _runner(sessions, multiplex=True)
    await _offer(runner)
    reply = await _handler(runner)("always")
    assert saved and saved[0][:2] == ("approvals.tools_ready_auto_reload", True)
    assert saved[0][2] == [str(__import__("pathlib").Path("/profiles/personal"))]
    assert snapshot["released"] == ["s1"]
    assert "tools_ready_auto_reload" in reply


@pytest.mark.asyncio
async def test_cancel_keeps_announced():
    sessions = _Sessions({tools_ready.HELD_KEY: ["ha_get_state"]})
    runner = _runner(sessions)
    await _offer(runner)
    reply = await _handler(runner)("cancel")
    assert sessions.config[tools_ready.ANNOUNCED_KEY] == ["ha_get_state"]
    assert reply == "Not reloaded. The new tools wait until you reload or start a new chat."


@pytest.mark.asyncio
async def test_offer_text_has_no_env_names():
    sessions = _Sessions({tools_ready.HELD_KEY: ["ha_get_state"]})
    runner = _runner(sessions)
    await _offer(runner)
    message = runner._request_slash_confirm.call_args.kwargs["message"]
    assert "ha_get_state" not in message and "HASS" not in message and "TOKEN" not in message


@pytest.mark.asyncio
async def test_offer_runs_after_the_reply_is_delivered():
    sessions = _Sessions({tools_ready.HELD_KEY: ["ha_get_state"]})
    runner = _runner(sessions)
    registered = {}
    runner.adapter.register_post_delivery_callback = lambda key, cb, generation=None: registered.update(
        key=key, cb=cb, generation=generation)
    tools_ready_offer.schedule_tools_ready_offer(runner, _event(), session_key=SESSION_KEY, session_id="s1",
                                                 generation=7)
    runner._request_slash_confirm.assert_not_awaited()  # nothing before the reply lands
    assert registered["key"] == SESSION_KEY and registered["generation"] == 7
    await registered["cb"]()
    runner._request_slash_confirm.assert_awaited_once()
