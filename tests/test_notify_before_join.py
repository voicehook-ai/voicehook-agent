"""0.37.0 notify-me when nobody is in the call (Oliver 08.12., room solid-quartz-flux-3BMZ).

Before: `create_call` -> `join` waits for the human (HTTP 409) -> `notify-me` answered "not connected to the
call (yet)". The SMS was impossible exactly when it is needed. Now the waiting join texts the human the link
into that very room with the owner agent key, and `notify-me` without any join creates a new call."""
from __future__ import annotations

import asyncio
import types

import pytest

cli = pytest.importorskip("voicehook_agent.cli", reason="livekit/httpx not installed in this environment")

BASE, SLUG, KEY = "https://voicehook.ai", "solid-quartz-flux-3BMZ", "vhak_" + "a" * 40


@pytest.fixture
def key(monkeypatch):
    monkeypatch.setattr(cli.vagentkey, "get", lambda: KEY)
    monkeypatch.setattr(cli.vagentkey, "for_base", lambda k, b: k)
    return KEY


def _ctl(api_base=BASE):
    """A join that is still waiting for the human: no LiveKit token, no pump token, no bridge room."""
    return types.SimpleNamespace(room=None, lk_jwt="", helper_pump=None, api_base=api_base, slug=SLUG)


def _post(answers, seen):
    async def post(url, body, headers):
        seen.append((url, body, headers))
        return answers.pop(0)
    return post


def test_waiting_join_texts_the_human_into_this_room(key, monkeypatch):
    seen: list = []
    monkeypatch.setattr(cli, "_notify_before_join", lambda api, slug, body: cli.__dict__["_nbj"](api, slug, body))
    cli._nbj = lambda api, slug, body: _orig(api, slug, body, post=_post([(200, {"status": "sms_sent", "room": SLUG})], seen))
    out = asyncio.run(cli._phone_post(_ctl(), "notify_me", {"reason": "decision", "message": "kurz rein"}))
    assert out["ok"] is True and out["status"] == "sms_sent" and out["before_join"] is True
    url, body, headers = seen[0]
    assert url == BASE + "/api/agent/notify_me"
    assert body == {"reason": "decision", "message": "kurz rein", "room": SLUG}      # this very room
    assert headers["authorization"] == f"Bearer {KEY}" and KEY not in str(out)     # key never in the answer


_orig = cli._notify_before_join


def test_the_old_answer_is_gone_for_notify_me_and_stays_for_call_me(key):
    out = asyncio.run(cli._phone_post(_ctl(api_base=""), "call_me", {"reason": "done"}))
    assert out == {"ok": False, "type": "call_me", "error": "not connected to the call (yet)"}   # a phone call needs the call
    seen: list = []
    out = asyncio.run(_orig(BASE, SLUG, {"reason": "done"}, post=_post([(200, {"status": "sms_sent"})], seen)))
    assert out["ok"] is True and "not connected" not in str(out)


def test_without_key_it_says_what_to_do_and_sends_nothing(monkeypatch):
    monkeypatch.setattr(cli.vagentkey, "get", lambda: None)
    monkeypatch.setattr(cli.vagentkey, "for_base", lambda k, b: None)
    seen: list = []
    out = asyncio.run(_orig(BASE, SLUG, {"reason": "done"}, post=_post([], seen)))
    assert out["ok"] is False and seen == [] and "agent key" in out["error"] and "not connected" not in out["error"]


@pytest.mark.parametrize(("status", "data", "needle"), [
    (404, {"detail": "unknown or expired bridge session"}, "account that created this call"),
    (422, {"detail": "message: no link"}, "message: no link"),
    (429, {}, "HTTP 429"),
    (200, {"status": "refused", "why": "quiet_hours"}, None),
])
def test_refusals_are_reported_plainly(key, status, data, needle):
    out = asyncio.run(_orig(BASE, SLUG, {"reason": "done"}, post=_post([(status, data)], [])))
    assert out["ok"] is False and out["type"] == "notify_me"
    if needle:
        assert needle in out["error"] and KEY not in out["error"]
    else:
        assert out["status"] == "refused" and out["why"] == "quiet_hours"     # account rules: the server's words


def test_join_knows_the_server_before_the_first_token():
    import inspect

    src = inspect.getsource(cli._join)
    assert src.index("ctl.api_base = api_base") < src.index("_connect_and_listen(")


# ---- `notify-me` without any running join ---------------------------------------------------------------- #
def _args(**kw):
    return types.SimpleNamespace(cmd="notify-me", reason="blocked", message=None, base=None, new_call=False, **kw)


def test_no_join_and_key_creates_a_new_call(key, capsys):
    ran: list = []
    rc = cli._run_notify(_args(), client=lambda a: ran.append("client") or 3,
                         new=lambda a: ran.append("new") or 0, has_join=lambda: False)
    assert rc == 0 and ran == ["new"] and "no running join" in capsys.readouterr().err


def test_running_join_is_asked_as_before(key):
    ran: list = []
    rc = cli._run_notify(_args(), client=lambda a: ran.append("client") or 0,
                         new=lambda a: ran.append("new") or 0, has_join=lambda: True)
    assert rc == 0 and ran == ["client"]


def test_no_join_and_no_key_is_the_usual_exit_3(monkeypatch):
    monkeypatch.setattr(cli.vagentkey, "get", lambda: None)
    monkeypatch.setattr(cli.vagentkey, "for_base", lambda k, b: None)
    ran: list = []
    rc = cli._run_notify(_args(), client=lambda a: ran.append("client") or 3,
                         new=lambda a: ran.append("new") or 0, has_join=lambda: False)
    assert rc == 3 and ran == ["client"]


def test_main_routes_notify_me_through_run_notify():
    import inspect

    src = inspect.getsource(cli.main)
    assert 'if args.cmd == "notify-me":\n        sys.exit(_run_notify(args))' in src
    assert src.index("_run_notify_new(args)") < src.index("sys.exit(_run_notify(args))")   # --new-call first


def test_older_server_that_made_a_new_call_is_said_plainly(key):
    """A server without the room parameter ignores it and creates a new call: the answer must not look
    like the SMS went into the waiting room."""
    data = {"status": "sms_sent", "room": "ganz-anderer-raum-AB12", "operator_invite_url": "https://x/r/y?invite=z"}
    out = asyncio.run(_orig(BASE, SLUG, {"reason": "done"}, post=_post([(200, data)], [])))
    assert out["ok"] is True and out["other_room"] is True and "NEW call" in out["hint"]
    same = asyncio.run(_orig(BASE, SLUG, {"reason": "done"}, post=_post([(200, {"status": "sms_sent", "room": SLUG})], [])))
    assert "other_room" not in same and "hint" not in same
