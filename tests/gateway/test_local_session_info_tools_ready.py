"""The local Desktop dials the canonical gateway, so its ``session.info`` (``local_session_info`` and the
end-of-turn ``publish_settled_info``) must carry ``tools_ready`` for the reload notice to appear."""
from __future__ import annotations

from types import SimpleNamespace

import pytest


@pytest.fixture
def toolsets(monkeypatch):
    from agent import tools_ready
    monkeypatch.setattr(tools_ready, "toolsets_for", lambda names: ["homeassistant"] if list(names) else [])


async def _info(tmp_path, monkeypatch, held):
    from gateway.session_contract import SessionRef
    from gateway.session_local import local_session_info
    from tests.gateway.test_surface_admission import _authority

    async def answer(event):
        return "ok"
    authority = await _authority(tmp_path, monkeypatch, answer)
    authority.runner._cached_agent_for = lambda route: SimpleNamespace(model="m", provider="custom", tools=[])
    if held is not None:
        authority.persistence.sessions.patch_model_config("s", {"tools_ready_held": held})
    return local_session_info(authority, SessionRef("p", "s"))


@pytest.mark.asyncio
async def test_canonical_session_info_carries_held_tools(tmp_path, monkeypatch, toolsets):
    info = await _info(tmp_path, monkeypatch, ["ha_get_state"])
    assert info["tools_ready"] == {"tools": ["ha_get_state"], "toolsets": ["homeassistant"], "auto_loaded": []}
    from tui_gateway.contracts.registry import CANONICAL_METHODS
    CANONICAL_METHODS["session.info"].result.model_validate(
        {**info, "profile_name": "default", "desktop_protocol": "hermes-gateway-v1", "lazy": False})


@pytest.mark.asyncio
async def test_canonical_session_info_reports_nothing_held_as_cleared(tmp_path, monkeypatch, toolsets):
    info = await _info(tmp_path, monkeypatch, None)
    assert "tools_ready" in info and info["tools_ready"] is None


@pytest.mark.asyncio
async def test_canonical_session_info_omits_the_key_when_the_read_fails(tmp_path, monkeypatch, toolsets):
    from agent import tools_ready

    def boom(*_a, **_k):
        raise RuntimeError("store gone")
    monkeypatch.setattr(tools_ready, "held_names", boom)
    info = await _info(tmp_path, monkeypatch, ["ha_get_state"])
    assert "tools_ready" not in info  # no news, so Desktop keeps what it shows


def test_settled_info_reports_auto_loaded_tools_once(monkeypatch, toolsets):
    from gateway import session_local
    from gateway.session_local_inventory import publish_settled_info

    published = []
    authority = SimpleNamespace(profile_id="p", sessions={})
    turn = SimpleNamespace(
        _ctx=SimpleNamespace(inbound_message_id=None, session_key="route-1"),
        _approval_owner=(authority, "s", 1),
        _runner=SimpleNamespace(),
        _publish_execution=lambda kind, payload: published.append((kind, payload)),
    )
    agent = SimpleNamespace(model="m", provider="p", tools=None, _cached_system_prompt="",
                            context_compressor=None, _tools_ready_loaded=["ha_get_state"])
    monkeypatch.setattr(session_local, "local_session_info", lambda *_a, **_k: {"tools_ready": None})

    publish_settled_info(turn, agent)
    assert published[0][1]["tools_ready"] == {
        "tools": [], "toolsets": ["homeassistant"], "auto_loaded": ["ha_get_state"]}
    assert not agent._tools_ready_loaded

    publish_settled_info(turn, agent)
    assert published[1][1]["tools_ready"] is None


def test_stored_session_id_follows_the_binding_receipt(monkeypatch):
    from gateway import session_local

    class _Bindings:
        def receipt(self, sid):
            if sid == "acp-target":
                return SimpleNamespace(entry={"session_id": "stored-row"})
            raise KeyError(sid)
    store = SimpleNamespace(bindings=_Bindings())
    monkeypatch.setattr(session_local, "authority_persistence", lambda _authority: store)
    assert session_local.stored_session_id(object(), "acp-target") == "stored-row"
    assert session_local.stored_session_id(object(), "plain") == "plain"
