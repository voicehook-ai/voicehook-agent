"""Weckweg (wake.py, `join --wake`): tmux and the process tree are fakes; nothing real is typed.

Bruno's conditions A-E: every refusal types nothing (no send-keys at all), success is
`send-keys -l <text>`, a second check, then `Enter` as its own call."""
from __future__ import annotations

import asyncio
import stat
import types

import pytest
from test_session import _call, _FakeRoom, _join, fake_env  # noqa: F401  (fixture)

from voicehook_agent import cli, wake

UID = 1000
AGENT = 500          # Claude Code pid of the session
SHELL = 400          # pane shell = parent of the agent
SOCK = "/tmp/tmux-1000/default"
PANE = "%7"

IDLE = ("● Fertig.\n"
        "─────────────────────\n"
        "❯    \n"
        "─────────────────────\n"
        "  ? for shortcuts\n")


def typed_screen(text: str = wake.TEXT) -> str:
    return IDLE.replace("❯    ", "❯ " + text)


class FakeTmux:
    """tmux attrappe: screens[0] before typing, screens[1] after typing."""

    def __init__(self, screens=(IDLE, None), modes=("0", "0"), panes=None):
        self.screens = list(screens)
        self.modes = list(modes)
        self.panes = panes if panes is not None else f"%1\t99\n{PANE}\t{SHELL}\n"
        self.calls: list[list[str]] = []
        self.typed = False

    def __call__(self, argv):
        self.calls.append(argv)
        assert argv[:3] == ["tmux", "-S", SOCK]
        cmd = argv[3]
        if cmd == "list-panes":
            return 0, self.panes
        i = 1 if self.typed else 0
        if cmd == "display-message":
            return 0, self.modes[i] + "\n"
        if cmd == "capture-pane":
            scr = self.screens[i]
            return 0, typed_screen() if scr is None else scr
        if cmd == "send-keys":
            if "-l" in argv:
                self.typed = True
            return 0, ""
        raise AssertionError(argv)

    def sends(self):
        return [c[4:] for c in self.calls if c[3] == "send-keys"]


def _sock_stat(uid=UID, mode=stat.S_IFSOCK | 0o700):
    def lstat(path):
        if path != SOCK:
            raise FileNotFoundError(path)
        return types.SimpleNamespace(st_mode=mode, st_uid=uid)
    return lstat


def _waker(tmp_path, tmux, *, enabled=True, env=None, agent_uid=UID, sock_uid=UID,
           sock_mode=stat.S_IFSOCK | 0o700, clock=None):
    parents = {AGENT: SHELL, SHELL: 300, 300: 1}
    return wake.Waker("Ines", enabled, AGENT, tmp_path / wake.LOG_NAME, run=tmux,
                      parent=lambda p: parents.get(p, 0), uid_of=lambda p: agent_uid,
                      uid=UID, lstat=_sock_stat(sock_uid, sock_mode),
                      env={"TMUX": f"{SOCK},123,0"} if env is None else env,
                      clock=clock or (lambda: 1_000_000.0), sleep=lambda s: None)


def _log(tmp_path):
    return (tmp_path / wake.LOG_NAME).read_text(encoding="utf-8")


# --------------------------------------------------------------------------- success (C)
def test_success_types_literal_then_enter(tmp_path):
    t = FakeTmux()
    res = _waker(tmp_path, t).attempt()
    assert res == (wake.TYPED, "")
    assert t.sends() == [["-t", PANE, "-l", wake.TEXT], ["-t", PANE, "Enter"]]
    # second check between typing and Enter
    kinds = [c[3] for c in t.calls]
    i_type = kinds.index("send-keys")
    assert "capture-pane" in kinds[i_type + 1:-1] and "display-message" in kinds[i_type + 1:-1]
    line = _log(tmp_path)
    assert "Ines getippt" in line and wake.TEXT not in line and "Fertig" not in line


def test_text_fixed_without_control_chars():
    assert all(ch.isprintable() for ch in wake.TEXT)
    assert not any(ch.isdigit() for ch in wake.TEXT)   # a digit could pick a dialog option


