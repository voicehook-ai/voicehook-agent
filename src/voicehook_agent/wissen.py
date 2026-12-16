"""Wissen sync (0.37.0, Oliver 11.12.2026, card a7d2Gc6s): the owner's knowledge fills itself.

Delta (the voicebot on voicehook.ai) searches the account owner's knowledge with its tool
`wissen_search`; it only has that tool when the account has entries, and until now only hand
imports filled it. This module turns what the CLI already knows about the local agent sessions
into knowledge entries of the owner's OWN account (server voicehook-v4 wissen.py / wissen_routes.py):

    voicehook-agent wissen sync [--all] [--dry-run] [--json]   send what changed (or show it)
    voicehook-agent wissen status [--json]                     server count + last local run
    voicehook-agent wissen forget                              delete this source on the server

Sources (local files of this machine, nothing else; every text in them already went to the
server as a board or a decision of a call):
* watch-boards.json (watch.remember_board): the last board per session: `doing` -> one `status`
  entry per session (overwritten), every `open` / `done` line -> one `aufgabe` entry (the same
  line moves from "Offen" to "Erledigt" under the same kennung), with the hidden context and
  FAQ the board carried;
* board-state.json (board.record_question / _note_answer): the session's own questions on the
  Decision Board with options and, once delivered, the human's answer -> `entscheidung`.
Own calls only: a board (watch-boards.json entry `room`, 0.37.0) or question (board-state.json
`room`) counts only when its room is a proven OWN call (wissen-own-rooms.json, written by
mark_own_room: caretaker credential for a call of the device's account, or a join whose signed
token carries vh.owner_agent=1). A guest in someone else's call, an unproven room or an entry
without a room (older CLI) is never sent: refused locally as "aussortiert: fremder Call" and
counted visibly.
Never sent: raw transcripts, file contents, code, paths, tool lines, credentials. 15.12.: the kind
`transkript` (wissentranskript.py) sends the human's and the agent's visible texts of the local main
sessions, cleaned by scrub.py, only when the owner switched `transkripte` on (default off). Goals and Kanban
cards are not sent (they live on the server already); the CLI keeps no session summaries.

Entries: kennung `vha.<typ>.<20 hex>` = sha256(machine id, typ, session, line), deterministic, so
a second run updates instead of adding (machine id: random, kept in the state file, so two
machines of one account never collide). The dots matter: the server's secret filter refuses
any run of 32+ letters / digits / - / _ (measured: `vha-entscheidung-<hex>` was refused).
thema = "<project> · <session>" (a heading; over THEMA_MAX it is shortened with an ellipsis). A text over TEXT_MAX is split at sentence / word
borders into parts `(Teil i/n)` (kennung, kennung-t2, ...); never cut. Parts that are no
longer needed are deleted on the server (DELETE ?kennung=, own source only).

Only what changed is sent: the state file wissen-sync.json (0600) holds a hash per kennung.
At most IMPORT_MAX items per request, the rest in portions. Every refusal (server: too long,
secret filter, kennung of another source; local: a secret pattern in the text) is counted and
kept with its reason (`wissen status`, the log line); a refused entry is sent again only when it
changed.

Automatic: the Session Watcher daemon (caretaker) and the classic watcher call `maybe_sync`
every tick; it runs at most every VOICEHOOK_WISSEN_SYNC_MIN minutes (default 10, 0 = off).

Auth: the device token of `voicehook-agent connect` (device.json), else VOICEHOOK_AGENT_KEY
(only to a trusted host, agentkey.trusted). Never printed, never logged, never written here.

stdlib only.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import secrets
import time
from pathlib import Path
from urllib.parse import quote

from . import activity as vact

ENV_MIN = "VOICEHOOK_WISSEN_SYNC_MIN"
DEFAULT_MIN = 10
STATE_NAME = "wissen-sync.json"
LOCK_NAME = "wissen-sync.lock"
OWN_NAME = "wissen-own-rooms.json"
NOTICE_NAME = "wissen-hinweis.json"
NOTICE = ("[voicehook] Wissens-Sync ist an: Status, Aufgaben und Entscheidungen aus deinen eigenen "
          "Calls gehen in das Wissen deines Kontos auf voicehook.ai (nur Delta in deinem Konto "
          "durchsucht es). Abschalten: VOICEHOOK_WISSEN_SYNC_MIN=0. Löschen: "
          "voicehook-agent wissen forget. / Knowledge sync is on: status, tasks and decisions of "
          "your own calls go to your account's knowledge on voicehook.ai. Off: "
          "VOICEHOOK_WISSEN_SYNC_MIN=0. Delete: voicehook-agent wissen forget.")
OWN_KEEP = 500
FOREIGN = "aussortiert: fremder Call"

# server limits (voicehook-v4 wissen.py); too long is refused there, so never send it
KENNUNG_MAX = 80
TYP_MAX = 40
THEMA_MAX = 120
TEXT_MAX = 2000
HERKUNFT_MAX = 160
IMPORT_MAX = 2000

PART_PREFIX_MAX = 16          # "(Teil 12/34) "
HASHES_KEEP = 20000           # local hash entries (oldest dropped; a dropped one is sent once more)
REJECTED_SHOW = 50
HTTP_TIMEOUT_S = 30.0

T_STATUS, T_AUFGABE, T_ENTSCHEIDUNG = "status", "aufgabe", "entscheidung"
WATCHER_PREFIXES = ("inaktiv seit", "inaktiv,", "keine Meldung seit", "Die Sitzung ")
SUB_SUFFIXES = (" (Session Watcher)", " (Wächter)")


# --------------------------------------------------------------------------- #
# settings
# --------------------------------------------------------------------------- #
def interval_min(env=None) -> int:
    """Minutes between automatic runs: VOICEHOOK_WISSEN_SYNC_MIN (default 10; 0 = off)."""
    env = os.environ if env is None else env
    raw = str(env.get(ENV_MIN) or "").strip().lower()
    if not raw:
        return DEFAULT_MIN
    if raw in ("off", "aus", "no", "false"):
        return 0
    try:
        return max(0, int(float(raw)))
    except ValueError:
        return DEFAULT_MIN


def _norm(v: object) -> str:
    return " ".join(str(v or "").split())


def _clean(v: object) -> str:
    return vact._clean(str(v or ""))


def has_secret(text: str) -> bool:
    """The CLI's own secret patterns (activity.scrub) find something in `text`."""
    t = _clean(text)
    return vact.scrub(t) != t


