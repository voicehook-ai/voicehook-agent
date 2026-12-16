"""Claude Code channel (research preview): wake a resting Claude Code session when the human
speaks to it in the call, the way the Telegram channel plugin does.

`voicehook-agent channel [--session S]` is a stdio MCP server that declares the capability
`experimental["claude/channel"]`. Claude Code spawns it (from .mcp.json) when the session is
started with `claude --dangerously-load-development-channels server:<name>` (custom channels
are not on the preview allowlist; later `--channels plugin:voicehook@...`). It long-polls the
local `join` of this session over its control socket (the same leased `next` as
`voicehook-agent next`, acked after the push) and sends every event in that queue as a
`notifications/claude/channel` message. Claude Code puts it into the session as
`<channel source="..." type="user" ...>text</channel>` and starts a turn, also when the
session was idle (its turn had ended): that is the wake.

Only what concerns this agent passes: the join's queue already holds only events the server
meant for it (a user turn whose `wake` stamp names this join, i.e. addressed_to_you / wake_you;
an operator line addressed to it; answers to its own decisions; the call end). Info copies
(`info_only`, a turn for a helper) and timeouts are dropped. One-way: no tools, the answer goes
out through `voicehook-agent say` (or the say tool) as before.

Without a running join it waits (polls every POLL_S) and starts pumping once the session has
joined; after `ended` it waits for the next join. stdlib only, nothing is logged (no texts).
"""
from __future__ import annotations

import json
import sys
import threading
import time
from collections.abc import Callable
from typing import TextIO

from . import __version__

SERVER_NAME = "voicehook-channel"
PROTOCOL_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")
NEXT_TIMEOUT_S = 25.0
POLL_S = 2.0
TEXT_MAX = 4000
# event types of the join queue that concern this agent (everything else: dropped)
FORWARD_TYPES = frozenset({"user", "operator", "decision", "helper_decision", "revise",
                           "status_request", "task", "ended"})
META_KEYS = ("type", "speaker", "op", "model", "reason", "decision_id", "id", "answer",
             "choice", "addressed_by", "to_kind")
INSTRUCTIONS = (
    "voicehook: messages from the voice call arrive as <channel source=\"<this server>\" "
    "type=\"...\">. type user = the human said this TO YOU in the call (wake_you=\"true\": the "
    "server addressed it to you); answer first, out loud, with `voicehook-agent say \"...\"` "
    "(or the voicehook say tool), short, then do the work. type operator = another agent "
    "addressed you; type decision = the human answered your Decision Board question; type "
    "ended = the call is over (do not say anything); type invite = the owner asks you into a "
    "call (Delta brought you in): join at once in the background with the command in the "
    "message (join greets for you). Never call `voicehook-agent next` while "
    "this channel runs: it already takes the events for you.")

# --------------------------------------------------------------------------- #
# Invitations (server voicehook-v4 agent_invite.py, switch VOICEHOOK_DELTA_INVITE_AGENT):
# while this session is NOT in a call, the channel announces it as "online" with the
# machine's device key (`voicehook-agent connect`, same owner as the call) and long-polls
# POST /api/device/agents/poll {agents: [{name}], wait}. When the owner says "hol <name>
# dazu", Delta's invite_agent tool queues an owner-delegated join link for exactly this
# name; it arrives here once and goes into the session as <channel type="invite">.
# --------------------------------------------------------------------------- #
INVITE_PATH = "/api/device/agents/poll"
INVITE_WAIT_S = 25
INVITE_OFF_S = 300.0      # 404 switch off on the server / 403 / 401: look again much later
INVITE_NO_DEVICE_S = 60.0
INVITE_IN_CALL_S = 5.0
INVITE_ERR_MAX_S = 120.0
NAME_ENV = "VOICEHOOK_CHANNEL_NAME"


def channel_name(explicit: str | None = None) -> str:
    """Name the owner says to bring this session in: --name > $VOICEHOOK_CHANNEL_NAME >
    the session label (agents.session_label: $VOICEHOOK_SESSION_LABEL, hook label, cwd)."""
    import os
    for v in (explicit, os.environ.get(NAME_ENV)):
        n = " ".join(str(v or "").split())[:40]
        if n:
            return n
    from . import agents
    return agents.session_label("claude")[:40]


def _safe_url(v: object) -> str:
    u = str(v or "").strip()
    ok = u.startswith(("https://", "http://127.0.0.1", "http://localhost")) and "/r/" in u
    return u if ok and not any(c in u for c in "'\"\\ \n\r`$") else ""


