"""`voicehook-agent notify-me --new-call` (Oliver 07.12.: the agent works alone for hours, needs a
decision, nobody is in a call): POST /api/agent/notify_me with the owner agent key, no running join,
no room. The server creates the call and texts the human the link."""
from __future__ import annotations

import json

import pytest

cli = pytest.importorskip("voicehook_agent.cli", reason="livekit/httpx not installed in this environment")

KEY = "vhak_" + "n" * 3 + "-notify"   # zerlegt, kein echter Schlüssel (gitleaks)
OK = {"status": "sms_sent", "phone_call_id": 7, "billed_eur": 0.1, "link_valid_s": 600,
      "room": "blau-tiger-wald-AB12", "operator_invite_url": "https://voicehook.ai/r/blau-tiger-wald-AB12?invite=x",
      "expires_in": 1799, "next_action": "Call join ..."}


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


def test_new_call_posts_reason_and_message_with_key_and_prints_join_hint(calls, capsys):
    rc, out = _run(["notify-me", "--new-call", "--reason", "decision", "--message", "  Links  oder rechts? "], capsys)
    assert rc == 0 and out["ok"] and out["type"] == "notify_me" and out["status"] == "sms_sent"
    assert out["room"] == OK["room"] and out["operator_invite_url"] == OK["operator_invite_url"]
    assert "voicehook-agent join" in out["hint"]
    c = calls[0]
    assert c["url"] == "https://voicehook.ai/api/agent/notify_me"
    assert c["json"] == {"reason": "decision", "message": "Links oder rechts?"}
    assert c["headers"]["authorization"] == f"Bearer {KEY}"
    assert KEY not in json.dumps(out)


def test_without_message_sends_reason_only(calls, capsys):
    _run(["notify-me", "--new-call", "--reason", "done"], capsys)
    assert calls[0]["json"] == {"reason": "done"}


def test_no_key_or_untrusted_host_sends_nothing(calls, capsys, monkeypatch):
    rc, out = _run(["notify-me", "--new-call", "--reason", "done", "--base", "https://evil.example"], capsys)
    assert rc == 2 and out["error"] == "agent_key_missing" and not calls
    monkeypatch.delenv("VOICEHOOK_AGENT_KEY")
    rc, out = _run(["notify-me", "--new-call", "--reason", "done"], capsys)
    assert rc == 2 and out["error"] == "agent_key_missing" and not calls


def test_too_long_message_is_refused_before_any_request(calls, capsys):
    rc, out = _run(["notify-me", "--new-call", "--reason", "done", "--message", "x" * 121], capsys)
    assert rc == 2 and out["error"] == "invalid_value" and not calls


def test_refused_by_account_rules_is_printed_and_exits_1(calls, capsys):
    calls.resp = _Resp(200, {"status": "refused", "why": "quiet_hours"})
    rc, out = _run(["notify-me", "--new-call", "--reason", "blocked"], capsys)
    assert rc == 1 and out["ok"] is False and out["why"] == "quiet_hours" and "hint" not in out


def test_sms_failed_keeps_the_servers_next_action_and_no_join_hint(calls, capsys):
    calls.resp = _Resp(200, {**OK, "status": "sms_failed", "next_action": "No working SMS link ..."})
    rc, out = _run(["notify-me", "--new-call", "--reason", "done"], capsys)
    assert rc == 1 and out["status"] == "sms_failed" and "hint" not in out
    assert out["next_action"].startswith("No working SMS link")


@pytest.mark.parametrize("code, err", [(404, "not_allowed"), (422, "invalid_value"), (429, "rate_limited"), (500, "http_error")])
def test_http_errors_are_named_and_never_show_the_key(calls, capsys, code, err):
    calls.resp = _Resp(code, {"detail": f"x {KEY} y"})
    rc, out = _run(["notify-me", "--new-call", "--reason", "done"], capsys)
    assert rc == 1 and out["error"] == err and out["status"] == code and KEY not in json.dumps(out)