# --------------------------------------------------------------------------- refusals
def _refused(tmp_path, t, reason, **kw):
    res = _waker(tmp_path, t, **kw).attempt()
    assert res == (wake.SKIPPED, reason)
    assert t.sends() == []
    assert reason in _log(tmp_path)
    return res


def test_input_field_occupied(tmp_path):
    _refused(tmp_path, FakeTmux(screens=(typed_screen("halb getippt von Oliver"), None)),
             "eingabefeld belegt")


def test_dim_placeholder_counts_as_empty():
    raw = IDLE.replace("❯    ", "❯ \x1b[2mTry \"fix the bug\"\x1b[0m")
    assert wake.input_field(raw) == ""
    raw2 = IDLE.replace("❯    ", "❯ \x1b[2mschreib die Tests\x1b[22m")
    assert wake.input_field(raw2) == ""


@pytest.mark.parametrize("screen", [
    "Welche Variante?\n❯ 1. Fast reboot\n  2. Abbrechen\nEnter to select · Esc to cancel\n",
    "Bash command\n  rm -rf build\nDo you want to proceed?\n❯ 1. Yes\n  2. No\n",
    "Weiter? (y/n)\n" + IDLE,
    "Optionen:\n  1. eins\n  2. zwei\n" + IDLE,
])
def test_open_dialog(tmp_path, screen):
    _refused(tmp_path, FakeTmux(screens=(screen, None)), "dialog offen")


def test_copy_mode(tmp_path):
    _refused(tmp_path, FakeTmux(modes=("1", "1")), "copy-mode")


def test_running_turn(tmp_path):
    screen = "✻ Arbeite… (12s · esc to interrupt)\n" + IDLE
    _refused(tmp_path, FakeTmux(screens=(screen, None)), "zug läuft")


def test_foreign_agent_user(tmp_path):
    t = FakeTmux()
    _refused(tmp_path, t, "fremder nutzer", agent_uid=0)
    assert t.calls == []


def test_foreign_socket_owner(tmp_path):
    t = FakeTmux()
    _refused(tmp_path, t, "fremder socket", sock_uid=0)
    assert t.calls == []


def test_no_tmux(tmp_path):
    t = FakeTmux()
    _refused(tmp_path, t, "kein tmux", env={"TMUX_TMPDIR": "/nirgends"})
    assert t.calls == []


def test_pane_only_by_process_tree(tmp_path):
    # panes exist, but none is an ancestor of the session's agent pid (named panes do not count)
    t = FakeTmux(panes="%1\t99\n%2\t401\n")
    _refused(tmp_path, t, "kein tmux")


def test_no_consent_without_wake_flag(tmp_path):
    t = FakeTmux()
    _refused(tmp_path, t, "kein --wake", enabled=False)
    assert t.calls == []


def test_emergency_off(tmp_path):
    t = FakeTmux()
    _refused(tmp_path, t, "not-aus", env={"TMUX": f"{SOCK},1,0", wake.ENV_OFF: "0"})
    assert t.calls == []


def test_session_not_quiet(tmp_path):
    t = FakeTmux()
    w = _waker(tmp_path, t)
    assert w.attempt("listen läuft") == (wake.SKIPPED, "listen läuft")
    assert t.calls == []


def test_rate_limit(tmp_path):
    now = [1_000_000.0]
    t = FakeTmux()
    w = _waker(tmp_path, t, clock=lambda: now[0])
    assert w.attempt()[0] == wake.TYPED
    t.typed = False
    now[0] += 30
    assert w.attempt() == (wake.SKIPPED, "rate-limit")
    assert len(t.sends()) == 2
    now[0] += 31
    assert w.attempt()[0] == wake.TYPED


