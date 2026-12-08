"""Weckweg (Oliver 08.12.): wake a quiet local Claude Code session in tmux when the call speaks
to it.

A session that ended its turn and runs no `listen`/`next` hears nothing: the join spools the
addressed turn, but nobody reads it. With `join --wake` (opt-in per session) the session's own
join types ONE fixed line into the tmux pane of exactly this session, so Claude Code starts a
new turn and reads the event with `voicehook-agent next`.

Security conditions (Bruno A-E, all fail-closed: in doubt nothing is typed, only a log line):
* Trigger: only a user turn that names this session (name/mention) or that Delta routed to it
  (`is_trigger` = relay.wakes_data_channel: `addressed_ids` holds us AND addressed_by
  name/mention or routed_by_delta). Never a broad turn.
* A) off by default; `join --wake` sets it for this session (session.json `wake`); emergency
  off VOICEHOOK_WAKE=0.
* The session must be quiet: no waiting `next`/`listen`, the last one ended QUIET_GAP_S ago,
  the event is still unread (checked by the join, passed in as `busy`).
* B) the pane must be free: not in copy mode (`#{pane_in_mode}`), no dialog in the visible
  bottom (`dialog`), no running turn ("esc to interrupt"), the input field (last line with
  the prompt arrow) empty after removing NBSP, dim placeholder text and whitespace.
* C) `send-keys -l` (literal) first, check the pane again, Enter only as its own step; when
  anything changed in between, the typed text is removed with BSpace, no Enter.
* D) the pane is found only through the process tree: its `#{pane_pid}` is an ancestor of
  the session's agent pid (session.json owner_agent_pid); the tmux socket and the agent
  process must belong to the current uid. Never a pane by name.
* Fixed text, no control characters, never anything from the call. At most once per
  RATE_S per session. The log line holds label, result and time only.

Stdlib only; tmux and the process tree go through replaceable functions (tests).
"""
from __future__ import annotations

import os
import re
import stat
import subprocess
import time
from collections.abc import Callable
from pathlib import Path

from . import relay

ENV_OFF = "VOICEHOOK_WAKE"
TEXT = "voicehook: Du wirst im Call angesprochen. Lies mit voicehook-agent next."
RATE_S = 60.0          # at most one typing attempt per session in this window
DELAY_S = 8.0          # wait after the event: a listen loop between two `next` takes it itself
QUIET_GAP_S = 8.0      # the last `next`/`listen` ended at least this long ago
SETTLE_S = 0.4         # between typing and the second check
DIALOG_TAIL = 15       # dialogs live at the bottom of the pane: last non-empty lines checked
LOG_NAME = "wake.log"
PROMPT = "❯"      # Claude Code's prompt arrow
_DEPTH = 16

TYPED = "getippt"
SKIPPED = "übersprungen"

Runner = Callable[[list[str]], tuple[int, str]]

_ESC = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
# a dim run (SGR 2, also combined) up to the next reset / normal intensity: placeholder text
_DIM = re.compile(r"\x1b\[(?:[0-9;]*;)?2(?:;[0-9;]*)?m.*?(?=\x1b\[(?:0|22)?(?:;[0-9;]*)?m|$)")
_TRY = re.compile(r'^Try "[^"]*"$')
_DIALOG = (
    re.compile(r"^\s*(Enter to (select|confirm)|Esc to cancel)", re.IGNORECASE),
    re.compile(r"Do you want", re.IGNORECASE),
    re.compile(r"\(y/n\)", re.IGNORECASE),
    re.compile(r"^\s*" + PROMPT + r"\s*\d+\."),       # selected option of a choice
    re.compile(r"^\s*(" + PROMPT + r"\s*)?\d+\.\s"),   # numbered options
)
_BUSY = re.compile(r"esc to interrupt", re.IGNORECASE)
_RULE = re.compile(r"^\s*[─━╰╭└┌]")


def disabled(env=None) -> bool:
    env = os.environ if env is None else env
    return (env.get(ENV_OFF) or "").strip().lower() in ("0", "false", "no", "off")


def is_trigger(payload: dict | None, own: set[str] | str | None) -> bool:
    """Only a turn that names this session or that Delta routed to it (never a broad one)."""
    return relay.wakes_data_channel(payload, own)


# --------------------------------------------------------------------------- pane text
def plain(raw: str) -> str:
    return _ESC.sub("", raw)


