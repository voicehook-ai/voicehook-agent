"""`voicehook-agent call-me --new-call` (Ravi 16.12.): start a call and phone the human into it with one
command. POST /api/agent/call_me with the owner agent key; --join then joins the returned invite."""
from __future__ import annotations

import json

import pytest

cli = pytest.importorskip("voicehook_agent.cli", reason="livekit/httpx not installed in this environment")

KEY = "vhak_" + "c" * 3 + "-callnew"   # zerlegt, kein echter Schlüssel (gitleaks)
URL = "https://voicehook.ai/r/blau-tiger-wald-AB12?invite=x"
OK = {"status": "answered", "answered": True, "phone_call_id": 9, "billed_eur": 0.0,
      "room": "blau-tiger-wald-AB12", "operator_invite_url": URL, "expires_in": 1799, "next_action": "join"}


class _Resp:
    def __init__(self, code, body):
        self.status_code, self._body = code, body
        self.text = json.dumps(body)

    def json(self):
        return self._body


@pytest.fixture
def calls(monkeypatch):
    seen = type("L", (list,), {})()
    seen.resp = _Resp(200, OK)

    def _post(url, json=None, headers=None, timeout=None):
        seen.append({"url": url, "json": json, "headers": headers, "timeout": timeout})
        return seen.resp

    monkeypatch.setattr(cli.httpx, "post", _post)
    for k in ("VOICEHOOK_API_BASE", "VOICEHOOK_AGENT_KEY_HOST"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("VOICEHOOK_AGENT_KEY", KEY)
    return seen


def _run(argv, capsys):
    with pytest.raises(SystemExit) as e:
        cli.main(argv)
    out = capsys.readouterr().out.strip().splitlines()
    return e.value.code, json.loads(out[-1])


def test_new_call_phones_and_prints_join_hint(calls, capsys):
    rc, out = _run(["call-me", "--new-call", "--reason", "done", "--message", "Fertig, kurz reden?"], capsys)
    assert rc == 0 and out["ok"] and out["type"] == "call_me" and out["room"] == OK["room"]
    assert "voicehook-agent join" in out["hint"]
    c = calls[0]
    assert c["url"] == "https://voicehook.ai/api/agent/call_me"
    assert c["json"] == {"reason": "done", "message": "Fertig, kurz reden?"}
    assert c["headers"]["authorization"] == f"Bearer {KEY}"
    assert KEY not in json.dumps(out)


def test_room_is_sent(calls, capsys):
    rc, _ = _run(["call-me", "--room", "gruen-fuchs-berg-CD34", "--reason", "decision"], capsys)
    assert rc == 0 and calls[0]["json"] == {"reason": "decision", "room": "gruen-fuchs-berg-CD34"}


def test_join_after_pickup(calls, capsys, monkeypatch):
    joined = []
    real = cli.main

    def fake_main(argv=None):
        if argv and argv[0] == "join":
            joined.append(argv)
            raise SystemExit(0)
        return real(argv)
    monkeypatch.setattr(cli, "main", fake_main)
    rc, out = _run(["call-me", "--new-call", "--reason", "done", "--join", "--name", "Ravi", "--model", "Opus"],
                   capsys)
    assert rc == 0 and out["ok"] and "hint" not in out
    assert joined == [["join", URL, "--name", "Ravi", "--model", "Opus", "--keep-alive", "--idle-timeout", "0",
                       "--json"]]


def test_join_needs_name_and_model(calls, capsys):
    with pytest.raises(SystemExit) as e:
        cli.main(["call-me", "--new-call", "--reason", "done", "--join"])
    assert e.value.code == 2 and calls == []


def test_not_answered_and_refused(calls, capsys):
    calls.resp = _Resp(200, {"status": "no_answer", "phone_call_id": 10, "billed_eur": 0.0, "room": "r",
                             "operator_invite_url": URL})
    rc, out = _run(["call-me", "--new-call", "--reason", "done"], capsys)
    assert rc == 1 and not out["ok"] and "hint" not in out
    calls.resp = _Resp(404, {"detail": "unknown or expired bridge session"})
    rc, out = _run(["call-me", "--room", "x-y-z", "--reason", "done"], capsys)
    assert rc == 1 and out["error"] == "not_allowed" and "created this room" in out["detail"]


def test_without_key(calls, capsys, monkeypatch):
    monkeypatch.delenv("VOICEHOOK_AGENT_KEY")
    monkeypatch.setattr(cli.vagentkey, "get", lambda: None)
    rc, out = _run(["call-me", "--new-call", "--reason", "done"], capsys)
    assert rc == 2 and out["error"] == "agent_key_missing" and calls == []