def invite_notification(inv: dict, name: str) -> dict | None:
    url = _safe_url(inv.get("url"))
    if not url:
        return None
    who = "".join(c for c in name if c not in "'\"\\`$")
    grund = " ".join(str(inv.get("grund") or "").split())[:200]
    text = ("The owner asks you into a voicehook call" + (f" ({grund})" if grund else "") + ". "
            f"Join now in the background (Bash run_in_background): voicehook-agent join '{url}' "
            f"--name '{who}' --model <your model id>. join greets on its own: no extra say "
            "until the owner speaks to you. Call events then arrive over this channel.")
    meta = {"type": "invite", "name": _meta_val(who)}
    if inv.get("room"):
        meta["room"] = _meta_val(inv["room"])
    if inv.get("id"):
        meta["invite_id"] = _meta_val(inv["id"])[:40]
    return {"jsonrpc": "2.0", "method": "notifications/claude/channel",
            "params": {"content": text, "meta": meta}}


class InvitePoller:
    """Announces this session as online (only while it has no running join) and hands out
    invitations. Never logs names, links or reasons."""

    def __init__(self, name: str, session: str | None, write: Callable[[dict], None], *,
                 resolve: Callable | None = None, http: Callable | None = None,
                 load_device: Callable | None = None) -> None:
        from . import device as vdev
        from . import session as vsession
        self.name, self.session, self.write = name, session, write
        self.resolve = resolve or vsession.resolve_socket
        self.http = http or vdev.http_request
        self.load_device = load_device or vdev.load_device
        self.fails = 0

    def in_call(self) -> bool:
        from . import session as vsession
        try:
            self.resolve(self.session, wait=0.0)
            return True
        except (vsession.SessionError, OSError):
            return False

    def step(self) -> float:
        """One long poll. Returns the seconds to wait before the next one."""
        from . import device as vdev
        if not self.name or self.in_call():
            return INVITE_IN_CALL_S
        dev = self.load_device()
        if dev is None:
            return INVITE_NO_DEVICE_S
        try:
            out = vdev._auth(dev, "POST", INVITE_PATH,
                             {"agents": [{"name": self.name}], "wait": INVITE_WAIT_S},
                             self.http, INVITE_WAIT_S + 15.0)
        except vdev.DeviceError as e:
            if e.status in (401, 403, 404):
                return INVITE_OFF_S
            self.fails += 1
            return min(INVITE_ERR_MAX_S, 2.0 ** min(self.fails, 7))
        self.fails = 0
        for inv in (out.get("invites") or []) if isinstance(out, dict) else []:
            if isinstance(inv, dict) and inv.get("name", self.name).casefold() == self.name.casefold():
                n = invite_notification(inv, self.name)
                if n is not None:
                    self.write(n)
        return 0.0

    def run(self, stop: threading.Event, sleep: Callable[[float], None] = time.sleep) -> None:
        while not stop.is_set():
            try:
                wait = self.step()
            except Exception:  # noqa: BLE001  never kill the channel
                wait = INVITE_ERR_MAX_S
            if wait:
                sleep(wait)


def forward(ev: dict) -> bool:
    """Push this queue event into the session? Only events meant for this agent."""
    if not isinstance(ev, dict) or not ev.get("ok", True):
        return False
    t = ev.get("type")
    if t not in FORWARD_TYPES:
        return False  # timeout, ack, unknown
    if t == "user":
        if ev.get("info_only"):  # a turn for a helper: an info copy, never ours to do
            return False
        return bool(str(ev.get("text") or "").strip())
    return True


def _meta_val(v: object) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    return " ".join(str(v).split())[:200]


def notification(ev: dict) -> dict:
    """The `notifications/claude/channel` message for one queue event. Meta keys are
    identifiers only (Claude Code drops others), values strings."""
    t = str(ev.get("type") or "")
    text = str(ev.get("text") or ev.get("message") or "").strip()
    if t == "ended":
        text = text or f"call ended ({ev.get('reason') or 'unknown'})"
    elif t in ("decision", "helper_decision") and not text:
        text = json.dumps({k: ev[k] for k in ("question", "answer", "choice", "id") if k in ev},
                          ensure_ascii=False)
    meta = {k: _meta_val(ev[k]) for k in META_KEYS if ev.get(k) not in (None, "", [])}
    if t == "user":
        meta["wake_you"] = "true"  # it is in our queue: the server's wake named this join
        if "addressed_to_you" in ev:
            meta["addressed_to_you"] = _meta_val(ev["addressed_to_you"])
        quiet = ev.get("since_last")
        if isinstance(quiet, list) and quiet:
            meta["since_last_n"] = str(len(quiet))
    if ev.get("seq") is not None:
        meta["seq"] = _meta_val(ev["seq"])
    return {"jsonrpc": "2.0", "method": "notifications/claude/channel",
            "params": {"content": text[:TEXT_MAX], "meta": meta}}