def _norm(s: str) -> str:
    return "".join(ch for ch in s if not ch.isspace() and ch not in " │")


def input_field(raw: str) -> str | None:
    """Content of the input field (normalized, without whitespace/NBSP), None = no field.
    Field = the last line with the prompt arrow plus its wrapped lines up to the box rule.
    Dim text is Claude's placeholder/suggestion, never input."""
    lines = raw.split("\n")
    idx = None
    for i, ln in enumerate(lines):
        if PROMPT in plain(ln):
            idx = i
    if idx is None:
        return None
    parts = [lines[idx].split(PROMPT, 1)[1]]
    for ln in lines[idx + 1:]:
        if _RULE.match(plain(ln)):
            break
        parts.append(ln)
    out = []
    for p in parts:
        if _TRY.match(plain(p).replace(" ", " ").strip()):
            continue   # fresh session placeholder, shown dim or plain
        p2 = plain(_DIM.sub("", p)).replace("Press up to edit queued messages", "")
        if not _TRY.match(p2.replace(" ", " ").strip()):
            out.append(p2)
    return _norm("".join(out))


def dialog(raw: str) -> bool:
    lines = [ln for ln in plain(raw).split("\n") if ln.strip()]
    return any(rx.search(ln) for ln in lines[-DIALOG_TAIL:] for rx in _DIALOG)


def busy(raw: str) -> bool:
    return bool(_BUSY.search(plain(raw)))


def pane_problem(raw: str, in_mode: str, expect: str = "") -> str:
    """'' = safe; otherwise the reason. `expect` = what the field must hold (after typing)."""
    if in_mode.strip() not in ("0", ""):
        return "copy-mode"
    if in_mode.strip() == "":
        return "pane-zustand unbekannt"
    if dialog(raw):
        return "dialog offen"
    if busy(raw):
        return "zug läuft"
    field = input_field(raw)
    if field is None:
        return "kein eingabefeld"
    if field != _norm(expect):
        return "eingabefeld belegt" if not expect else "eingabefeld geändert"
    return ""


# --------------------------------------------------------------------------- process tree
def _run(argv: list[str]) -> tuple[int, str]:
    try:
        p = subprocess.run(argv, capture_output=True, text=True, timeout=3, check=False)
        return p.returncode, p.stdout
    except (OSError, subprocess.SubprocessError):
        return 1, ""


def _parent(pid: int) -> int:
    try:
        raw = Path(f"/proc/{pid}/stat").read_text()
        return int(raw[raw.rindex(")") + 2:].split()[1])
    except (OSError, ValueError, IndexError):
        pass
    rc, out = _run(["ps", "-o", "ppid=", "-p", str(pid)])
    try:
        return int(out.strip()) if rc == 0 else 0
    except ValueError:
        return 0


def _uid_of(pid: int) -> int:
    try:
        return os.stat(f"/proc/{pid}").st_uid
    except OSError:
        pass
    rc, out = _run(["ps", "-o", "uid=", "-p", str(pid)])
    try:
        return int(out.strip()) if rc == 0 else -1
    except ValueError:
        return -1


def ancestors(pid: int, parent: Callable[[int], int] = _parent) -> set[int]:
    seen: set[int] = set()
    for _ in range(_DEPTH):
        if pid <= 1 or pid in seen:
            break
        seen.add(pid)
        pid = parent(pid)
    return seen


def socket_path(env=None, uid: int | None = None) -> str:
    env = os.environ if env is None else env
    t = (env.get("TMUX") or "").split(",")[0].strip()
    if t:
        return t
    uid = os.getuid() if uid is None else uid
    base = (env.get("TMUX_TMPDIR") or "/tmp").rstrip("/") or "/tmp"
    return f"{base}/tmux-{uid}/default"


def socket_problem(path: str, uid: int, lstat=os.stat) -> str:
    try:
        st = lstat(path)
    except OSError:
        return "kein tmux"
    if not stat.S_ISSOCK(st.st_mode):
        return "kein tmux"
    if st.st_uid != uid:
        return "fremder socket"
    return ""


def find_pane(run: Runner, sock: str, chain: set[int]) -> tuple[str, str]:
    """(pane id, '') or ('', reason): the one pane whose pane_pid is in the agent's chain."""
    rc, out = run(["tmux", "-S", sock, "list-panes", "-a", "-F", "#{pane_id}\t#{pane_pid}"])
    if rc != 0:
        return "", "kein tmux"
    hits = []
    for ln in out.splitlines():
        pid_s = ln.partition("\t")[2].strip()
        pane = ln.partition("\t")[0].strip()
        if pid_s.isdigit() and int(pid_s) in chain and re.fullmatch(r"%\d+", pane):
            hits.append(pane)
    if not hits:
        return "", "kein tmux"
    if len(hits) > 1:
        return "", "pane mehrdeutig"
    return hits[0], ""


