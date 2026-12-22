"""Agent state for the account (Oliver 22.12.2026: "Delta always has access to the state data from the account").

The caretaker daemon runs this in its own thread: once a minute it reads ALL local Claude Code sessions of this machine
and sends one list to `POST /api/device/stand` (server voicehook-v4 `agenten_stand.py`) with the device token of
`voicehook-agent connect`. No call, no join and no new login needed; Delta reads the list in every call.

Source: Claude Code's own session files (`<config>/sessions/<pid>.json`: name, status, statusUpdatedAt). State costs no
model tokens. A file whose process is gone (or whose pid now belongs to another program) is ignored.

Opt-in per machine, default OFF, like activity-ohne-call: session names can contain customer names.
  voicehook-agent agenten-stand on [--saetze] [--ordner DIR ...] | off | status [--json] | filter-einrichten
  voicehook-agent agenten-stand open [--ordner DIR ...]      names and sentences as they are, only passwords / keys are held back
Only name, state and duration; with `--saetze` also one filtered sentence per session (agentensatz.py). `--ordner` limits it to sessions inside these folders;
`$VOICEHOOK_WATCH_NEVER` patterns are left out as everywhere else.

`off` sends one empty list, so the account forgets this machine at once. Log `caretaker.log`: counts and status codes.
stdlib only.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

from . import activity as vact
from . import agentensatz as vsatz
from . import device as vdev
from . import kontoactivity as vkonto
from . import localsessions as vlocal
from . import multisession as vmulti
from . import watch as W
from . import watchjoin as vjoin
from . import watchsessions as vsessions

CONFIG_NAME = "agenten-stand.json"
PATH = "/api/device/stand"
TAKT_S = 60.0
OFF_S = 30.0                  # switched off / not connected: look again
OLD_SERVER_S = 300.0          # 401 revoked, 404 server without the route
ERROR_BACKOFF_MAX_S = 300.0
AGENTEN_MAX = 200             # server limits
NAME_MAX = 200

ARBEITET, HINTERGRUND, WARTET, STILL = "arbeitet", "hintergrund", "wartet", "still"
_STATUS = {"busy": ARBEITET, "shell": HINTERGRUND, "waiting": WARTET, "idle": STILL}


# ----- settings ----------------------------------------------------------------------------- #
def config_path() -> Path:
    return vact.state_root() / CONFIG_NAME


def load_config() -> dict:
    """{"on", "saetze", "offen", "ordner"}; missing, broken or writable by others -> off."""
    off = {"on": False, "saetze": False, "offen": False, "ordner": []}
    try:
        st = os.lstat(config_path())
        if st.st_mode & 0o022 or (hasattr(os, "getuid") and st.st_uid != os.getuid()):
            return off
        d = json.loads(config_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return off
    if not isinstance(d, dict):
        return off
    ordner = [x for x in (d.get("ordner") or []) if isinstance(x, str) and x.strip()]
    return {"on": d.get("on") is True, "saetze": d.get("saetze") is True,
            "offen": d.get("offen") is True, "ordner": ordner}


def save_config(on: bool, saetze: bool = False, ordner: list[str] | None = None, offen: bool = False) -> dict:
    cfg = {"on": bool(on), "saetze": bool(on and (saetze or offen)), "offen": bool(on and offen),
           "ordner": [str(Path(o).expanduser().resolve()) for o in (ordner or [])]}
    vact._private_dir(vact.state_root())
    vact._write_private(config_path(), json.dumps(cfg))
    return cfg


# ----- local sessions ------------------------------------------------------------------------ #
def claude_root(env=None) -> Path:
    env = os.environ if env is None else env
    raw = (env.get("CLAUDE_CONFIG_DIR") or "").strip()
    return Path(raw) if raw else Path.home() / ".claude"


def _ps(pids: list[int]) -> str:
    r = subprocess.run(["ps", "-o", "pid=,ppid=,args=", "-p", ",".join(map(str, pids))], capture_output=True, text=True,
                       timeout=5, check=False)
    return r.stdout


def _age(ms: object, now: float) -> float:
    if isinstance(ms, bool) or not isinstance(ms, (int, float)):
        return 0.0
    return min(max(0.0, now - ms / 1000.0), 365 * 86400.0)


def transcript(root: Path, session_id: str) -> str:
    """Path of the session's transcript, '' if none. The id is used as a file name: only plain ids."""
    if not session_id or not all(c.isalnum() or c in "-_" for c in session_id):
        return ""
    return next((str(p) for p in (root / "projects").glob(f"*/{session_id}.jsonl")), "")


