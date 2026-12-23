"""`call-me` without a call: one command does everything (Oliver 23.12.: "the tool does everything right by itself and
the agents do not have to think about anything").

    voicehook-agent call-me --reason decision

The server creates the call and phones the human (POST /api/agent/call_me, account key). On pickup this command starts
the join in the background, waits until it is in the call and then listens: it ends with the first thing the human says.
The agent passes no room, copies no link, names nothing. Name and model come from the session itself.

* The join gets the calling agent session as owner: it leaves the call when that session ends.
* An answer lost on the way (timeout, cut connection) is asked for once more. The server does not ring twice, it returns
  the running call.
* Never printed: key, phone number, invite link (except when the join did not come up, then it is the way out)."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

from . import activity as vact
from . import agentkey as vagentkey
from . import invitelink as vlink
from . import multisession as vmulti
from . import session as vsession

JOIN_UP_S = 25.0        # the join must be in the call by then
TAIL_BYTES = 256 * 1024
UNKNOWN_MODEL = "unbekannt"
_BOOT = "import sys; sys.path.insert(0, sys.argv.pop(1)); from voicehook_agent.cli import main; main(sys.argv[1:])"


def _transcript() -> Path | None:
    sid = vmulti.own_session_id()
    if not sid or "/" in sid:
        return None
    root = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude") / "projects"
    try:
        return next(iter(root.glob(f"*/{sid}.jsonl")), None)
    except (OSError, ValueError):
        return None


def own_name() -> str:
    """The session's name as everywhere else (VOICEHOOK_SESSION_LABEL, /rename title, folder)."""
    path = _transcript()
    name = vmulti.session_label({"session_id": vmulti.own_session_id(), "cwd": os.getcwd(),
                                 "transcript_path": str(path) if path else None})
    return name if name and name != "Session" else "Agent"


def own_model() -> str:
    """Model of the session's last answer (Claude Code transcript), else 'unbekannt'."""
    path = _transcript()
    if path is None:
        return UNKNOWN_MODEL
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            f.seek(max(0, f.tell() - TAIL_BYTES))
            lines = f.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return UNKNOWN_MODEL
    for line in reversed(lines):
        try:
            row = json.loads(line)
            model = row["message"]["model"] if row.get("type") == "assistant" else None
        except (ValueError, KeyError, TypeError, AttributeError):
            continue
        if isinstance(model, str) and model and not model.startswith("<"):
            return model
    return UNKNOWN_MODEL


def join_argv(name: str, model: str, owner_pid: int) -> list[str]:
    args = ["join", "-", "--name", name, "--model", model, "--json", "--keep-alive"]
    if owner_pid > 1:   # without a known owner the idle timeout of join stays on: never a join nobody ends
        args += ["--idle-timeout", "0", "--owner-pid", str(owner_pid)]
    return [sys.executable, "-I", "-c", _BOOT, str(Path(__file__).resolve().parents[1]), *args]


def owner_pid() -> int:
    from . import board
    return int(board.agent_pid() or 0)


def start_join(url: str, room: str, name: str, model: str, *, popen=subprocess.Popen, clock=time.monotonic,
               sleep=time.sleep) -> bool:
    """Start the join in the background and wait until it answers. False: it ended or did not come up."""
    vact._private_dir(vact.state_root())
    fd = os.open(vact.state_root() / "call-me-join.log", os.O_WRONLY | os.O_CREAT | os.O_TRUNC
                 | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        p = popen(join_argv(name, model, owner_pid()), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                  stderr=fd, start_new_session=True, close_fds=True, env={**os.environ, vlink.ENV: url})
    finally:
        os.close(fd)
    end = clock() + JOIN_UP_S
    while clock() < end:
        if any(d.parent.name == room for d in vsession.live_sessions()):
            return True
        if p.poll() is not None:
            return False
        sleep(0.2)
    p.terminate()   # too late: never a second join next to the one the agent now starts by hand
    return False


def in_call(body: dict) -> bool:
    """Picked up now, or the earlier call of this account still runs without an agent (then with its link)."""
    return bool(body.get("operator_invite_url") and body.get("room")) and (
        body.get("status") == "answered" or (body.get("status") == "refused" and "running" in body))


def run(req: dict, *, key: str, post, listen, emit, name: str | None = None, model: str | None = None,
        start=start_join) -> int:
    """Exit 0 = in the call and the human said something, 1 = not reached or refused, 3 = call ended."""
    body, code = post(req)
    if body is None:   # answer lost: ask once more, the server returns the running call instead of ringing again
        body, code = post(req)
    if body is None:
        emit({"ok": False, "type": "error", "error": "network"})
        return 1
    if code >= 400:
        detail = vagentkey.redact(str(body.get("detail") or ""), key)
        emit({"ok": False, "type": "error", "status": code, "detail": detail})
        return 1
    if not in_call(body):
        hide = ("operator_invite_url", "next_action")
        emit({"ok": False, "type": "call_me", **{k: v for k, v in body.items() if k not in hide}})
        return 1
    room, url = str(body["room"]), str(body["operator_invite_url"])
    if not start(url, room, name or own_name(), model or own_model()):
        emit({"ok": False, "type": "call_me", "status": "answered", "room": room, "error": "join_failed",
              "operator_invite_url": url,
              "hint": "They are on the phone, the automatic join did not come up. Join by hand now: "
                      "voicehook-agent join '<operator_invite_url>' --name <Name> --model <Model>"})
        return 1
    emit({"ok": True, "type": "call_me", "status": "answered", "room": room, "joined": True,
          "next": "You are in the call. Their words follow as the next line. Answer with `voicehook-agent say "
                  "\"...\"`, then keep listening with `voicehook-agent listen`."})
    return listen(room)