# --------------------------------------------------------------------------- #
# entries
# --------------------------------------------------------------------------- #
def kennung(machine: str, typ: str, *parts: str) -> str:
    h = hashlib.sha256("\x1f".join((machine, typ, *parts)).encode("utf-8")).hexdigest()[:20]
    return f"vha.{typ[:12]}.{h}"


def fit_thema(text: str) -> str:
    t = _norm(text)
    return t if len(t) <= THEMA_MAX else t[:THEMA_MAX - 1].rstrip() + "…"


_SENT_RX = re.compile(r"(?<=[.!?;:])\s+")


def split_text(text: str, cap: int = TEXT_MAX) -> list[str]:
    """`text` as one or more parts of at most `cap` chars: whole sentences, else whole words,
    else (one endless word) fixed slices. Several parts carry "(Teil i/n) ". Nothing dropped."""
    t = _norm(text)
    if len(t) <= cap:
        return [t] if t else []
    room = cap - PART_PREFIX_MAX
    units: list[str] = []
    for sent in _SENT_RX.split(t):
        if len(sent) <= room:
            units.append(sent)
            continue
        for word in sent.split(" "):
            while len(word) > room:
                units.append(word[:room])
                word = word[room:]
            if word:
                units.append(word)
    parts: list[str] = []
    cur = ""
    for u in units:
        if cur and len(cur) + 1 + len(u) > room:
            parts.append(cur)
            cur = u
        else:
            cur = f"{cur} {u}" if cur else u
    if cur:
        parts.append(cur)
    n = len(parts)
    return [f"(Teil {i}/{n}) {p}" for i, p in enumerate(parts, 1)]


def split_lines(text: str, cap: int = TEXT_MAX) -> list[str]:
    """Like split_text, but line breaks stay (typ transkript, #1236): whole lines per part, a line
    over the room is split with split_text. Every line is whitespace-normalized on its own."""
    lines = [_norm(ln) for ln in str(text or "").split("\n")]
    lines = [ln for ln in lines if ln]
    t = "\n".join(lines)
    if len(t) <= cap:
        return [t] if t else []
    room = cap - PART_PREFIX_MAX
    units: list[str] = []
    for ln in lines:
        if len(ln) <= room:
            units.append(ln)
        else:
            units.extend(p.split(") ", 1)[1] for p in split_text(ln, room))   # ln > room: always parts
    parts: list[str] = []
    cur = ""
    for u in units:
        if cur and len(cur) + 1 + len(u) > room:
            parts.append(cur)
            cur = u
        else:
            cur = f"{cur}\n{u}" if cur else u
    if cur:
        parts.append(cur)
    n = len(parts)
    return [f"(Teil {i}/{n}) {p}" for i, p in enumerate(parts, 1)]


LINE_TYPES = ("transkript",)   # types whose text keeps its line breaks (#1236)


def expand(base: str, typ: str, thema: str, text: str, herkunft: str) -> list[dict]:
    """One logical entry -> the items to send (one per part)."""
    out = []
    for i, part in enumerate((split_lines if typ in LINE_TYPES else split_text)(text)):
        k = base if i == 0 else f"{base}-t{i + 1}"
        out.append({"kennung": k, "typ": typ[:TYP_MAX], "thema": fit_thema(thema), "text": part,
                    "herkunft": _norm(herkunft)[:HERKUNFT_MAX]})
    return out