@pytest.mark.parametrize("after,mode", [
    (typed_screen("x" + wake.TEXT), "0"),                                  # Oliver typed too
    ("Do you want to proceed?\n❯ 1. Yes\n" + typed_screen(), "0"),   # dialog appeared
    (None, "1"),                                                            # copy mode
])
def test_state_changes_before_enter_deletes_text(tmp_path, after, mode):
    t = FakeTmux(screens=(IDLE, after), modes=("0", mode))
    res = _waker(tmp_path, t).attempt()
    assert res[0] == wake.SKIPPED and res[1].endswith("text gelöscht")
    sends = t.sends()
    assert sends[0] == ["-t", PANE, "-l", wake.TEXT]
    assert sends[1] == ["-t", PANE] + ["BSpace"] * len(wake.TEXT)
    assert len(sends) == 2 and all("Enter" not in s for s in sends)


# --------------------------------------------------------------------------- trigger
def test_trigger_only_named_or_routed():
    own = {"me"}
    assert wake.is_trigger({"addressed_ids": ["me"], "addressed_by": "name"}, own)
    assert wake.is_trigger({"addressed_ids": ["me"], "routed_by_delta": True}, own)
    assert not wake.is_trigger({"addressed_ids": ["me"], "addressed_by": "all"}, own)
    assert not wake.is_trigger({"addressed_ids": ["andere"], "addressed_by": "name"}, own)
    assert not wake.is_trigger({}, own)


# --------------------------------------------------------------------------- join wiring
def _ctl(listening=0, listen_end=None, unread=1):
    calls = []
    waker = types.SimpleNamespace(attempt=lambda busy="": calls.append(busy))
    ev = types.SimpleNamespace(unread_wake=lambda: unread)
    return types.SimpleNamespace(waker=waker, wake_task=None, leaving=False, listening=listening,
                                 listen_end=listen_end, events=ev), calls


def test_join_quiet_check():
    ctl, _ = _ctl()
    assert cli._wake_busy(ctl) == ""
    assert cli._wake_busy(_ctl(listening=1)[0]) == "listen läuft"
    assert cli._wake_busy(_ctl(unread=0)[0]) == "schon gelesen"


def test_join_schedules_one_delayed_attempt(monkeypatch):
    monkeypatch.setattr(wake, "DELAY_S", 0.0)
    ctl, calls = _ctl()

    async def go():
        cli._schedule_wake(ctl)
        cli._schedule_wake(ctl)   # coalesced
        await ctl.wake_task

    asyncio.run(go())
    assert calls == [""]


ME = "claude-x"


def _turn(text, **kw):
    return {"role": "user", "final": True, "text": text, "speaker": "Oliver", **kw}


def _e2e(monkeypatch, wake_flag):
    monkeypatch.setattr(wake, "DELAY_S", 0.0)
    monkeypatch.setattr(wake, "QUIET_GAP_S", 0.0)
    made, tries = [], []

    class Rec:
        def __init__(self, label, enabled, agent_pid, log_path):
            made.append((enabled, log_path.name))

        def attempt(self, busy=""):
            tries.append(busy)

    monkeypatch.setattr(wake, "Waker", Rec)

    async def run():
        join = asyncio.create_task(_join(identity=ME, idle_timeout=0, wake=wake_flag))
        await _call({"cmd": "say", "text": "Hallo"})              # arms the spool
        room = _FakeRoom.instances[0]
        room.emit("transcript", _turn("Wie weit seid ihr?", addressed_by="all",
                                      addressed_ids=[ME, "other"]))
        await asyncio.sleep(0.05)
        room.emit("transcript", _turn("Claude, Stand?", addressed_by="name", addressed_ids=[ME]))
        await asyncio.sleep(0.1)
        await _call({"cmd": "leave"})
        await asyncio.wait_for(join, 10)

    asyncio.run(run())
    return made, tries


@pytest.mark.usefixtures("fake_env")
def test_join_with_wake_tries_only_on_named_turn(monkeypatch):
    made, tries = _e2e(monkeypatch, True)
    assert made == [(True, wake.LOG_NAME)]
    assert tries == [""]          # one attempt (named turn), quiet, the broad turn did not trigger


@pytest.mark.usefixtures("fake_env")
def test_join_without_wake_never_tries(monkeypatch):
    made, tries = _e2e(monkeypatch, False)
    assert made == [] and tries == []