def sessions(cfg: dict, now: float, *, root: Path | None = None, ps=_ps, env=None) -> list[dict]:
    """All running interactive sessions: [{key, name, zustand, seit_s, tp}]. OSError / SubprocessError when the
    machine cannot be read: the caller then sends nothing (an empty list would mean "no agents")."""
    root = root or claude_root(env)
    d = root / "sessions"
    raw: dict[int, dict] = {}
    for p in sorted(d.glob("*.json")) if d.is_dir() else []:
        try:
            s = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):      # being written right now, or gone
            continue
        if isinstance(s, dict) and isinstance(s.get("pid"), int) and s.get("kind", "interactive") == "interactive" \
                and isinstance(s.get("sessionId"), str) and s["sessionId"]:
            raw[s["pid"]] = s
    if not raw:
        return []
    alive = {pid for pid, _pp, args in vlocal.parse_ps(ps(sorted(raw))) if vlocal.agent_kind(args) == vlocal.CLAUDE}
    out: dict[str, dict] = {}
    for pid, s in raw.items():
        if pid not in alive or not vkonto.folder_ok(s.get("cwd"), cfg):
            continue
        roh = " ".join(str(s.get("name") or "").split())
        name = (roh if cfg.get("offen") and not vsatz.vfilter.GEHEIM_OPEN.search(roh) else vkonto.scrub(roh)) or Path(str(s.get("cwd") or "")).name or "Session"
        tp = transcript(root, s["sessionId"])
        if vjoin.is_never(name, tp, env):
            continue
        zustand = WARTET if s.get("waitingFor") else _STATUS.get(s.get("status"), STILL)
        out[s["sessionId"]] = {"key": s["sessionId"], "name": name[:NAME_MAX], "zustand": zustand, "tp": tp,
                               "seit_s": round(_age(s.get("statusUpdatedAt") or s.get("updatedAt"), now), 1)}
    return list(out.values())[:AGENTEN_MAX]


# ----- the poster ------------------------------------------------------------------------------ #
class Sammler:
    def __init__(self, *, http=vdev.http_request, load_device=vdev.load_device, clock=time.time, list_fn=sessions,
                 log=lambda event, **kv: None, env=None, saetze=None) -> None:
        self.http, self.load_device, self.clock = http, load_device, clock
        self.list_fn, self.log, self.env = list_fn, log, env
        self.saetze = saetze or vsatz.Saetze(clock=clock, log=log, env=env)
        self.fails = 0
        self.sent = False                      # this process sent a list: `off` has to clear it

    def body(self, rows: list[dict], now: float, offen: bool = False) -> dict:
        # id as in the Session Watcher's list (watchsessions), so the server can match both
        return {"agenten": [{"id": vsessions.session_id_of(vmulti.session_hash(r["key"])), "name": r["name"],
                             "zustand": r["zustand"], "seit_s": r["seit_s"],
                             **self.saetze.fuer(r["key"], now)} for r in rows], **({"offen": True} if offen else {})}

    def step(self) -> float:
        """One round. -> seconds until the next one."""
        t0 = self.clock()
        cfg, dev = load_config(), self.load_device()
        if dev is None:
            return OFF_S
        self.saetze.modus(cfg["offen"])
        if not (cfg["on"] and cfg["saetze"]):
            self.saetze.leeren()
        if not cfg["on"]:
            if self.sent and self._post(dev, {"agenten": []}):
                self.sent = False
            return OFF_S
        rows = self.list_fn(cfg, t0, env=self.env)
        ok = self._post(dev, self.body(rows, t0, cfg["offen"]))
        if ok and cfg["saetze"]:
            self.saetze.anstossen(rows)        # own thread: the state goes out every minute, also while a sentence is made
        if ok:
            self.sent, self.fails = True, 0
            return max(1.0, TAKT_S - (self.clock() - t0))
        return OLD_SERVER_S if ok is None else min(ERROR_BACKOFF_MAX_S, 5.0 * 2 ** min(self.fails, 6))

    def _post(self, dev: dict, body: dict) -> bool | None:
        """True sent, False try again soon, None the server does not want it (revoked, old, invalid)."""
        try:
            vdev._auth(dev, "POST", PATH, body, self.http, vdev.HTTP_TIMEOUT_S)
        except vdev.DeviceError as e:
            self.fails += 1
            self.log("stand", ok=0, status=e.status, n=len(body["agenten"]))
            return None if e.status in (401, 403, 404, 413, 422) else False
        return True

    def run(self, should_stop=lambda: False, sleep=time.sleep) -> None:
        while not should_stop():
            try:
                d = self.step()
            except Exception as e:  # noqa: BLE001  never kill the caretaker
                self.fails += 1
                self.log("stand", ok=0, error=type(e).__name__)
                d = TAKT_S
            sleep(d)


