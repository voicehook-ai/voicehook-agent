"""The invite link must not stay in the process list (Bruno 23.12.)."""
from __future__ import annotations

import io
import os
import subprocess
import sys
from pathlib import Path

import pytest

from voicehook_agent import invitelink as link

URL = "https://voicehook.ai/r/blau-tiger-wald-AB12?invite=geheim"
SRC = str(Path(__file__).resolve().parents[1] / "src")


def test_resolve_order_and_no_inheritance():
    env = {link.ENV: URL}
    assert link.resolve("-", env=env) == URL and link.ENV not in env
    assert link.resolve(None, env={link.ENV: URL}) == URL
    assert link.resolve("-", env={}, stdin=io.StringIO(URL + "\nrest\n")) == URL
    assert link.resolve(None, env={}) == ""                      # never waits on stdin unasked
    env = {link.ENV: "old"}
    assert link.resolve("slug", env=env) == "slug" and env == {}   # the argument wins, nothing left behind


def test_only_a_link_with_an_invite_is_moved():
    assert link.hidden_argv(["py", "cli", "join", URL, "--name", "x"], URL) == ["py", "cli", "join", "-", "--name", "x"]
    assert link.hidden_argv(["py", "join", "blau-tiger"], "blau-tiger") is None
    assert link.hidden_argv(["py", "join", "-"], "-") is None and link.hidden_argv(["py", "join"], None) is None


def test_failed_exec_goes_on(monkeypatch):
    monkeypatch.setattr(sys, "orig_argv", ["py", "join", URL])

    def no(*_a):
        raise OSError("no")
    assert link.hide(URL, execve=no) is None


@pytest.mark.skipif(not Path("/proc/self/cmdline").exists(), reason="needs /proc")
def test_real_process_hides_the_link_keeps_pid_and_stdin():
    code = (f"import os, sys; sys.path.insert(0, {SRC!r})\n"
            "from voicehook_agent import invitelink as l\n"
            "l.hide(sys.argv[1]); u = l.resolve(sys.argv[1]); print(u, l.ENV in os.environ, flush=True)\n"
            "print(sys.stdin.readline().strip(), flush=True); sys.stdin.readline()")
    p = subprocess.Popen([sys.executable, "-c", code, URL], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
                         env={k: v for k, v in os.environ.items() if k != link.ENV})
    try:
        assert p.stdout.readline().split() == [URL, "False"]
        assert "invite=" not in Path(f"/proc/{p.pid}/cmdline").read_text()      # same pid, link gone
        p.stdin.write("hallo\n")
        p.stdin.flush()
        assert p.stdout.readline().strip() == "hallo"
    finally:
        p.kill()
        p.wait()


@pytest.mark.skipif(not Path("/proc/self/environ").exists(), reason="needs /proc")
def test_watcher_finds_a_real_join_after_it_removed_the_variable():
    """Review Ines #250: /proc/<pid>/environ keeps the block of the start, whatever the process removes later."""
    from voicehook_agent import watchjoin
    code = (f"import os, sys; sys.path.insert(0, {SRC!r})\n"
            "from voicehook_agent import invitelink as l\n"
            "l.resolve('-'); print(l.ENV in os.environ, flush=True); sys.stdin.readline()")
    p = subprocess.Popen([sys.executable, "-c", code, "voicehook-agent", "join", "-"], stdin=subprocess.PIPE,
                         stdout=subprocess.PIPE, text=True,
                         env={**os.environ, link.ENV: URL, "CLAUDE_CODE_SESSION_ID": "echte-sitzung"})
    try:
        assert p.stdout.readline().strip() == "False"
        assert "echte-sitzung" in watchjoin.room_joins({"room": "blau-tiger-wald-AB12"})[0]
        assert "echte-sitzung" not in watchjoin.room_joins({"room": "blau-tiger-wald-AB13"})[0]
    finally:
        p.kill()
        p.wait()
