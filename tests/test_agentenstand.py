"""agentenstand.py: the caretaker sends name and state of all local sessions to the account, without a call."""
import json
import os
import subprocess

import pytest

from voicehook_agent import agentenstand as S
from voicehook_agent import caretaker, device, multisession, watchsessions

DEV = {"device_token": "vhdv_test", "base": "https://srv.test"}
NOW = 1_797_940_000.0


class Http:
    def __init__(self, status=200):
        self.calls, self.status = [], status

    def __call__(self, method, url, body=None, token="", timeout=0):
        self.calls.append((method, url, json.loads(json.dumps(body)), token))
        return self.status, {"ok": self.status == 200}


def _session(root, pid, name, status="busy", sid=None, cwd="/w/projekt", age=60, **kw):
    d = root / "sessions"
    d.mkdir(parents=True, exist_ok=True)
    s = {"pid": pid, "sessionId": sid or f"sid-{pid}", "cwd": cwd, "kind": "interactive", "name": name, "status": status,
         "statusUpdatedAt": int((NOW - age) * 1000), **kw}
    (d / f"{pid}.json").write_text(json.dumps(s))


def _transcript(root, sid, text):
    d = root / "projects" / "-w-projekt"
    d.mkdir(parents=True, exist_ok=True)
    p = d / f"{sid}.jsonl"
    p.write_text(json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": text}]}}) + "\n")
    return p


def _ps(*pids, prog="/x/claude --resume"):
    return lambda asked: "".join(f"{p} 1 {prog}\n" for p in asked if p in pids)


def _sammler(root, http, pids, *, env=None, clock=lambda: NOW, log=lambda *a, **k: None):
    return S.Sammler(http=http, load_device=lambda: DEV, clock=clock, log=log, env=env or {},
                     list_fn=lambda cfg, now, env=None: S.sessions(cfg, now, root=root, ps=_ps(*pids), env=env))


# ----- reading ------------------------------------------------------------------------------------
def test_states_and_age(tmp_path):
    for pid, st, kw in ((1, "busy", {}), (2, "shell", {}), (3, "idle", {}), (4, "busy", {"waitingFor": "permission"}),
                        (5, "waiting", {}), (6, "neu-unbekannt", {})):
        _session(tmp_path, pid, f"A{pid}", st, **kw)
    got = {r["name"]: r for r in S.sessions({"ordner": []}, NOW, root=tmp_path, ps=_ps(1, 2, 3, 4, 5, 6))}
    assert [got[f"A{i}"]["zustand"] for i in range(1, 7)] == ["arbeitet", "hintergrund", "still", "wartet", "wartet", "still"]
    assert got["A1"]["seit_s"] == 60.0


def test_dead_foreign_background_and_broken_files_are_left_out(tmp_path):
    _session(tmp_path, 1, "Leo")
    _session(tmp_path, 2, "Tot")
    _session(tmp_path, 3, "SDK", kind="sdk")
    (tmp_path / "sessions" / "9.json").write_text("{halb")
    assert [r["name"] for r in S.sessions({"ordner": []}, NOW, root=tmp_path, ps=_ps(1, 3))] == ["Leo"]
    assert S.sessions({"ordner": []}, NOW, root=tmp_path, ps=_ps(1, 2, prog="/usr/bin/vim")) == []   # pid reused


def test_folder_limit_never_patterns_and_scrubbed_name(tmp_path):
    drin = tmp_path / "drin"
    drin.mkdir()
    _session(tmp_path, 1, "Leo kunde@firma.de", cwd=str(drin))
    _session(tmp_path, 2, "Draussen", cwd=str(tmp_path))
    _session(tmp_path, 3, "Privat", cwd=str(drin))
    got = S.sessions({"ordner": [str(drin.resolve())]}, NOW, root=tmp_path, ps=_ps(1, 2, 3),
                     env={"VOICEHOOK_WATCH_NEVER": "privat"})
    assert [r["name"] for r in got] == ["Leo [mail]"]


# ----- sending ------------------------------------------------------------------------------------
def test_off_by_default_sends_nothing(tmp_path):
    _session(tmp_path, 1, "Leo")
    http = Http()
    assert _sammler(tmp_path, http, [1]).step() == S.OFF_S and http.calls == []


def test_one_list_per_minute_with_device_token_and_bring_in_ids(tmp_path):
    S.save_config(True)
    _session(tmp_path, 1, "Leo", sid="abc-1")
    _transcript(tmp_path, "abc-1", "Geheimer Verlauf")
    http = Http()
    assert _sammler(tmp_path, http, [1]).step() == S.TAKT_S
    ((m, url, body, tok),) = http.calls
    assert (m, url, tok) == ("POST", "https://srv.test/api/device/stand", "vhdv_test")
    assert body == {"agenten": [{"id": watchsessions.session_id_of(multisession.session_hash("abc-1")), "name": "Leo", "zustand": "arbeitet",
                                 "seit_s": 60.0}]}                       # never content


def test_unreadable_machine_sends_nothing_and_thread_survives(tmp_path):
    S.save_config(True)
    http, logs, naps = Http(), [], []

    def boom(cfg, now, env=None):
        raise subprocess.TimeoutExpired("ps", 5)

    s = S.Sammler(http=http, load_device=lambda: DEV, list_fn=boom, log=lambda e, **kv: logs.append((e, kv)))
    s.run(should_stop=lambda: len(naps) >= 2, sleep=naps.append)
    assert http.calls == [] and naps == [S.TAKT_S] * 2 and logs[0] == ("stand", {"ok": 0, "error": "TimeoutExpired"})


@pytest.mark.parametrize("status,wait", [(404, S.OLD_SERVER_S), (401, S.OLD_SERVER_S), (503, 10.0), (429, 10.0)])
def test_errors_back_off_and_log_counts_only(tmp_path, status, wait):
    S.save_config(True)
    _session(tmp_path, 1, "Leo")
    logs = []
    s = _sammler(tmp_path, Http(status), [1], log=lambda e, **kv: logs.append((e, kv)))
    assert s.step() == wait
    assert logs == [("stand", {"ok": 0, "status": status, "n": 1})]


def test_switching_off_clears_the_account_once(tmp_path):
    S.save_config(True)
    _session(tmp_path, 1, "Leo")
    http = Http()
    s = _sammler(tmp_path, http, [1])
    s.step()
    S.save_config(False)
    s.step()
    s.step()
    assert [c[2]["agenten"] == [] for c in http.calls] == [False, True]


# ----- command and daemon -------------------------------------------------------------------------
def test_command_on_status_off(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(device, "load_device", lambda: DEV)
    http, rows = Http(), [{"key": "k", "name": "Leo", "zustand": "still", "seit_s": 5.0}]
    assert S.main("on", http=http, list_fn=lambda c, n: rows, as_json=True) == 0
    d = json.loads(capsys.readouterr().out)
    assert d["on"] and d["agenten"] == [{"name": "Leo", "zustand": "still", "seit_s": 5}] and http.calls == []
    assert S.config_path().stat().st_mode & 0o777 == 0o600
    assert S.main("off", http=http, list_fn=lambda c, n: rows) == 0
    assert http.calls[0][2] == {"agenten": []} and S.load_config()["on"] is False


def test_config_writable_by_others_counts_as_off():
    S.save_config(True)
    os.chmod(S.config_path(), 0o666)
    assert S.load_config()["on"] is False


def test_daemon_starts_the_thread(monkeypatch):
    started = []
    monkeypatch.setattr(caretaker.vchatpoll, "start_thread", lambda: None)
    monkeypatch.setattr(caretaker.vstand, "start_thread", started.append)
    caretaker.Caretaker(chatsuche_poll=True).run(should_stop=lambda: True)
    assert started == [caretaker.log]
