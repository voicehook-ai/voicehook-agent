"""Delta searches the owner's local chat index (0.38.0): the join answers `delta.chatsuche`.

Delta (the voicebot, server worker) cannot reach a search tool on the owner's machine. The
owner's main agent join (VOICEHOOK_AGENT_KEY, signed vh.owner_agent=1, WebRTC) is in the room,
so the worker asks it over the LiveKit data channel and waits a few seconds:

    worker -> join   topic `delta.chatsuche`         {"id": "<hex>", "q": "<question>", "bereich"?: "<area>"}
    join -> worker   topic `delta.chatsuche_result`  {"id", "ok": true, "treffer": [{bereich, zeit, head, text}]}
                                                     {"id", "ok": false, "grund": "<code>"}

The search itself is an OPTIONAL local program (a private chat index, not part of this package):
VOICEHOOK_CHATSUCHE_BIN names it. It must print a JSON list of objects with `ts`, `head`, `text`
(and may add more fields, which are dropped). Without a usable program the answer is
`nicht_eingerichtet`.

Hard rules (security review):
* Areas only from the fixed list ERLAUBTE_BEREICHE (Oliver 11.12. to Bruno: "ja der darf alles
  suchen") plus `alle` = exactly the allowed ones; default `alle`. Any other value (e.g. `privat`,
  never in the index) is refused with `bereich_unzulaessig`, never passed on. `alle` with every
  known area allowed is ONE run with the program's own `--bereich alle` (= these four areas);
  with fewer allowed areas it runs the program once per allowed area.
* argv list, no shell; the question (untrusted, from speech) is cut to Q_MAX characters and is
  exactly ONE argument after `--`. Timeout RUN_TIMEOUT_S.
* The program is started only if it is a regular file (symlinks resolved, the target is
  checked), owned by the current user and not writable by group or others; checked with
  os.stat before EVERY run. Otherwise `nicht_eingerichtet`, the reason in the log, never a path.
* Back go only excerpts (TEXT_MAX characters, at most HITS_MAX hits), time and head; no session
  ids, no paths, no full messages, no other fields.
* Only to the worker (LiveKit agent kind), only from a join that is the owner's main agent.
* The log gets counts and reason codes only, never the question or a hit.

stdlib only.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import stat
import sys
import time

from . import activity as vact

TOPIC = "delta.chatsuche"
RESULT_TOPIC = "delta.chatsuche_result"
ENV_BIN = "VOICEHOOK_CHATSUCHE_BIN"
DEFAULT_BIN = "~/org/chatindex/chatsuche"
# Areas Delta may choose, confirmed by Oliver directly to Bruno (security) on 11.12.: "ja der darf
# alles suchen". Never beyond BEKANNTE_BEREICHE; "privat" is never allowed (not in the index).
ERLAUBTE_BEREICHE: tuple[str, ...] = ("voicehook", "salesengine", "org", "unzugeordnet")
BEKANNTE_BEREICHE = ("voicehook", "salesengine", "org", "unzugeordnet")   # = the program's `alle`
ALL = "alle"                   # = every allowed area, default without an area
Q_MAX = 200
TEXT_MAX = 300
HEAD_MAX = 60
HITS_MAX = 8
RUN_TIMEOUT_S = 2.5            # the worker waits ~3 s in total
OUT_MAX_BYTES = 512 * 1024     # more output than this is not a valid answer
RC_LOCKED = 3                  # the program refuses this caller (it decides by itself who asks)
CLI_TIMEOUT_S = 15.0           # `voicehook-agent suche`: a person or agent waits, not a voice turn
LOG_NAME = "chatsuche.log"
LOG_MAX_BYTES = 64 * 1024
_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_CTRL = re.compile(r"[\x00-\x1f\x7f]")
# path-like words in an excerpt: home paths, ~/..., absolute paths with two or more parts
_PATH = re.compile(r"(?:~|/home/[^/\s]+|/Users/[^/\s]+)(?:/[^\s\"'`)\]]*)?|(?<![\w.:/])(?:/[\w.@-]+){2,}/?")
# Claude Code project folder names as head ("-home-<user>-<repo>"): keep only the repo part
_DIR_HEAD = re.compile(r"^-(?:home|Users)-[^-]+-")

_busy = asyncio.Lock()


def log(event: str, **kv: object) -> None:
    """One metadata line in ~/.voicehook/chatsuche.log (size-rotated); never question or hit."""
    with contextlib.suppress(Exception):   # logging never breaks the answer
        root = vact.state_root()
        vact._private_dir(root)
        path = root / LOG_NAME
        with contextlib.suppress(OSError):
            if path.stat().st_size > LOG_MAX_BYTES:
                os.replace(path, path.with_name(LOG_NAME + ".1"))
        parts = [time.strftime("%H:%M:%S"), event] + [f"{k}={str(v)[:40]}" for k, v in kv.items()]
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0), 0o600)
        with os.fdopen(fd, "a", encoding="utf-8") as f:
            f.write(" ".join(parts) + "\n")


def resolve_bin(env: dict | None = None) -> tuple[str | None, str]:
    """(resolved path, "ok") or (None, reason). Checked before every run (security review):
    regular file after resolving symlinks, owned by this user, not group/other-writable,
    executable. The reason never contains the path."""
    env = os.environ if env is None else env
    raw = (env.get(ENV_BIN) or "").strip() or DEFAULT_BIN
    try:
        real = os.path.realpath(os.path.expanduser(raw))
        st = os.stat(real)
    except (OSError, ValueError):
        return None, "fehlt"
    if not stat.S_ISREG(st.st_mode):
        return None, "keine_datei"
    if hasattr(os, "getuid") and st.st_uid != os.getuid():
        return None, "fremder_besitzer"
    if st.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
        return None, "fremd_beschreibbar"
    if not os.access(real, os.X_OK):
        return None, "nicht_ausfuehrbar"
    return real, "ok"


def clean_query(q: object) -> str:
    """Untrusted question: str only, control characters out, spaces collapsed, Q_MAX chars."""
    if not isinstance(q, str):
        return ""
    return " ".join(_CTRL.sub(" ", q).split())[:Q_MAX].strip()


def allowed() -> tuple[str, ...]:
    """ERLAUBTE_BEREICHE, never beyond the known areas (read at call time)."""
    return tuple(a for a in ERLAUBTE_BEREICHE if a in BEKANNTE_BEREICHE)


def areas(bereich: object) -> tuple[str, ...] | None:
    """Requested area -> the areas to search (None: not allowed). Missing/empty = `alle`."""
    ok = allowed()
    if bereich is None or bereich == "":
        return ok or None
    if not isinstance(bereich, str):
        return None
    b = bereich.strip().lower()
    if b == ALL:
        return ok or None
    return (b,) if b in ok else None


def all_allowed() -> bool:
    """Every known area allowed: `alle` may go to the program as its own `--bereich alle`."""
    return set(allowed()) == set(BEKANNTE_BEREICHE)


def argv(binary: str, area: str, q: str) -> list[str]:
    """One allowed area (or `alle` when every known area is allowed), fixed count, JSON; the
    question is ONE argument after `--` (never an option)."""
    if area not in allowed() and not (area == ALL and all_allowed()):
        raise ValueError("area not allowed")
    return [binary, "--bereich", area, "-n", str(HITS_MAX), "--json", "--", q]


def _cut(s: str, n: int) -> str:
    s = " ".join(s.split())
    return s if len(s) <= n else s[: n - 1].rstrip() + "…"


def clean_head(head: object) -> str:
    h = _CTRL.sub(" ", head if isinstance(head, str) else "")
    h = _DIR_HEAD.sub("", h.strip())
    return _cut(_PATH.sub("<pfad>", h), HEAD_MAX)


def clean_text(text: object) -> str:
    t = _CTRL.sub(" ", text if isinstance(text, str) else "")
    return _cut(_PATH.sub("<pfad>", t), TEXT_MAX)


def parse(out: bytes | str, area: str) -> list[dict]:
    """The program's JSON list for ONE area -> at most HITS_MAX {bereich, zeit, head, text, _score};
    rows of another area (if the program names one) and rows without text are dropped; other
    fields never pass (`_score` is only for merging and is removed before sending)."""
    if isinstance(out, bytes):
        out = out.decode("utf-8", "replace")
    try:
        rows = json.loads(out)
    except ValueError:
        return []
    if not isinstance(rows, list):
        return []
    hits: list[dict] = []
    for r in rows:
        if not isinstance(r, dict):
            continue
        row_area = r.get("bereich") if area == ALL else area
        if (area == ALL and row_area not in allowed()) or ("bereich" in r and r.get("bereich") != row_area):
            continue
        text = clean_text(r.get("text"))
        if not text:
            continue
        zeit = r.get("ts") if isinstance(r.get("ts"), str) else ""
        score = r.get("score")
        score = float(score) if isinstance(score, (int, float)) and not isinstance(score, bool) else 0.0
        hits.append({"bereich": row_area, "zeit": _CTRL.sub(" ", zeit)[:16], "head": clean_head(r.get("head")),
                     "text": text, "_score": score})
        if len(hits) >= HITS_MAX:
            break
    return hits


async def _one(binary: str, area: str, query: str, timeout: float) -> tuple[str, list[dict]]:
    """One program run for one area: ("ok", hits) or (reason, [])."""
    try:
        proc = await asyncio.create_subprocess_exec(
            *argv(binary, area, query), stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
    except OSError:
        return "fehler", []
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout)
    except asyncio.TimeoutError:
        with contextlib.suppress(ProcessLookupError, OSError):
            proc.kill()
        with contextlib.suppress(ProcessLookupError, OSError):
            await proc.wait()
        return "timeout", []
    if proc.returncode == RC_LOCKED:
        return "gesperrt", []
    if proc.returncode != 0 or len(out) > OUT_MAX_BYTES:
        return "fehler", []
    return "ok", parse(out, area)


async def run(q: object, bereich: object = None, *, env: dict | None = None,
              timeout: float = RUN_TIMEOUT_S) -> dict:
    """Search once: {"ok": True, "treffer": [...]} or {"ok": False, "grund": code}."""
    wanted = areas(bereich)
    if wanted is None:
        log("abgelehnt", grund="bereich_unzulaessig")
        return {"ok": False, "grund": "bereich_unzulaessig"}
    query = clean_query(q)
    if not query:
        return {"ok": False, "grund": "leere_frage"}
    binary, why = resolve_bin(env)
    if binary is None:
        log("nicht_eingerichtet", grund=why)
        return {"ok": False, "grund": "nicht_eingerichtet"}
    if _busy.locked():
        return {"ok": False, "grund": "beschaeftigt"}
    async with _busy:
        t0 = time.monotonic()
        plan = (ALL,) if set(wanted) == set(BEKANNTE_BEREICHE) else wanted
        runs = await asyncio.gather(*(_one(binary, a, query, timeout) for a in plan))
        ms = int((time.monotonic() - t0) * 1000)
        bad = [why for why, _ in runs if why != "ok"]
        if "gesperrt" in bad:   # a refusal is never "no hits" and never a partial answer
            log("gesperrt", ms=ms)
            return {"ok": False, "grund": "gesperrt"}
        if len(bad) == len(runs):
            grund = "timeout" if "timeout" in bad else "fehler"
            log(grund, bereiche=len(wanted), ms=ms)
            return {"ok": False, "grund": grund}
        hits = sorted((h for _, hs in runs for h in hs), key=lambda h: h["_score"])[:HITS_MAX]
        for h in hits:
            h.pop("_score", None)
        log("suche", bereiche=len(wanted), treffer=len(hits), fehler=len(bad), ms=ms)
        return {"ok": True, "treffer": hits}


def request_id(payload: object) -> str | None:
    """The worker's request id (or None: not a valid request)."""
    if not isinstance(payload, dict):
        return None
    rid = payload.get("id")
    return rid if isinstance(rid, str) and _ID_RE.match(rid) else None


