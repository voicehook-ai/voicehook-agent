"""`call-me` without a call: one command phones, joins on pickup and listens (Oliver 23.12.)."""
from __future__ import annotations

import json
import sys

import pytest

cli = pytest.importorskip("voicehook_agent.cli", reason="livekit/httpx not installed in this environment")
from voicehook_agent import callin, multisession

KEY = "vhak_" + "c" * 3 + "-callin"
URL = "https://voicehook.ai/r/blau-tiger-wald-AB12?invite=x"
ROOM = "blau-tiger-wald-AB12"
OK = {"status": "answered", "answered": True, "room": ROOM, "operator_invite_url": URL, "next_action": "join"}
RUNNING = {"status": "refused", "why": "cooldown", "running": True, "room": ROOM, "operator_invite_url": URL}


class _Resp:
    def __init__(self, code, body):
        self.status_code, self._body = code, body

    def json(self):
        if self._body is None:
            raise ValueError("cut")
        return self._body


@pytest.fixture
def world(monkeypatch):
    w = type("W", (), {})()
    w.posts, w.joins, w.listened, w.up, w.answers = [], [], [], True, [_Resp(200, OK)]

    def post(url, json=None, headers=None, timeout=None):
        w.posts.append((url, json, headers))
        a = w.answers.pop(0)
        if isinstance(a, Exception):
            raise a
        return a

    def start(url, room, name, model):
        w.joins.append((url, room, name, model))
        return w.up

    def listen(args):
        w.listened.append(args.session)
        cli._print_json({"ok": True, "type": "user", "text": "Ja, mach das."})
        return 0
    monkeypatch.setattr(cli.httpx, "post", post)
    monkeypatch.setattr(callin.run, "__kwdefaults__", {**callin.run.__kwdefaults__, "start": start})
    monkeypatch.setattr(cli, "_run_listen", listen)
    monkeypatch.setattr(cli.vsession, "live_sessions", list)
    monkeypatch.setattr(callin, "own_name", lambda: "Cara")
    monkeypatch.setattr(callin, "own_model", lambda: "opus-x")
    for k in ("VOICEHOOK_API_BASE", "VOICEHOOK_AGENT_KEY_HOST"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("VOICEHOOK_AGENT_KEY", KEY)
    return w


def _run(argv, capsys):
    with pytest.raises(SystemExit) as e:
        cli.main(argv)
    out = capsys.readouterr().out
    return e.value.code, [json.loads(x) for x in out.strip().splitlines()], out


def test_one_command_is_enough(world, capsys):
    rc, lines, raw = _run(["call-me", "--reason", "decision"], capsys)
    assert rc == 0 and world.joins == [(URL, ROOM, "Cara", "opus-x")] and world.listened == [ROOM]
    assert lines[0]["joined"] is True and lines[-1]["text"] == "Ja, mach das."
    url, body, headers = world.posts[0]
    assert url == "https://voicehook.ai/api/agent/call_me" and body == {"reason": "decision"}
    assert headers["authorization"] == f"Bearer {KEY}"
    assert KEY not in raw and "invite=" not in raw   # nothing to copy, nothing secret


@pytest.mark.parametrize("lost", ["timeout", "cut"])
def test_lost_answer_is_asked_for_once_more(world, capsys, lost):
    world.answers = [cli.httpx.ReadTimeout("x") if lost == "timeout" else _Resp(200, None), _Resp(200, RUNNING)]
    rc, lines, _ = _run(["call-me", "--reason", "done"], capsys)
    assert rc == 0 and len(world.posts) == 2 and lines[0]["joined"] and world.joins[0][1] == ROOM
    world.answers = [cli.httpx.ReadTimeout("x"), cli.httpx.ReadTimeout("x")]
    rc, lines, _ = _run(["call-me", "--reason", "done"], capsys)
    assert rc == 1 and lines == [{"ok": False, "type": "error", "error": "network"}] and len(world.posts) == 4


@pytest.mark.parametrize("body", [
    {"status": "refused", "why": "quiet_hours"}, {"status": "no_answer", "room": ROOM, "operator_invite_url": URL},
    {"status": "refused", "why": "cooldown", "room": ROOM, "operator_invite_url": URL}])   # no running call
def test_not_reached_never_joins(world, capsys, body):
    world.answers = [_Resp(200, body)]
    rc, lines, raw = _run(["call-me", "--reason", "done"], capsys)
    assert rc == 1 and world.joins == [] and lines[0]["status"] == body["status"] and "invite=" not in raw


def test_http_error_and_failed_join(world, capsys):
    world.answers = [_Resp(404, {"detail": f"no {KEY}"})]
    rc, lines, raw = _run(["call-me", "--reason", "done"], capsys)
    assert rc == 1 and lines[0]["status"] == 404 and KEY not in raw
    world.answers, world.up = [_Resp(200, OK)], False
    rc, lines, _ = _run(["call-me", "--reason", "done"], capsys)
    assert rc == 1 and lines[0]["error"] == "join_failed" and lines[0]["operator_invite_url"] == URL
    assert world.listened == []


def test_running_join_or_no_key_keeps_the_old_way(world, capsys, monkeypatch):
    old = []
    monkeypatch.setattr(cli, "_run_client", lambda a: old.append(a.cmd) or 0)
    monkeypatch.setattr(cli.vsession, "split_owned", lambda live: (["d"], []))
    assert _run_code(["call-me", "--reason", "done"]) == 0
    monkeypatch.setattr(cli.vsession, "split_owned", lambda live: ([], ["foreign"]))   # another session's join
    assert _run_code(["call-me", "--reason", "done"]) == 0 and len(old) == 1 and len(world.joins) == 1
    monkeypatch.setattr(cli.vagentkey, "get", lambda: None)
    assert _run_code(["call-me", "--reason", "done"]) == 0 and old == ["call-me", "call-me"]


def _run_code(argv):
    with pytest.raises(SystemExit) as e:
        cli.main(argv)
    return e.value.code


def test_name_and_model_come_from_the_session(tmp_path, monkeypatch):
    d = tmp_path / "projects" / "-home-x"
    d.mkdir(parents=True)
    (d / "sid-1.jsonl").write_text("\n".join([
        json.dumps({"type": "custom-title", "customTitle": "Cara", "sessionId": "sid-1"}),
        json.dumps({"type": "assistant", "message": {"model": "claude-a"}}),
        json.dumps({"type": "assistant", "message": {"model": "claude-b"}}),
        json.dumps({"type": "assistant", "message": {"model": "<synthetic>"}}), "{cut"]))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    monkeypatch.setattr(multisession, "own_session_id", lambda: "sid-1")
    monkeypatch.delenv("VOICEHOOK_SESSION_LABEL", raising=False)
    assert callin.own_name() == "Cara" and callin.own_model() == "claude-b"
    monkeypatch.setattr(multisession, "own_session_id", lambda: "")
    assert callin.own_model() == callin.UNKNOWN_MODEL


def test_join_argv_has_an_end():
    known, unknown = callin.join_argv("Cara", "m", 4711), callin.join_argv("Cara", "m", 0)
    assert known[0] == sys.executable and known[-4:] == ["--idle-timeout", "0", "--owner-pid", "4711"]
    assert "--idle-timeout" not in unknown and "--owner-pid" not in unknown


def test_start_join_waits_for_the_socket_and_notices_a_dead_join(tmp_path, monkeypatch):
    room = tmp_path / ROOM / "cara"
    live = iter([[], [], [room]])
    monkeypatch.setattr(callin.vsession, "live_sessions", lambda: next(live))
    alive = type("P", (), {"poll": lambda self: None})
    seen = []
    assert callin.start_join(URL, ROOM, "Cara", "m", popen=lambda *a, **k: seen.append((a, k)) or alive(),
                             sleep=lambda s: None) is True
    assert "invite=" not in str(seen[0][0]) and seen[0][1]["env"]["VOICEHOOK_INVITE_URL"] == URL
    monkeypatch.setattr(callin.vsession, "live_sessions", list)
    dead = type("P", (), {"poll": lambda self: 1})
    assert callin.start_join(URL, ROOM, "Cara", "m", popen=lambda *a, **k: dead(), sleep=lambda s: None) is False
    killed = []
    slow = type("P", (), {"poll": lambda self: None, "terminate": lambda self: killed.append(1)})
    ticks = iter(range(0, 1000, 10))
    assert callin.start_join(URL, ROOM, "Cara", "m", popen=lambda *a, **k: slow(), sleep=lambda s: None,
                             clock=lambda: next(ticks)) is False and killed == [1]