def _faq_text(meta: object) -> str:
    if not isinstance(meta, dict):
        return ""
    bits = []
    ctx = _norm(meta.get("context"))
    if ctx:
        bits.append(f"Hintergrund: {ctx}")
    for f in meta.get("faq") or []:
        if isinstance(f, dict) and _norm(f.get("q")) and _norm(f.get("a")):
            bits.append(f"Frage: {_norm(f.get('q'))} Antwort: {_norm(f.get('a'))}")
    return " ".join(bits)


def _day(ts: object) -> str:
    try:
        return time.strftime("%Y-%m-%d", time.localtime(float(ts)))
    except (TypeError, ValueError, OverflowError, OSError):
        return ""


def _session_of(label: str) -> str:
    for suf in SUB_SUFFIXES:
        if label.endswith(suf):
            return label[:-len(suf)]
    return label


def _watcher_sentence(s: str) -> bool:
    return s.startswith(WATCHER_PREFIXES)


def board_entries(boards: dict, machine: str) -> list[tuple[str, str, str, str, str]]:
    """watch-boards.json -> [(base kennung, typ, thema, text, herkunft)]. A session with a board of
    its own and a watcher board: the newer one counts per line."""
    herk = "voicehook-agent · Board einer Agenten-Session"
    by_session: dict[str, list[dict]] = {}
    for label, e in boards.items():
        if isinstance(label, str) and isinstance(e, dict) and isinstance(e.get("b"), dict):
            by_session.setdefault(_clean(_session_of(label)), []).append(e)
    out: list[tuple[str, str, str, str, str]] = []
    for session in sorted(by_session):
        if not session:
            continue
        es = sorted(by_session[session], key=lambda e: float(e.get("at") or 0))
        project = ""
        status: tuple[str, str, float] | None = None
        lines: dict[str, tuple[str, str, float]] = {}
        for e in es:
            b, at = e["b"], float(e.get("at") or 0)
            meta = b.get("meta") if isinstance(b.get("meta"), dict) else {}
            project = _clean(b.get("project")) or project
            own = _clean(e.get("own"))
            doing = _clean(b.get("doing"))
            if own and not _watcher_sentence(own):
                status = (own, _faq_text(meta.get("doing")) if own == doing else "", float(e.get("own_at") or at))
            elif doing and not _watcher_sentence(doing):
                status = (doing, _faq_text(meta.get("doing")), at)
            for slot, word in (("open", "Offen"), ("done", "Erledigt")):
                items = b.get(slot) if isinstance(b.get(slot), list) else []
                metas = meta.get(slot) if isinstance(meta.get(slot), list) else []
                for i, line in enumerate(items):
                    t = _clean(line)
                    if t:
                        lines[t] = (word, _faq_text(metas[i] if i < len(metas) else None), at)
        thema = f"{project} · {session}" if project else session
        if status:
            doing, extra, at = status
            text = f"Stand {_day(at)} von {session}: {doing}".replace("Stand  von", "Stand von")
            out.append((kennung(machine, T_STATUS, session), T_STATUS, thema,
                        f"{text} {extra}".strip(), herk))
        for t in sorted(lines):
            word, extra, at = lines[t]
            out.append((kennung(machine, T_AUFGABE, session, t), T_AUFGABE, thema,
                        f"{word} ({_day(at)}): {t} {extra}".strip(), herk))
    return out


def question_entries(state: dict, machine: str) -> list[tuple[str, str, str, str, str]]:
    """board-state.json -> the sessions' own questions with options and answer."""
    herk = "voicehook-agent · Decision Board"
    sessions = state.get("sessions") if isinstance(state.get("sessions"), dict) else {}
    out = []
    for me in sessions.values():
        if not isinstance(me, dict) or not isinstance(me.get("qs"), dict):
            continue
        session = _clean(me.get("from") or me.get("name")) or "Agenten-Session"
        for dec_id, q in me["qs"].items():
            if not isinstance(q, dict) or not _clean(q.get("question")):
                continue
            text = f"Frage von {session}"
            if isinstance(q.get("number"), int) and not isinstance(q.get("number"), bool):
                text += f" (#{q['number']})"
            text += f": {_clean(q.get('question'))}"
            opts = [_clean(o) for o in q.get("options") or [] if _clean(o)]
            if opts:
                text += " Optionen: " + " / ".join(opts) + "."
            ans = _clean(q.get("answer"))
            text += f" Antwort: {ans}." if ans else " Noch ohne Antwort."
            out.append((kennung(machine, T_ENTSCHEIDUNG, str(dec_id)), T_ENTSCHEIDUNG, session, text, herk))
    return out


def _read_json(path: Path) -> dict:
    try:
        d = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return d if isinstance(d, dict) else {}


