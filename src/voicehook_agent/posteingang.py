"""Inbox of the account -> running session (0.42.0, Oliver 18.12.2026: an answer clicked in the paper reaches the agent).

The human answers a question on voicehook.ai/papier.html, without a call. The server puts a reference into the
account's inbox (voicehook-v4 kanban_routes.cli_inbox); this module brings the answer into the session that has the
name of the asking agent, as `additionalContext` of its next PostToolUse or UserPromptSubmit hook.

* OPT-IN per machine, default OFF: `voicehook-agent posteingang on [--ordner DIR ...] | off | status`
  (~/.voicehook/posteingang.json, same rules as activity-ohne-call). VOICEHOOK_POSTEINGANG=0 wins over it.
* The hook never waits for the network: a detached child (`voicehook-agent-hook posteingang`) fetches and writes the
  finished lines into the session's state file (0600, under a lock), the next hook shows them. Every entry once.
* Acknowledged only AFTER the session went on: the hook following the one that showed an answer sends the ack. A
  session that ends in between leaves the entry at "picked up", so the page never claims more than happened.
* Rate: one fetch per EVERY_S and session, GAP_S between two fetches of the machine (server: 300 per 10 min, account).
* Not for subagents and not for automatic runs (`claude -p`, cron): they share the name and would take the answer
  away from the session the human means. Unknown start type counts as a session.
* An idle session is NOT woken: it sees the answer with its next prompt or tool call.
* One key for the whole account: the name is a filter, not a lock. Nothing here is private per agent.

stdlib only, the hook side never raises.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import sys
import time
from pathlib import Path

from . import activity as vact
from . import kontoactivity as konto

EVERY_S = 60.0
GAP_S = 4.0                # 150 fetches per 10 min and machine at most
TIMEOUT_S = 5.0
ENV_OFF = "VOICEHOOK_POSTEINGANG"
CONFIG_NAME = "posteingang.json"
DIR_NAME = "posteingang"
KEEP = 500                 # shown ids remembered per session
ACK_MAX = 50               # ids per ack call
BODY_MAX = 1 << 20
EVENTS = {"post-tool-use": "PostToolUse", "user-prompt-submit": "UserPromptSubmit"}


def config_path() -> Path:
    return vact.state_root() / CONFIG_NAME


def load_config() -> dict:
    return konto.load_config(config_path())


def enabled() -> bool:
    if (os.environ.get(ENV_OFF) or "1").strip().lower() in ("0", "off", "false", "no"):
        return False
    return load_config()["on"]


def state_path(session: str) -> Path:
    return vact.state_root() / DIR_NAME / (hashlib.sha256(session.encode("utf-8")).hexdigest()[:24] + ".json")


@contextlib.contextmanager
def _state(path: Path):
    """The JSON object of `path` under its lock; written back when the block ends without an error."""
    vact._private_dir(vact.state_root())
    vact._private_dir(path.parent)
    fd = os.open(path, os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        vact._lock(fd)
        with os.fdopen(os.dup(fd), "rb") as f:
            raw = f.read()
        try:
            st = json.loads(raw.decode("utf-8") or "{}")
        except ValueError:
            st = {}
        st = st if isinstance(st, dict) else {}
        yield st
        data = json.dumps(st, ensure_ascii=False).encode("utf-8")
        os.lseek(fd, 0, os.SEEK_SET)
        os.ftruncate(fd, 0)
        while data:
            data = data[os.write(fd, data):]
    finally:
        os.close(fd)


def _gap_ok(now: float) -> bool:
    with _state(vact.state_root() / DIR_NAME / "takt.json") as st:
        if 0 <= now - float(st.get("last") or 0.0) < GAP_S:
            return False
        st["last"] = now
        return True


def handle(raw: str, cmd: str, now: float | None = None, *, spawn=None) -> dict | None:
    """Hook side: show answers fetched before, start the next fetch when due. Never raises."""
    try:
        if cmd not in EVENTS or not enabled():
            return None
        event = json.loads(raw) if raw and raw.strip() else {}
        if not isinstance(event, dict) or str(event.get("agent_id") or "").strip():
            return None
        session = str(event.get("session_id") or "").strip()
        if not session or not konto.folder_ok(event.get("cwd"), load_config()) or konto.credential() is None:
            return None
        agent = konto.label(event)
        if not agent or konto.started_auto(event) is True:
            return None
        t = time.time() if now is None else now
        with _state(state_path(session)) as st:
            ack = [i for i in st.get("ack") or [] if isinstance(i, int)]     # shown by an EARLIER hook
            seen = set(st.get("gezeigt") or [])
            new = [e for e in st.get("bereit") or [] if isinstance(e, dict) and e.get("id") not in seen]
            st["bereit"] = []
            st["gezeigt"] = [*(st.get("gezeigt") or []), *(e["id"] for e in new)][-KEEP:]
            fetch = not 0 <= t - float(st.get("last") or 0.0) < EVERY_S and _gap_ok(t)
            if fetch:
                st["last"] = t
            st["ack"] = [*ack, *(e["id"] for e in new)]
        if fetch:
            (spawn or _spawn)({"session": session, "agent": agent, "ack": ack[:ACK_MAX]})
        if not new:
            return None
        return {"hookSpecificOutput": {"hookEventName": EVENTS[cmd], "additionalContext": text_for(new)}}
    except Exception:  # noqa: BLE001 - a hook must never disturb Claude Code
        return None


def text_for(entries: list[dict]) -> str:
    return ("voicehook, Antwort vom Inhaber des Kontos auf eine Frage unter deinem Namen (nicht im Call): "
            + " ".join(str(e.get("text") or "") for e in entries)
            + " Prüfe, ob die Frage von dir ist, dann arbeite damit weiter.")


def line_for(entry: dict, decisions: dict[str, dict]) -> str:
    """One entry as text. Nothing is dropped: without the wording it says where to look."""
    ref = entry.get("bezug") if isinstance(entry.get("bezug"), dict) else {}
    d = decisions.get(str(ref.get("decision") or ""))
    if entry.get("art") == "antwort" and d and d.get("answer"):
        q = " ".join(str(d.get("question") or "").split())
        q = q if len(q) <= 300 else q[:299] + "…"
        return f'Frage: "{q}" Antwort: "{" ".join(str(d["answer"]).split())}".'
    return f"Neuer Eintrag Nr. {entry.get('id')}, Wortlaut unter https://voicehook.ai/papier.html?ansicht=entscheidungen."


def _spawn(payload: dict) -> None:
    import subprocess
    p = subprocess.Popen(vact.child_argv("posteingang"), stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True, cwd=vact.child_cwd())
    assert p.stdin is not None
    p.stdin.write(json.dumps(payload).encode("utf-8"))
    p.stdin.close()


def _open(req, timeout):
    """No redirects: urllib would carry the key to the new address."""
    import urllib.request

    class _Stay(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *a, **k):
            return None
    return urllib.request.build_opener(_Stay).open(req, timeout=timeout)


def _call(cred: tuple[str, str], agent: str, path: str, body: dict | None = None, http=None) -> dict | None:
    import urllib.request
    headers = {"authorization": f"Bearer {cred[1]}", "user-agent": "voicehook-agent-hook", "x-vh-agent": agent}
    if body is not None:
        headers["content-type"] = "application/json"
    req = urllib.request.Request(cred[0] + path, method="GET" if body is None else "POST", headers=headers,
                                 data=None if body is None else json.dumps(body).encode("utf-8"))
    try:
        with (http or _open)(req, timeout=TIMEOUT_S) as r:
            got = json.loads(r.read(BODY_MAX).decode("utf-8"))
        return got if isinstance(got, dict) else None
    except Exception:  # noqa: BLE001 - offline, 401, 429: the next fetch tries again
        return None


def fetch(payload: dict, http=None) -> int:
    """Child side: acknowledge what was shown, fetch what is new. Number of new lines."""
    cred = konto.credential()
    session, agent = str(payload.get("session") or ""), str(payload.get("agent") or "")
    if cred is None or not session or not agent:
        return 0
    ack = [i for i in payload.get("ack") or [] if isinstance(i, int)]
    done = bool(ack) and _call(cred, agent, "/api/cli/inbox/ack", {"ids": ack}, http) is not None
    got = _call(cred, agent, "/api/cli/inbox", None, http) or {}
    entries = [e for e in got.get("eintraege") or [] if isinstance(e, dict) and isinstance(e.get("id"), int)]
    path = state_path(session)
    with _state(path) as st:
        if done:
            st["ack"] = [i for i in st.get("ack") or [] if i not in ack]
        known = {*(st.get("gezeigt") or []), *(e.get("id") for e in st.get("bereit") or [])}
    entries = [e for e in entries if e["id"] not in known]
    if not entries:
        return 0
    dec = _call(cred, agent, "/api/cli/decisions", None, http)
    if dec is None:
        return 0               # wording not reachable now: next round, the entry stays in the inbox
    by_id = {str(d.get("id")): d for d in dec.get("decisions") or [] if isinstance(d, dict)}
    with _state(path) as st:
        known = {*(st.get("gezeigt") or []), *(e.get("id") for e in st.get("bereit") or [])}
        new = [{"id": e["id"], "text": line_for(e, by_id)} for e in entries if e["id"] not in known]
        st["bereit"] = [*(st.get("bereit") or []), *new]
    return len(new)


def child_main() -> int:
    try:
        fetch(json.loads(sys.stdin.read() or "{}"))
    except Exception:  # noqa: BLE001, S110
        pass
    return 0


def config_main(args: list[str]) -> int:
    """`voicehook-agent posteingang on|off|status [--ordner DIR ...]`."""
    op = args[0] if args else "status"
    ordner = [args[i + 1] for i, a in enumerate(args[:-1]) if a == "--ordner"]
    if op not in ("on", "off", "status"):
        print("usage: voicehook-agent posteingang on|off|status [--ordner DIR ...]", file=sys.stderr)
        return 2
    cfg = load_config() if op == "status" else konto.save_config(op == "on", ordner if op == "on" else [], config_path())
    print(json.dumps({"ok": True, "posteingang": cfg["on"], "ordner": cfg["ordner"],
                      "schluessel": konto.credential() is not None}, ensure_ascii=False))
    return 0
