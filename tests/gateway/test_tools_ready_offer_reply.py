"""A reply to the tools-ready offer: only the explicit commands (or buttons) answer it."""

import pytest


@pytest.mark.parametrize("reply, answered", [
    ("yes", False), ("ok", False), ("no", False), ("always", False),
    ("/approve", True), ("/always", True), ("/cancel", True)])
def test_offer_answers_only_explicit_commands(monkeypatch, reply, answered):
    """The offer is unrequested and lands under the bot's reply: a plain "yes" answers the reply (it
    reaches the agent), never the offer. Only the commands (or buttons) resolve it."""
    import asyncio

    from approval import slash_confirm
    from tests.gateway.test_approval_answer_slash_gate import ADMIN, _event, _runner

    monkeypatch.setenv("TELEGRAM_ALLOWED_USERS", "*")
    slash_confirm._pending.clear()
    runner = _runner({})
    key = runner._session_key_for_source(_event(ADMIN, "").source)
    chosen = []

    async def handler(choice):
        chosen.append(choice)
        return "done"
    try:
        slash_confirm.register(key, "cid", "tools_ready", handler, authority=None)
        result = asyncio.run(runner._hm_slash_confirm_reply(_event(ADMIN, reply), key))
        assert bool(chosen) is answered
        if not answered:
            assert result is None and slash_confirm.get_pending(key)
    finally:
        slash_confirm._pending.clear()
