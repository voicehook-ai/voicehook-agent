"""Activity without a call -> account (0.40.0, Oliver 17.12.2026: "the paper shows what the agents do NOW,
fed automatically, not by hand").

Until now the hook wrote a tool line only to a running join, a bridge session or the relay of a running
call. Without a call nothing reached the account, so the paper and the Kanban said "last entry 4 hours
ago" while the agent worked every minute. Now, when a tool line found NO join and NO bridge session, the
hook sends the same short text it would send to the bridge (the tool's own description or a file's
basename, through the secret scrubber; never commands, arguments, paths or output) to

    POST <VOICEHOOK_API>/api/cli/activity {"text"}      (voicehook-v4 kanban_routes.cli_activity)

with the device token of `voicehook-agent connect` (~/.voicehook/device.json) or VOICEHOOK_AGENT_KEY,
and `x-vh-agent: <session name>` (label(), the same name as in a call). The server keeps it as a sign of life and as a
history line on the agent's card in progress.

* OPT-IN per machine, default OFF (Bruno 17.12., release condition): the tool description is free text of the
  model and can name paths, customers or secret entries. `voicehook-agent activity-ohne-call on [--ordner DIR ...]`
  writes ~/.voicehook/activity-ohne-call.json {"on": true, "ordner": [...]}; with folders only sessions whose
  working dir (hook event `cwd`) lies inside one of them send (e.g. only voicehook repos, never customer work of
  other projects on the same machine). `off` switches it off again, `status` shows it.
* Client side the same scrub as the server (kanban_routes.scrub_activity): absolute paths, e-mails, phone numbers
  and URLs with a query become [pfad]/[mail]/[tel]/[url], on top of the secret scrubber.
* At most once per EVERY_S per Claude Code session (state file 0600 under a lock); the server throttles too.
* Sent by a detached child (text on stdin, never argv), the hook never waits for the network.
* VOICEHOOK_KONTO_ACTIVITY=0 switches it off even when opted in.

stdlib only.
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
from pathlib import Path

from . import activity as vact

EVERY_S = 60.0
STATE_NAME = "konto-activity.json"
KEEP = 200                 # sessions remembered in the state file
TIMEOUT_S = 3.0
ENV_OFF = "VOICEHOOK_KONTO_ACTIVITY"
CONFIG_NAME = "activity-ohne-call.json"

# Same rules and order as the server (voicehook-v4 kanban_routes._SCRUB): URL before mail before path before phone.
_SCRUB = (
    ("url", re.compile(r"\b[a-z][a-z0-9+.\-]*://[^\s?#]*\?\S*", re.IGNORECASE), "[url]"),
    ("mail", re.compile(r"[\w.+\-]+@[\w\-]+(?:\.[\w\-]+)+"), "[mail]"),
    ("pfad", re.compile(r"(?<![\w:/.])(?:~|[A-Za-z]:)?(?:[/\\][\w.\-@+]+){2,}[/\\]?"), "[pfad]"),
    ("tel", re.compile(r"(?<![\w.])\+?\d[\d ()/\-]{6,}\d(?![\w.])"), "[tel]"),
)


def scrub(text: str) -> str:
    """Secret scrubber plus absolute paths, e-mails, phone numbers and URLs with a query."""
    text = vact.scrub_line(" ".join(str(text or "").split()))
    for _kind, rx, repl in _SCRUB:
        text = rx.sub(repl, text)
    return text


def config_path() -> Path:
    return vact.state_root() / CONFIG_NAME


def load_config(path: Path | None = None) -> dict:
    """{"on": bool, "ordner": [abs dirs]}; missing/broken/not private -> off."""
    try:
        p = path or config_path()
        st = os.lstat(p)
        if st.st_mode & 0o022 or (hasattr(os, "getuid") and st.st_uid != os.getuid()):
            return {"on": False, "ordner": []}
        d = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"on": False, "ordner": []}
    if not isinstance(d, dict):
        return {"on": False, "ordner": []}
    ordner = [str(x) for x in (d.get("ordner") or []) if isinstance(x, str) and x.strip()]
    return {"on": d.get("on") is True, "ordner": ordner}


def save_config(on: bool, ordner: list[str] | None = None, path: Path | None = None) -> dict:
    cfg = {"on": bool(on), "ordner": [str(Path(o).expanduser().resolve()) for o in (ordner or [])]}
    vact._private_dir(vact.state_root())
    vact._write_private(path or config_path(), json.dumps(cfg))
    return cfg


def enabled() -> bool:
    if (os.environ.get(ENV_OFF) or "1").strip().lower() in ("0", "off", "false", "no"):
        return False
    return load_config()["on"]


def folder_ok(cwd: object, cfg: dict | None = None) -> bool:
    """No folder list: every session. Else only sessions whose cwd lies inside one of the folders."""
    ordner = (cfg or load_config())["ordner"]
    if not ordner:
        return True
    if not isinstance(cwd, str) or not cwd.strip():
        return False
    try:
        c = Path(cwd).resolve()
    except (OSError, ValueError):
        return False
    for o in ordner:
        try:
            c.relative_to(Path(o))
            return True
        except ValueError:
            continue
    return False


def credential() -> tuple[str, str] | None:
    """(api base, bearer) or None: device token first, else a trusted VOICEHOOK_AGENT_KEY."""
    from . import agentkey
    from . import device as vdev
    try:
        base = vdev.api_base()
    except Exception:  # noqa: BLE001 - bad VOICEHOOK_API: send nothing
        return None
    dev = vdev.load_device()
    if dev:
        dbase = str(dev.get("base") or base).rstrip("/")
        return dbase, dev["device_token"]
    key = agentkey.for_base(agentkey.get(warn=False), base)
    return (base, key) if key else None


def due(session: str, now: float) -> bool:
    """True (and remembered) when this session's last line to the account is >= EVERY_S ago."""
    vact._private_dir(vact.state_root())
    path = vact.state_root() / STATE_NAME
    fd = os.open(path, os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        vact._lock(fd)
        try:
            st = json.loads(os.read(fd, 1 << 16).decode("utf-8") or "{}")
        except ValueError:
            st = {}
        if not isinstance(st, dict):
            st = {}
        if now - float(st.get(session) or 0.0) < EVERY_S:
            return False
        st[session] = now
        if len(st) > KEEP:
            for k in sorted(st, key=lambda k: float(st[k] or 0.0))[:len(st) - KEEP]:
                st.pop(k, None)
        os.lseek(fd, 0, os.SEEK_SET)
        os.ftruncate(fd, 0)
        os.write(fd, json.dumps(st).encode("utf-8"))
        return True
    finally:
        os.close(fd)


def label(event: object) -> str:
    """Name of the session as everywhere else (multisession.session_label: $VOICEHOOK_SESSION_LABEL > /rename title >
    derived name > ...), '' for the bare fallback. 0.40.1: 0.40.0 took the watcher's derived name first and showed
    an agent that does not exist. An HTTP header carries latin-1 only: emoji and the like are dropped."""
    try:
        from . import multisession
        s = multisession.session_label(event if isinstance(event, dict) else {})
        s = " ".join(s.encode("latin-1", "ignore").decode("latin-1").split())
        return "" if s == "Session" else s
    except Exception:  # noqa: BLE001
        return ""


def started_auto(event: object) -> bool | None:
    """True for a run nobody sits at (`claude -p`, cron, timers), False for an interactive session, None
    unknown (then no field is sent): the transcript's newest start type, else the hook's environment."""
    from . import watchjoin
    tp = event.get("transcript_path") if isinstance(event, dict) else None
    got = watchjoin.transcript_auto(tp) if isinstance(tp, str) else None
    return got if got is not None else watchjoin.auto_of(os.environ.get("CLAUDE_CODE_ENTRYPOINT"))


def send(text: str, session: str, now: float | None = None, *, spawn=None, cwd: object = None,
         event: object = None) -> bool:
    """Hook side: queue one line for the account when due. True if a child was started. Never raises."""
    try:
        text = scrub(text)[:200]
        if not text or not enabled() or not folder_ok(cwd) or credential() is None:
            return False
        t = time.time() if now is None else now
        if not due(session or "-", t):
            return False
        payload = {"text": text, "agent": label(event)}
        if (auto := started_auto(event)) is not None:
            payload["auto"] = auto
        (spawn or _spawn)(payload)
        return True
    except Exception:  # noqa: BLE001 - a hook must never disturb Claude Code
        return False


def _spawn(payload: dict) -> None:
    import subprocess
    try:
        p = subprocess.Popen(vact.child_argv("konto-activity"), stdin=subprocess.PIPE,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             start_new_session=True, cwd=vact.child_cwd())
        assert p.stdin is not None
        p.stdin.write(json.dumps(payload).encode("utf-8"))
        p.stdin.close()
    except Exception:  # noqa: BLE001
        return


def post(payload: dict, http=None) -> int | None:
    """Child side: POST the line; HTTP status, None without credential or on network error."""
    cred = credential()
    if cred is None or not isinstance(payload, dict) or not payload.get("text"):
        return None
    base, bearer = cred
    import urllib.error
    import urllib.request
    headers = {"authorization": f"Bearer {bearer}", "content-type": "application/json",
               "user-agent": "voicehook-agent-hook"}
    if payload.get("agent"):
        headers["x-vh-agent"] = str(payload["agent"])
    body = {"text": payload["text"]}
    if isinstance(payload.get("auto"), bool):
        body["auto"] = payload["auto"]
    req = urllib.request.Request(f"{base}/api/cli/activity", method="POST",
                                 data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
                                 headers=headers)
    try:
        with (http or urllib.request.urlopen)(req, timeout=TIMEOUT_S) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code
    except Exception:  # noqa: BLE001
        return None


def config_main(args: list[str]) -> int:
    """`voicehook-agent activity-ohne-call on|off|status [--ordner DIR ...]`."""
    op = args[0] if args else "status"
    ordner: list[str] = []
    rest = args[1:]
    while rest:
        a = rest.pop(0)
        if a == "--ordner" and rest:
            ordner.append(rest.pop(0))
    if op == "on":
        cfg = save_config(True, ordner)
    elif op == "off":
        cfg = save_config(False, [])
    elif op == "status":
        cfg = load_config()
    else:
        print("usage: voicehook-agent activity-ohne-call on|off|status [--ordner DIR ...]", file=sys.stderr)
        return 2
    print(json.dumps({"ok": True, "activity_ohne_call": cfg["on"], "ordner": cfg["ordner"]}, ensure_ascii=False))
    return 0


def child_main() -> int:
    try:
        payload = json.loads(sys.stdin.read() or "{}")
    except Exception:  # noqa: BLE001
        return 0
    post(payload)
    return 0