def collect(machine: str, root: Path | None = None) -> tuple[list[dict], list[dict]]:
    """(items to send, locally refused [{kennung, typ, thema, h, grund}]) from this machine's state.
    Only boards and questions of an OWN call (own_rooms) are sent; everything else, also an entry
    without a known room (older CLI), is refused locally as FOREIGN and listed."""
    root = root or vact.state_root()
    own = own_rooms(root)
    boards = _read_json(root / "watch-boards.json")
    mine = {k: v for k, v in boards.items() if isinstance(v, dict) and str(v.get("room") or "") in own}
    other = {k: v for k, v in boards.items() if k not in mine}
    bstate = _read_json(root / "board-state.json")
    sessions = bstate.get("sessions") if isinstance(bstate.get("sessions"), dict) else {}
    q_mine = {k: v for k, v in sessions.items() if isinstance(v, dict) and str(v.get("room") or "") in own}
    q_other = {k: v for k, v in sessions.items() if k not in q_mine}
    entries = [(e, "") for e in board_entries(mine, machine) + question_entries({"sessions": q_mine}, machine)]
    entries += [(e, FOREIGN) for e in board_entries(other, machine)
                + question_entries({"sessions": q_other}, machine)]
    items: list[dict] = []
    refused: list[dict] = []
    seen: set[str] = set()
    for (base, typ, thema, text, herk), why in entries:
        if base in seen:
            continue
        seen.add(base)
        if not why and has_secret(f"{thema} {text}"):
            why = "lokal aussortiert: Text enthält ein Muster für Geheimwerte"
        if why:
            h = hashlib.sha256(f"{typ}\x1f{thema}\x1f{text}".encode()).hexdigest()[:24]
            refused.append({"kennung": base, "typ": typ, "thema": fit_thema(thema), "h": h, "grund": why})
            continue
        items.extend(expand(base, typ, thema, text, herk))
    return items, refused