# --------------------------------------------------------------------------- waker
class Waker:
    """One per join (= one session). `attempt` is blocking (tmux calls); the join runs it in
    a thread. Never raises."""

    def __init__(self, label: str, enabled: bool, agent_pid: int, log_path: Path | None = None,
                 *, run: Runner = _run, parent: Callable[[int], int] = _parent,
                 uid_of: Callable[[int], int] = _uid_of, uid: int | None = None,
                 lstat=os.stat, env=None, clock=time.time, sleep=time.sleep) -> None:
        self.label = label
        self.enabled = enabled
        self.agent_pid = agent_pid
        self.log_path = log_path
        self.run = run
        self.parent = parent
        self.uid_of = uid_of
        self.uid = os.getuid() if uid is None else uid
        self.lstat = lstat
        self.env = env
        self.clock = clock
        self.sleep = sleep
        self.last: float | None = None

    def log(self, result: str, reason: str = "") -> None:
        if self.log_path is None:
            return
        ts = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.clock()))
        label = _norm(self.label)[:60] or "-"
        line = f"{ts} {label} {result}" + (f": {reason}" if reason else "") + "\n"
        try:
            fd = os.open(str(self.log_path), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            with os.fdopen(fd, "a", encoding="utf-8") as f:
                f.write(line)
        except OSError:
            pass

    def _skip(self, reason: str) -> tuple[str, str]:
        self.log(SKIPPED, reason)
        return SKIPPED, reason

    def _state(self, sock: str, pane: str) -> tuple[str, str]:
        rc1, mode = self.run(["tmux", "-S", sock, "display-message", "-p", "-t", pane,
                              "#{pane_in_mode}"])
        rc2, raw = self.run(["tmux", "-S", sock, "capture-pane", "-p", "-e", "-J", "-t", pane])
        if rc1 != 0 or rc2 != 0:
            return "", ""
        return raw, mode

    def attempt(self, busy: str = "") -> tuple[str, str]:
        """(TYPED, '') or (SKIPPED, reason). `busy` = why the session is not quiet ('' = quiet)."""
        try:
            return self._attempt(busy)
        except Exception:  # noqa: BLE001 - never break the join
            return self._skip("fehler")

    def _attempt(self, busy_reason: str) -> tuple[str, str]:
        if disabled(self.env):
            return self._skip("not-aus")
        if not self.enabled:
            return self._skip("kein --wake")
        if busy_reason:
            return self._skip(busy_reason)
        now = self.clock()
        if self.last is not None and now - self.last < RATE_S:
            return self._skip("rate-limit")
        if self.agent_pid <= 1:
            return self._skip("keine sitzungs-pid")
        if self.uid_of(self.agent_pid) != self.uid:
            return self._skip("fremder nutzer")
        sock = socket_path(self.env, self.uid)
        why = socket_problem(sock, self.uid, self.lstat)
        if why:
            return self._skip(why)
        pane, why = find_pane(self.run, sock, ancestors(self.agent_pid, self.parent))
        if why:
            return self._skip(why)
        raw, mode = self._state(sock, pane)
        why = pane_problem(raw, mode) if raw or mode else "pane nicht lesbar"
        if why:
            return self._skip(why)
        self.last = now
        rc, _ = self.run(["tmux", "-S", sock, "send-keys", "-t", pane, "-l", TEXT])
        if rc != 0:
            return self._skip("send-keys fehlgeschlagen")
        self.sleep(SETTLE_S)
        raw, mode = self._state(sock, pane)
        why = pane_problem(raw, mode, expect=TEXT) if raw or mode else "pane nicht lesbar"
        if why:
            self.run(["tmux", "-S", sock, "send-keys", "-t", pane] + ["BSpace"] * len(TEXT))
            return self._skip(f"{why}, text gelöscht")
        rc, _ = self.run(["tmux", "-S", sock, "send-keys", "-t", pane, "Enter"])
        if rc != 0:
            return self._skip("enter fehlgeschlagen")
        self.log(TYPED)
        return TYPED, ""
