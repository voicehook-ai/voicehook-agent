"""voicehook-agent channel: Claude Code channel capability + queue -> notifications."""
from __future__ import annotations

import io
import json
import threading

from voicehook_agent import channel as ch
from voicehook_agent import session as vsession


def test_initialize_declares_channel_capability():
    r = ch.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                   "params": {"protocolVersion": "2025-06-18"}})
    caps = r["result"]["capabilities"]
    assert caps["experimental"] == {"claude/channel": {}}
    assert "tools" not in caps  # one-way: answers go through say
    assert "voicehook-agent say" in r["result"]["instructions"]


def test_forward_only_what_concerns_me():
    assert ch.forward({"ok": True, "type": "user", "text": "Otto, hörst du?"})
    assert not ch.forward({"ok": True, "type": "user", "text": "x", "info_only": True})
    assert not ch.forward({"ok": True, "type": "timeout"})
    assert not ch.forward({"ok": True, "type": "user", "text": "  "})
    assert ch.forward({"ok": True, "type": "decision", "answer": "A"})
    assert ch.forward({"ok": True, "type": "ended", "reason": "left"})
    assert not ch.forward({"ok": False, "type": "user", "text": "x"})


def test_notification_shape_and_meta_keys():
    n = ch.notification({"type": "user", "text": "Otto, wie weit?", "speaker": "Oliver",
                         "addressed_to_you": True, "seq": 7, "since_last": [{"text": "a"}]})
    assert n["method"] == "notifications/claude/channel"
    p = n["params"]
    assert p["content"] == "Otto, wie weit?"
    assert p["meta"] == {"type": "user", "speaker": "Oliver", "wake_you": "true",
                         "addressed_to_you": "true", "since_last_n": "1", "seq": "7"}
    assert all(k.replace("_", "").isalnum() for k in p["meta"])
    assert ch.notification({"type": "ended", "reason": "idle"})["params"]["content"] == "call ended (idle)"


def test_pump_pushes_acks_and_waits_without_join():
    replies = [{"ok": True, "type": "timeout"},
               {"ok": True, "type": "user", "text": "Otto, hallo", "seq": 3},
               {"ok": True, "type": "user", "text": "für Bob", "info_only": True, "seq": 4}]
    sent, reqs, stop = [], [], threading.Event()
    calls = {"n": 0}

    def resolve(session, wait=0.0):
        calls["n"] += 1
        if calls["n"] == 1:
            raise vsession.SessionError("no join")
        return "sock"

    def request(sock, obj, timeout=None):
        reqs.append(obj)
        if obj["cmd"] == "ack":
            return {"ok": True}
        if not replies:
            stop.set()
            return {"ok": True, "type": "timeout"}
        return replies.pop(0)

    ch.pump(sent.append, None, stop, resolve=resolve, request=request, sleep=lambda s: None)
    assert [n["params"]["content"] for n in sent] == ["Otto, hallo"]
    assert {"cmd": "ack", "seq": 3} in reqs and {"cmd": "ack", "seq": 4} in reqs
    assert all(r.get("lease") for r in reqs if r["cmd"] == "next")


def test_serve_starts_pump_after_initialized(monkeypatch):
    started = threading.Event()
    monkeypatch.setattr(ch, "pump", lambda *a, **k: started.set())
    inp = io.StringIO("\n".join(json.dumps(m) for m in [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}]) + "\n")
    out = io.StringIO()
    assert ch.serve(inp, out) == 0
    lines = [json.loads(x) for x in out.getvalue().splitlines()]
    assert lines[0]["id"] == 1 and lines[1] == {"jsonrpc": "2.0", "id": 2, "result": {"tools": []}}
    assert started.wait(2)