async def answer(payload: object, owner_agent: bool | None, *, env: dict | None = None) -> dict | None:
    """The result packet for one `delta.chatsuche` request (None: invalid request, no answer).
    A join that is not the owner's main agent answers `kein_haupt_agent` and never searches."""
    rid = request_id(payload)
    if rid is None:
        return None
    if owner_agent is not True:
        return {"id": rid, "ok": False, "grund": "kein_haupt_agent"}
    res = await run(payload.get("q"), payload.get("bereich"), env=env)
    return {"id": rid, **res}


def encode(packet: dict) -> bytes:
    return json.dumps(packet, ensure_ascii=False).encode("utf-8")


# --- `voicehook-agent suche "<question>"` -------------------------------------------------

EXIT = {"leere_frage": 2, "gesperrt": 3, "nicht_eingerichtet": 4}   # everything else: 1
MESSAGE = {
    "leere_frage": "Leere Frage.",
    "gesperrt": "Gesperrt: Diese Sitzung darf nicht suchen. Das heißt nicht, dass es keine Treffer gibt.",
    "nicht_eingerichtet": f"Auf diesem Rechner ist keine Suche eingerichtet (${ENV_BIN}).",
    "timeout": "Die Suche hat zu lange gedauert.",
}


def cli_main(question: str, *, as_json: bool = False, env: dict | None = None) -> int:
    """Search on this machine and print the hits. The program is started as a child of the calling
    session (same working directory and environment), so it recognizes the caller by itself; there
    is no option to name another caller or area. Exit 0 searched (also without hits), 1 error,
    2 empty question, 3 refused, 4 not set up."""
    res = asyncio.run(run(question, env=env, timeout=CLI_TIMEOUT_S))
    if as_json:
        print(json.dumps(res, ensure_ascii=False), flush=True)
    if not res["ok"]:
        if not as_json:
            print(MESSAGE.get(res["grund"], "Die Suche ist fehlgeschlagen."), file=sys.stderr, flush=True)
        return EXIT.get(res["grund"], 1)
    if not as_json:
        for h in res["treffer"]:
            print(f"{h['zeit']} · {h['head']}\n   {h['text']}", flush=True)
        if not res["treffer"]:
            print("Keine Treffer.", flush=True)
    return 0