class Writer:
    """stdout shared by the reader (replies) and the pump (notifications)."""

    def __init__(self, out: TextIO) -> None:
        self.out = out
        self.lock = threading.Lock()

    def send(self, obj: dict) -> None:
        line = json.dumps(obj, ensure_ascii=False) + "\n"
        with self.lock:
            self.out.write(line)
            self.out.flush()


def handle(msg: object) -> dict | None:
    if not isinstance(msg, dict):
        return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "invalid request"}}
    mid, method = msg.get("id"), msg.get("method")
    if "id" not in msg or not isinstance(method, str):
        return None
    params = msg.get("params") if isinstance(msg.get("params"), dict) else {}
    if method == "initialize":
        want = params.get("protocolVersion")
        ver = want if want in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[0]
        return {"jsonrpc": "2.0", "id": mid, "result": {
            "protocolVersion": ver,
            "capabilities": {"experimental": {"claude/channel": {}}},
            "serverInfo": {"name": SERVER_NAME, "version": __version__},
            "instructions": INSTRUCTIONS}}
    if method == "ping":
        return {"jsonrpc": "2.0", "id": mid, "result": {}}
    if method in ("tools/list", "resources/list", "prompts/list"):
        return {"jsonrpc": "2.0", "id": mid, "result": {method.split("/")[0]: []}}
    return {"jsonrpc": "2.0", "id": mid,
            "error": {"code": -32601, "message": f"method not found: {method}"}}


def pump(write: Callable[[dict], None], session: str | None, stop: threading.Event,
         resolve: Callable | None = None, request: Callable | None = None,
         sleep: Callable[[float], None] = time.sleep) -> None:
    """Long-poll the local join's queue and push what concerns us. Never raises."""
    from . import session as vsession
    resolve = resolve or vsession.resolve_socket
    request = request or vsession.request
    while not stop.is_set():
        try:
            sock = resolve(session, wait=0.0)
        except (vsession.SessionError, OSError):
            sleep(POLL_S)
            continue
        try:
            reply = request(sock, {"cmd": "next", "timeout": NEXT_TIMEOUT_S, "lease": True,
                                   "consumer": "channel"},
                            timeout=None)
        except (vsession.SessionError, OSError, ValueError):
            sleep(POLL_S)
            continue
        if not isinstance(reply, dict):
            continue
        if forward(reply):
            write(notification(reply))
        if reply.get("seq") is not None:  # pushed (or dropped on purpose): never hand it out again
            try:
                request(sock, {"cmd": "ack", "seq": reply["seq"]}, timeout=5.0)
            except (vsession.SessionError, OSError, ValueError):
                pass
        if reply.get("type") == "ended":
            sleep(POLL_S)  # the join exits; wait for the next one


def serve(stdin: TextIO | None = None, stdout: TextIO | None = None,
          session: str | None = None, name: str | None = None, invites: bool = True) -> int:
    stdin = stdin or sys.stdin
    w = Writer(stdout or sys.stdout)
    stop = threading.Event()
    started = False
    for raw in stdin:
        raw = raw.strip()
        if not raw:
            continue
        try:
            msg = json.loads(raw)
        except ValueError:
            w.send({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}})
            continue
        for m in (msg if isinstance(msg, list) else [msg]):
            reply = handle(m)
            if reply is not None:
                w.send(reply)
            if (not started and isinstance(m, dict)
                    and m.get("method") == "notifications/initialized"):
                started = True
                threading.Thread(target=pump, args=(w.send, session, stop), daemon=True).start()
                if invites:
                    poller = InvitePoller(channel_name(name), session, w.send)
                    threading.Thread(target=poller.run, args=(stop,), daemon=True).start()
    stop.set()
    return 0


def main(argv: list[str]) -> int:
    session = name = None
    invites = True
    rest = list(argv)
    while rest:
        a = rest.pop(0)
        if a == "--session" and rest:
            session = rest.pop(0)
        elif a.startswith("--session="):
            session = a.split("=", 1)[1]
        elif a == "--name" and rest:
            name = rest.pop(0)
        elif a == "--no-invites":
            invites = False
        else:
            print(f"[error] unknown argument {a!r}", file=sys.stderr)
            return 2
    return serve(session=session or None, name=name, invites=invites)
