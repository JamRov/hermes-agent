"""session.info carries the tools a chat holds back although they are ready (the Desktop notice)."""

from types import SimpleNamespace

import pytest

from agent import tools_ready
from tui_gateway import server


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


def _agent(**extra):
    return SimpleNamespace(session_id="s1", model="m", provider="p", tools=[], **extra)


@pytest.fixture
def repo(monkeypatch):
    sessions = _Sessions()
    monkeypatch.setattr(tools_ready, "_session_repo", lambda _agent: sessions)
    monkeypatch.setattr(tools_ready, "toolsets_for", lambda names: sorted({n.split("_")[0] for n in names}))
    return sessions


def test_session_info_carries_tools_ready(repo):
    repo.config[tools_ready.HELD_KEY] = ["ha_get_state", "ha_list_entities"]
    info = server._session_info(_agent(), {"session_key": "s1"})
    assert info["tools_ready"] == {
        "tools": ["ha_get_state", "ha_list_entities"], "toolsets": ["ha"], "auto_loaded": []}


def test_session_info_no_field_when_nothing_held(repo):
    info = server._session_info(_agent(), {"session_key": "s1"})
    assert info["tools_ready"] is None


def test_session_info_reports_auto_loaded_once(repo):
    agent = _agent(_tools_ready_loaded=["ha_get_state"])
    first = server._session_info(agent, {"session_key": "s1"})
    assert first["tools_ready"] == {"tools": [], "toolsets": ["ha"], "auto_loaded": ["ha_get_state"]}
    assert server._session_info(agent, {"session_key": "s1"})["tools_ready"] is None


def test_session_info_omits_the_field_when_the_read_fails(repo, monkeypatch):
    def boom(*_a, **_k):
        raise RuntimeError("store gone")
    monkeypatch.setattr(tools_ready, "held_names", boom)
    assert "tools_ready" not in server._session_info(_agent(), {"session_key": "s1"})


def test_session_info_without_a_store_is_no_news(monkeypatch):
    monkeypatch.setattr(tools_ready, "_session_repo", lambda _agent: None)
    assert "tools_ready" not in server._session_info(_agent(), {"session_key": "s1"})
