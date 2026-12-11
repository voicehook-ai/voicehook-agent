"""0.39.0 chatsuche_poll.py: the caretaker answers Delta's chat searches (server voicehook-v4 chatsuche_allein.py)."""
import json
import os
import sys

from voicehook_agent import caretaker, chatsuche_poll
from voicehook_agent import chatsuche as cs

DEV = {"device_token": "vhdv_test", "base": "https://srv.test"}
HITS = [{"bereich": "salesengine", "ts": "2026-12-10 09:15", "head": "-home-x-repo", "session": "abcdef12",
         "text": "Lemlist läuft", "score": -2}]


def _fake(tmp_path, mode=0o700):
    p = tmp_path / "suche"
    rec = tmp_path / "argv.json"
    p.write_text(f"#!{sys.executable}\nimport json, sys\nopen({str(rec)!r}, 'w').write(json.dumps(sys.argv[1:]))\n"
                 f"print({json.dumps(json.dumps(HITS))})\n")
    os.chmod(p, mode)
    return p, rec


class Http:
    def __init__(self, poll_status=200, requests=None):
        self.calls = []
        self.poll_status = poll_status
        self.requests = requests or []

    def __call__(self, method, url, body=None, token="", timeout=0):
        self.calls.append((method, url, body, token))
        if url.endswith("/poll"):
            return self.poll_status, {"requests": self.requests}
        return 200, {"ok": True}


def _poller(tmp_path, http, mode=0o700):
    p, rec = _fake(tmp_path, mode)
    return chatsuche_poll.Poller(http=http, load_device=lambda: DEV, env={cs.ENV_BIN: str(p)}), rec


def test_answers_request_in_body_only(tmp_path, monkeypatch):
    http = Http(requests=[{"id": "a" * 32, "q": "Lemlist $(id)", "bereich": "salesengine", "expires_in": 4.5}])
    pol, rec = _poller(tmp_path, http)
    monkeypatch.setenv(cs.ENV_BIN, pol.env[cs.ENV_BIN])
    assert pol.step() == 0.0
    (m1, u1, b1, t1), (m2, u2, b2, t2) = http.calls
    assert t2 == "vhdv_test"
    assert (m1, u1, b1, t1) == ("POST", "https://srv.test/api/device/chatsuche/poll",
                                {"capabilities": ["chatsuche"], "wait": 25}, "vhdv_test")
    assert m2 == "POST" and u2 == "https://srv.test/api/device/chatsuche/" + "a" * 32
    assert "Lemlist" not in u1 + u2                       # the question never in a URL
    assert b2["ok"] and b2["treffer"] == [{"bereich": "salesengine", "zeit": "2026-12-10 09:15", "head": "repo",
                                           "text": "Lemlist läuft"}]
    assert json.loads(rec.read_text()) == ["--bereich", "salesengine", "-n", "8", "--json", "--", "Lemlist $(id)"]


def test_no_capability_without_program(tmp_path):
    http = Http()
    pol = chatsuche_poll.Poller(http=http, load_device=lambda: DEV, env={cs.ENV_BIN: str(tmp_path / "fehlt")})
    assert pol.step() == chatsuche_poll.NOT_SET_UP_S and http.calls == []


def test_group_writable_program_never_announced(tmp_path):
    http = Http()
    pol, _ = _poller(tmp_path, http, 0o720)
    os.chmod(pol.env[cs.ENV_BIN], 0o720)
    assert pol.step() == chatsuche_poll.NOT_SET_UP_S and http.calls == []


def test_no_device_no_poll(tmp_path):
    http = Http()
    p, _ = _fake(tmp_path)
    pol = chatsuche_poll.Poller(http=http, load_device=lambda: None, env={cs.ENV_BIN: str(p)})
    assert pol.step() == chatsuche_poll.NOT_SET_UP_S and http.calls == []


def test_server_off_or_refused_backs_off(tmp_path):
    for st in (404, 403, 401):
        pol, _ = _poller(tmp_path, Http(poll_status=st))
        assert pol.step() == chatsuche_poll.OFF_BACKOFF_S


def test_refused_area_answered_not_run(tmp_path, monkeypatch):
    http = Http(requests=[{"id": "b" * 32, "q": "x", "bereich": "privat"}])
    pol, rec = _poller(tmp_path, http)
    monkeypatch.setenv(cs.ENV_BIN, pol.env[cs.ENV_BIN])
    pol.step()
    assert http.calls[1][2] == {"ok": False, "grund": "bereich_unzulaessig"} and not rec.exists()


def test_bad_request_id_ignored(tmp_path):
    http = Http(requests=[{"id": "../x", "q": "x"}, "kaputt"])
    pol, _ = _poller(tmp_path, http)
    pol.step()
    assert len(http.calls) == 1


def test_caretaker_starts_poller_only_in_daemon(monkeypatch):
    started = []
    monkeypatch.setattr(chatsuche_poll, "start_thread", lambda *a, **k: started.append(1))
    caretaker.Caretaker(chatsuche_poll=False).run(should_stop=lambda: True)
    assert started == []
    caretaker.Caretaker(chatsuche_poll=True).run(should_stop=lambda: True)
    assert started == [1]