def start_thread(log, stop: threading.Event | None = None) -> threading.Thread:
    """Next to the caretaker loop (daemon thread: ends with the process)."""
    stop = stop or threading.Event()
    t = threading.Thread(target=Sammler(log=log).run, kwargs={"should_stop": stop.is_set, "sleep": stop.wait},
                         name="agenten-stand", daemon=True)
    t.start()
    return t


# ----- command --------------------------------------------------------------------------------- #
def main(op: str, *, saetze: bool = False, ordner: list[str] | None = None, as_json: bool = False, http=vdev.http_request,
         list_fn=sessions) -> int:
    """`voicehook-agent agenten-stand on|open|off|status`. status lists what would be sent, sends nothing."""
    if op == "filter-einrichten":
        return vsatz.einrichten()
    if op == "on" and saetze and vsatz.filter_python() is None:
        print("the filter is missing, nothing changed: voicehook-agent agenten-stand filter-einrichten", file=sys.stderr)
        return 1
    if op == "on":
        cfg = save_config(True, saetze, ordner)
    elif op == "open":
        cfg = save_config(True, True, ordner, offen=True)
    elif op == "off":
        cfg = save_config(False)
        dev = vdev.load_device()
        if dev is not None:                    # the account forgets this machine now, not after days
            try:
                vdev._auth(dev, "POST", PATH, {"agenten": []}, http, vdev.HTTP_TIMEOUT_S)
            except vdev.DeviceError as e:
                print(f"switched off, but the account could not be cleared (HTTP {e.status})", file=sys.stderr)
                return 1
    else:
        cfg = load_config()
    try:
        rows = list_fn(cfg, time.time())
    except (OSError, subprocess.SubprocessError) as e:
        print(f"cannot read the local sessions: {type(e).__name__}", file=sys.stderr)
        return 1
    show = [{"name": r["name"], "zustand": r["zustand"], "seit_s": int(r["seit_s"])} for r in rows]
    if as_json:
        print(json.dumps({"ok": True, **cfg, "connected": vdev.load_device() is not None, "agenten": show},
                         ensure_ascii=False))
        return 0
    print(f"agenten-stand: {'on' if cfg['on'] else 'off'}, sentences {'open, only secrets held back' if cfg['offen'] else 'on' if cfg['saetze'] else 'off'}, "
          f"{len(show)} sessions" + ("" if vdev.load_device() else " (machine not connected: voicehook-agent connect)"))
    for a in show:
        print(f"  {a['zustand']:<11} {W.ago_text(a['seit_s']):<14} {a['name']}")
    return 0