def item_hash(it: dict) -> str:
    raw = "\x1f".join(str(it.get(k) or "") for k in ("typ", "thema", "text", "herkunft"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


def base_of(k: str) -> str:
    m = re.match(r"^(vha\.[a-z]+\.[0-9a-f]{20})(?:-t\d+)?$", k)
    return m.group(1) if m else k


def portions(items: list, size: int = IMPORT_MAX) -> list[list]:
    return [items[i:i + size] for i in range(0, len(items), size)]


# --------------------------------------------------------------------------- #
# own calls (~/.voicehook/wissen-own-rooms.json, 0600)
# --------------------------------------------------------------------------- #
def mark_own_room(room: object, now: float | None = None) -> None:
    """This room is a call of the owner's OWN account, proven by a server signal: the caretaker
    got an owner credential for a call of its device's account (/api/device/calls), or a join's
    signed LiveKit token carries vh.owner_agent=1 (agentkey.owner_granted). Never raises."""
    r = str(room or "").strip()
    if not r:
        return
    with contextlib.suppress(Exception):
        t = time.time() if now is None else now
        d = _read_json(vact.state_root() / OWN_NAME)
        d = {k: v for k, v in d.items() if isinstance(v, (int, float))}
        d.pop(r, None)
        d[r] = t
        d = dict(list(d.items())[-OWN_KEEP:])
        vact._private_dir(vact.state_root())
        vact._write_private(vact.state_root() / OWN_NAME, json.dumps(d))


def own_rooms(root: Path | None = None) -> set[str]:
    return {k for k in _read_json((root or vact.state_root()) / OWN_NAME) if k}


# --------------------------------------------------------------------------- #
# state (~/.voicehook/wissen-sync.json, 0600)
# --------------------------------------------------------------------------- #
def state_path() -> Path:
    return vact.state_root() / STATE_NAME


def load_state() -> dict:
    st = _read_json(state_path())
    for k in ("sent", "rejected", "parts", "totals", "verworfen"):
        if not isinstance(st.get(k), dict):
            st[k] = {}
    if not isinstance(st.get("machine"), str) or not st["machine"]:
        st["machine"] = secrets.token_hex(12)
    return st


def save_state(st: dict) -> None:
    vact._private_dir(vact.state_root())
    sent = st.get("sent") or {}
    if len(sent) > HASHES_KEEP:
        st["sent"] = dict(list(sent.items())[-HASHES_KEEP:])
    vact._write_private(state_path(), json.dumps(st, ensure_ascii=False))


@contextlib.contextmanager
def _try_lock():
    """Non-blocking lock: (True) this process may sync now, (False) another one does."""
    vact._private_dir(vact.state_root())
    fd = os.open(vact.state_root() / LOCK_NAME, os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        try:
            import fcntl
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            got = True
        except ImportError:
            got = True
        except OSError:
            got = False
        yield got
    finally:
        os.close(fd)


# --------------------------------------------------------------------------- #
# server
# --------------------------------------------------------------------------- #
class Auth:
    def __init__(self, kind: str, base: str, token: str) -> None:
        self.kind, self.base, self._token = kind, base.rstrip("/"), token

    def token(self) -> str:
        return self._token

    def __repr__(self) -> str:   # never the token
        return f"Auth({self.kind}, {self.base})"


def find_auth(env=None) -> Auth | None:
    """Device token (`connect`) first, else VOICEHOOK_AGENT_KEY for a trusted host."""
    from . import agentkey as vkey
    from . import device as vdev
    env = os.environ if env is None else env
    dev = vdev.load_device()
    if dev is not None:
        try:
            base = str(dev.get("base") or "").rstrip("/") or vdev.api_base(env)
        except vdev.DeviceError:
            base = ""
        if base:
            return Auth("device", base, str(dev["device_token"]))
    key = vkey.get(warn=False)
    if key:
        base = str(env.get("VOICEHOOK_API_BASE") or env.get(vdev.ENV_API) or vdev.DEFAULT_API).strip().rstrip("/")
        if vkey.trusted(base)[0]:
            return Auth("agent-key", base, key)
    return None


def _http(method: str, url: str, body: dict | None, token: str) -> tuple[int, dict]:
    from . import device as vdev
    return vdev.http_request(method, url, body, token, HTTP_TIMEOUT_S)


def _err(status: int, out: dict) -> str:
    e = _norm(out.get("error")) or "http_error"
    d = _norm(out.get("detail"))[:160]
    return f"HTTP {status} {e}" + (f": {d}" if d else "")


# --------------------------------------------------------------------------- #
# sync
# --------------------------------------------------------------------------- #
def sync(auth: Auth | None, *, http=None, root: Path | None = None, send_all: bool = False,
         dry_run: bool = False, clock=time.time, claude_root: Path | None = None) -> dict:
    """Collect, compare with the hashes of the last run, send what changed in portions.
    Returns the report (counts, refusals with reasons, duration); updates the state file
    unless dry_run."""
    http = http or _http
    t0 = clock()
    st = load_state()
    items, local = collect(st["machine"], root)
    sent, rejected, parts = st["sent"], st["rejected"], st["parts"]
    dropped = st["verworfen"]   # kennung -> {h, art}: the server dropped it (kind off in the settings)
    # settings asked only while something waits as dropped or a local transcript could go (15.12.)
    from . import wissentranskript as vwt
    cand = bool(vwt.main_sessions(clock(), claude_root)) if auth is not None else False
    settings, frei = (settings_read(auth, http) if auth is not None and (cand or (dropped and not dry_run))
                      else (None, False))
    off = None if dry_run or settings is None or not dropped else {a for a, on in settings.items() if on is False}
    # #1236: transkripte gilt nur als an, wenn der Server zusätzlich arten_frei meldet
    t_on = bool(settings) and settings.get("transkripte") is True and frei
    tstats = vwt.new_stats()
    t_files = st.get("transkript_dateien") if isinstance(st.get("transkript_dateien"), dict) else {}
    t_read: dict[str, list] = {}
    if t_on:
        # Art transkript: bereinigt (scrub.py) vor dem Senden; kein has_secret-Filter (der träfe Pfade)
        for base, typ, thema, text, herk in vwt.entries(st["machine"], clock(), claude_root, stats=tstats,
                                                        skip=None if send_all else t_files, read=t_read):
            items.extend(expand(base, typ, thema, text, herk))
    meta = {it["kennung"]: (it["typ"], it["thema"]) for it in items}
    meta.update({r["kennung"]: (r["typ"], r["thema"]) for r in local})
    todo, still_refused, same, still_dropped = [], 0, 0, 0
    for it in items:
        h = item_hash(it)
        if not send_all and sent.get(it["kennung"]) == h:
            same += 1
            continue
        d = dropped.get(it["kennung"])
        if not send_all and isinstance(d, dict) and d.get("h") == h and (off is None or d.get("art") in off):
            still_dropped += 1     # unchanged and its kind still off: sent again once it is on
            continue
        r = rejected.get(it["kennung"])
        if not send_all and isinstance(r, dict) and r.get("h") == h:
            still_refused += 1
            continue
        todo.append((it, h))
    local_new = []
    for r in local:
        old = rejected.get(r["kennung"])
        if not send_all and isinstance(old, dict) and old.get("h") == r["h"]:
            still_refused += 1
        else:
            local_new.append(r)
    new_parts: dict[str, int] = {}
    for it in items:
        b = base_of(it["kennung"])
        new_parts[b] = new_parts.get(b, 0) + 1
    obsolete = {b: [f"{b}-t{i}" for i in range(max(2, new_parts[b] + 1), n + 1)]
                for b, n in parts.items() if isinstance(n, int) and b in new_parts and n > new_parts[b]}
    rep = {"ok": True, "auth": auth.kind if auth else "", "eintraege": len(items),
           "geaendert": len(todo), "unveraendert": same,
           "gesendet": 0, "neu": 0, "aktualisiert": 0, "bereinigt": 0, "portionen": 0, "teile_geloescht": 0,
           "abgelehnt": [], "lokal_aussortiert": [{k: v for k, v in r.items() if k != "h"} for r in local_new],
           "weiter_abgelehnt": still_refused, "typen": _count(it["typ"] for it in items),
           "verworfen": 0, "verworfen_grund": "", "verworfen_je_art": {}, "weiter_verworfen": still_dropped,
           "fremder_call": sum(1 for r in local_new if r["grund"] == FOREIGN),
           "transkripte": "an" if t_on else "aus", "ausgelassen": dict(tstats["ausgelassen"]),
           "transkript": {k: v for k, v in tstats.items() if k != "ausgelassen"} if t_on else {}}
    if dry_run:
        rep["dry_run"] = True
        rep["vorschau"] = [{k: it[k] for k in ("kennung", "typ", "thema")} | {"zeichen": len(it["text"])}
                           for it, _h in todo[:20]]
        rep["dauer_s"] = round(clock() - t0, 3)
        return rep
    for r in local_new:
        rejected[r["kennung"]] = {"h": r["h"], "grund": r["grund"]}
        sent.pop(r["kennung"], None)
    if auth is None:
        rep.update(ok=False, fehler="kein Schlüssel: `voicehook-agent connect` oder VOICEHOOK_AGENT_KEY")
    else:
        for chunk in portions(todo):
            status, out = http("POST", f"{auth.base}/api/wissen/import",
                               {"items": [it for it, _h in chunk]}, auth.token())
            if status != 200 or out.get("ok") is False:
                rep.update(ok=False, fehler=_err(status, out))
                break
            rep["portionen"] += 1
            rep["gesendet"] += len(chunk)
            rep["neu"] += int(out.get("neu") or 0)
            rep["aktualisiert"] += int(out.get("aktualisiert") or 0)
            with contextlib.suppress(TypeError, ValueError):
                rep["bereinigt"] += int(out.get("bereinigt") or 0)   # #1236: Ersetzungen am Server
            refused = {}
            for a in out.get("abgelehnt") or []:
                if isinstance(a, dict):
                    refused[str(a.get("kennung") or "")] = _norm(a.get("grund")) or "ohne Grund"
            je_art = out.get("verworfen_je_art") if isinstance(out.get("verworfen_je_art"), dict) else {}
            for art, n in je_art.items():
                try:
                    rep["verworfen_je_art"][str(art)] = rep["verworfen_je_art"].get(str(art), 0) + int(n)
                except (TypeError, ValueError):
                    continue
            try:
                rep["verworfen"] += int(out.get("verworfen") or 0)
            except (TypeError, ValueError):
                pass
            if _norm(out.get("verworfen_grund")):
                rep["verworfen_grund"] = _norm(out.get("verworfen_grund"))[:200]
            # server #1232: the dropped entries by kennung; an older server only counts them per kind
            ks = out.get("verworfen_kennungen")
            gone = {str(k) for k in ks} if isinstance(ks, list) else None
            for it, h in chunk:
                k = it["kennung"]
                sent.pop(k, None)
                dropped.pop(k, None)
                art = art_of(it["typ"])
                if (k in gone) if gone is not None else (art and art in je_art):
                    dropped[k] = {"h": h, "art": art}    # never "sent": goes again once the kind is on
                elif k in refused:
                    rejected[k] = {"h": h, "grund": refused[k]}
                else:
                    sent[k] = h
                    rejected.pop(k, None)
            for k, g in refused.items():
                typ, thema = meta.get(k, ("", ""))
                rep["abgelehnt"].append({"kennung": k, "typ": typ, "thema": thema, "grund": g})
    if rep["ok"] and auth is not None:
        for b, ks in obsolete.items():
            ok = True
            for k in ks:
                status, out = http("DELETE", f"{auth.base}/api/wissen?kennung={quote(k)}", None, auth.token())
                if status == 200:
                    rep["teile_geloescht"] += int(out.get("deleted") or 0)
                    sent.pop(k, None)
                    rejected.pop(k, None)
                else:
                    ok = False
            if ok:
                parts[b] = new_parts[b]
        for b, n in new_parts.items():
            if b not in obsolete:
                parts[b] = n
        st["parts"] = {b: n for b, n in parts.items() if n > 1}
    for k in [k for k in rejected if k not in meta]:
        rejected.pop(k, None)     # its source line is gone locally: nothing will send it again
    for k in [k for k in dropped if k not in meta]:
        dropped.pop(k, None)
    if t_read:
        # eine Datei gilt als erledigt, wenn jede ihrer Einträge (alle Teile) gesendet ist; dann wird
        # sie erst wieder gelesen, wenn sie sich ändert
        by_base: dict[str, list[str]] = {}
        for it in items:
            by_base.setdefault(base_of(it["kennung"]), []).append(it["kennung"])
        for fk, (sig, bases) in t_read.items():
            if all(k in sent for b in bases for k in by_base.get(b, ())):
                t_files[fk] = sig
            else:
                t_files.pop(fk, None)
        st["transkript_dateien"] = dict(list(t_files.items())[-5000:])
    rep["dauer_s"] = round(clock() - t0, 3)
    tot = st["totals"]
    for k in ("gesendet", "neu", "aktualisiert", "bereinigt"):
        tot[k] = int(tot.get(k) or 0) + rep[k]
    tot["abgelehnt"] = int(tot.get("abgelehnt") or 0) + len(rep["abgelehnt"])
    tot["lokal_aussortiert"] = int(tot.get("lokal_aussortiert") or 0) + len(local_new)
    st["at"] = clock()
    tot["verworfen"] = int(tot.get("verworfen") or 0) + rep["verworfen"]
    last = {k: v for k, v in rep.items() if k not in ("abgelehnt", "lokal_aussortiert")}
    last.update(at=st["at"], abgelehnt=len(rep["abgelehnt"]), lokal_aussortiert=len(local_new))
    st["last"] = last
    st["refused_reasons"] = [{"kennung": k, "typ": meta.get(k, ("", ""))[0], "thema": meta.get(k, ("", ""))[1],
                              "grund": v.get("grund", "")}
                             for k, v in list(rejected.items())[-REJECTED_SHOW:] if isinstance(v, dict)]
    save_state(st)
    return rep


def _count(values) -> dict:
    out: dict[str, int] = {}
    for v in values:
        out[v] = out.get(v, 0) + 1
    return out


def due(now: float, env=None, state: dict | None = None) -> bool:
    n = interval_min(env)
    if n <= 0:
        return False
    st = state if state is not None else _read_json(state_path())
    try:
        last = float(st.get("at") or st.get("tried_at") or 0)
    except (TypeError, ValueError):
        last = 0.0
    return now - last >= n * 60


def maybe_sync(now: float | None = None, *, log=None, env=None, http=None, force: bool = False) -> dict | None:
    """The automatic run of the watchers: at most every VOICEHOOK_WISSEN_SYNC_MIN minutes, only
    with a key, never raises. Returns the report when it ran, else None. `log(event, **counts)`
    gets counts and reasons only, never a text. force (a crawl request from the Gedächtnis page):
    now, without waiting for the interval; VOICEHOOK_WISSEN_SYNC_MIN=0 still means off."""
    try:
        now = time.time() if now is None else now
        if not (force and interval_min(env) > 0) and not due(now, env):
            return None
        with _try_lock() as got:
            if not got or not (force or due(now, env)):
                return None
            auth = find_auth(env)
            if auth is None:
                _mark_tried(now)
                return None
            announce_once(log)
            rep = sync(auth, http=http, clock=time.time)
            if not rep.get("ok"):
                _mark_tried(now)
            if log is not None:
                log("wissen", ok=int(bool(rep.get("ok"))), eintraege=rep["eintraege"],
                    gesendet=rep["gesendet"], neu=rep["neu"], aktualisiert=rep["aktualisiert"],
                    bereinigt=rep.get("bereinigt", 0),
                    abgelehnt=len(rep["abgelehnt"]), lokal=len(rep["lokal_aussortiert"]),
                    fremd=rep["fremder_call"], verworfen=rep.get("verworfen", 0),
                    verworfen_je_art=_kinds_text(rep.get("verworfen_je_art")),
                    gruende=";".join(sorted({a["grund"] for a in rep["abgelehnt"]}))[:200],
                    transkripte=rep.get("transkripte", "aus"), **_transkript_counts(rep),
                    fehler=str(rep.get("fehler") or "")[:120], ms=int(rep["dauer_s"] * 1000))
            return rep
    except Exception:  # noqa: BLE001  never break a watcher
        return None


def announce_once(log=None, err=None) -> bool:
    """Review Bruno (Art. 25 DSGVO): the FIRST automatic run per installation says once, visibly,
    what goes where and how to turn it off / delete it: stderr (journal of the daemon, terminal of
    a watcher) and a line in the watcher's log. Marker NOTICE_NAME (0600) in the state dir; True
    when it was shown now. Never raises."""
    import sys
    path = vact.state_root() / NOTICE_NAME
    try:
        if path.exists():
            return False
        vact._private_dir(vact.state_root())
        vact._write_private(path, json.dumps({"at": time.time()}))
    except Exception:  # noqa: BLE001
        return False
    with contextlib.suppress(Exception):
        print(NOTICE, file=err or sys.stderr, flush=True)
    if log is not None:
        with contextlib.suppress(Exception):
            log("wissen-hinweis", an=1, was="status+aufgaben+entscheidungen eigener Calls",
                aus="VOICEHOOK_WISSEN_SYNC_MIN=0", loeschen="voicehook-agent wissen forget")
    return True


def _mark_tried(now: float) -> None:
    """No key or an error: wait one interval before the next attempt (no hammering)."""
    with contextlib.suppress(Exception):
        st = load_state()
        st["tried_at"] = now
        st["at"] = now
        save_state(st)


def server_stats(auth: Auth, http=None) -> tuple[int, dict]:
    return (http or _http)("GET", f"{auth.base}/api/wissen", None, auth.token())


def forget(auth: Auth, http=None) -> tuple[int, dict]:
    """Delete everything of this source (the key / device) on the server; reset the local hashes."""
    status, out = (http or _http)("DELETE", f"{auth.base}/api/wissen", None, auth.token())
    if status == 200:
        st = load_state()
        st["sent"], st["rejected"], st["parts"], st["refused_reasons"] = {}, {}, {}, []
        st["transkript_dateien"] = {}
        st["verworfen"] = {}
        save_state(st)
    return status, out


# --------------------------------------------------------------------------- #
# crawl: sync, then a search over the account's knowledge
# --------------------------------------------------------------------------- #
SEARCH_PATH = "/api/wissen/suche"   # not on the server yet (Ravi, Teil A); 404/405 = "offen"
SEARCH_LIMIT = 10                   # server wissen.suchen caps at 10
QUERY_MAX = 300


def search(auth: Auth, query: str, limit: int = 5, http=None) -> dict:
    """GET /api/wissen/suche?q=&limit= with the same key as the sync. {status: "ok", treffer}
    | {status: "offen", grund} (server without the route) | {status: "fehler", grund}.
    A hit carries kennung, typ, thema, text, herkunft, guete as the server sends them."""
    from urllib.parse import urlencode
    q = " ".join(str(query or "").split())[:QUERY_MAX]
    lim = max(1, min(int(limit), SEARCH_LIMIT))
    status, out = (http or _http)("GET", f"{auth.base}{SEARCH_PATH}?{urlencode({'q': q, 'limit': lim})}",
                                  None, auth.token())
    if status in (404, 405):
        return {"status": "offen", "grund": f"Server hat noch keine Such-Route ({SEARCH_PATH}, HTTP {status})"}
    if status != 200:
        return {"status": "fehler", "grund": _err(status, out)}
    hits = out.get("treffer")
    keep = ("kennung", "typ", "thema", "text", "herkunft", "guete")
    treffer = [{k: h.get(k) for k in keep if k in h} for h in hits if isinstance(h, dict)] \
        if isinstance(hits, list) else []
    return {"status": "ok", "treffer": treffer}


# --------------------------------------------------------------------------- #
# kinds in the settings, crawl request of the Gedächtnis page (server voicehook-v4 #1232)
# --------------------------------------------------------------------------- #
# server wissen_zaehler.ART_TYPEN (#1232): which entry typ belongs to which kind of the settings; used
# only to see whether a dropped entry's kind is still off (and for an older server without verworfen_kennungen)
ART_TYPEN = {"boards": ("status", "aufgabe"), "fragen": ("entscheidung",), "transkripte": ("transkript",)}
CRAWL_PATH = "/api/wissen/crawl"
SETTINGS_PATH = "/api/wissen/einstellungen"


def art_of(typ: object) -> str:
    t = str(typ or "").strip().lower()
    return next((a for a, typen in ART_TYPEN.items() if t in typen), "")


def settings_read(auth: Auth, http=None) -> tuple[dict | None, bool]:
    """(settings {boards, fragen, transkripte: bool} | None when unknown, arten_frei) from
    GET /api/wissen/einstellungen (server voicehook-v4 #1232 / #1236). arten_frei is True only when
    the server says so. Never raises."""
    try:
        status, out = (http or _http)("GET", f"{auth.base}{SETTINGS_PATH}", None, auth.token())
    except Exception:  # noqa: BLE001
        return None, False
    if status != 200 or not isinstance(out, dict):
        return None, False
    vals = out.get("einstellungen")
    return ({str(a): on for a, on in vals.items()} if isinstance(vals, dict) else None,
            out.get("arten_frei") is True)


def kinds_settings(auth: Auth, http=None) -> dict | None:
    """The account's settings {boards, fragen, transkripte: bool}, None when unknown. Never raises."""
    return settings_read(auth, http)[0]


def kinds_off(auth: Auth, http=None) -> set[str] | None:
    """The kinds switched off in the account's settings, None when unknown. Never raises."""
    vals = kinds_settings(auth, http)
    return None if vals is None else {a for a, on in vals.items() if on is False}


def crawl_requested(auth: Auth, http=None) -> tuple[int, bool]:
    """GET /api/wissen/crawl: (status, True once per request from the Gedächtnis page). The server
    marks the request as fetched with this answer."""
    status, out = (http or _http)("GET", f"{auth.base}{CRAWL_PATH}", None, auth.token())
    return status, bool(status == 200 and isinstance(out, dict) and out.get("crawl") is True)


def _transkript_counts(rep: dict) -> dict:
    """Only numbers of the transcript kind for the watcher's log line (never a text, path or hit)."""
    t = rep.get("transkript") if isinstance(rep.get("transkript"), dict) else {}
    ers = t.get("ersetzungen") if isinstance(t.get("ersetzungen"), dict) else {}
    return {"t_sessions": int(t.get("erfasst") or 0), "t_eintraege": int(t.get("eintraege") or 0),
            "t_gekuerzt": int(t.get("gekuerzt") or 0), "t_ersetzungen": sum(int(v) for v in ers.values()),
            "t_ausgelassen": _kinds_text(rep.get("ausgelassen"))}


def _kinds_text(je_art: object) -> str:
    return ",".join(f"{k}:{v}" for k, v in sorted(je_art.items())) if isinstance(je_art, dict) else ""
