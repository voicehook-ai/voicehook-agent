"""Kanban maintenance of the watcher (0.33.0, `Watcher.duty_kanban` in watch.py).

Per observable Claude Code session and tick: new user orders from the transcript become
cards (or sub-points) on the owner's Kanban, the card the session works on is set to
`in_arbeit`, decisions the session created are linked to it. Server routes (activity relay,
same bearer token): GET /tasks, POST /tasks, POST /tasks/{nr}/points|link|pick.

Only the human's own words are an order (Oliver 17.12.: the board filled up with messages
between agents, stored as his wording). What another session, a paste or an automat put into
the prompt makes no card (`human_text`); it stays visible with its reason in
`voicehook-agent watch --skipped`.

Privacy: order text goes only to the local model command and to the owner's own Kanban
(wording). Logs, errors and the skipped list carry labels, card numbers, counts and the place
in the local transcript, never text.

stdlib only; no import of watch.py (the watcher passes the model in).
"""
from __future__ import annotations

import contextlib
import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

from . import activity as vact
from . import relayops as vrelayops

CURSOR_NAME = "watch-kanban.json"
MAX_ORDERS_PER_TICK = 5
WORDING_MAX = 1500          # server limit of a wording (422 above)
TITLE_MAX = 80
POINT_MAX = 200             # server limit of a point
READ_MAX = 4 << 20          # bytes of a transcript read per tick
OLDER_S = 86400.0           # an order read later than this gets no card of its own (Oliver 17.12.)
OLDER_TITLE = "Ältere Sätze von dir"   # it goes as a dated point to this one card per session
BACKFILL_S = 43200.0        # first sight of a session: only orders of the last 12 h
CURSOR_KEEP = 40
OPEN_CARDS_MAX = 25
POINTS_SHOWN = 5
DONE_STATES = ("done", "erledigt", "fertig", "abgeschlossen")
LINK_TRIES = 3

_REMINDER = re.compile(r"<system-reminder>.*?</system-reminder>", re.DOTALL)
_SKIP_PREFIX = ("<command-", "<local-command", "<user-prompt-submit-hook", "<task-notification",
                "<bash-", "<ide_", "Caveat:", "[Request interrupted", "<system-reminder",
                # 0.35.8: no orders of the human (Kanban 09.11.: 45 message cards for one head)
                "<cross-session-message",                      # another session's message
                "This session is being continued from a previous conversation",  # compaction summary
                "[Fälligkeits-Wächter]", "[Fragen-Wächter]", "[Takt]", "Session-Watcher:",  # automats
                "[SYSTEM NOTIFICATION")
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+")
# Audit "Stille Caps" (Oliver 10.11.): what is no order is counted with its reason and logged by the
# watcher (watch.log `kanban ... skipped=N why=<reason>`, never the text). Reason per skip prefix:
SKIP_REASON = {"<cross-session-message": "message",
               "This session is being continued from a previous conversation": "compaction",
               "[Fälligkeits-Wächter]": "automat", "[Fragen-Wächter]": "automat", "[Takt]": "automat",
               "Session-Watcher:": "automat", "[SYSTEM NOTIFICATION": "automat",
               "[Request interrupted": "interrupted"}
WHY_SYSTEM = "system"         # command / hook / reminder output (all other skip prefixes)
WHY_SHORT = "short"           # one word ("ja", "ok"): an answer, no order
WHY_OLD = "old"               # older than the backfill window at first sight
WHY_OVERSIZED = "oversized"   # one transcript line longer than READ_MAX: skipped, cursor moves on
WHY_MESSAGE, WHY_PASTED, WHY_AUTOMAT, WHY_COMPACTION = "message", "pasted", "automat", "compaction"
WHY_TAG = "tag"               # starts with a [tag]: tools and other sessions sign like that
PASTE_LEFT_OUT = " [eingefügter Text ausgelassen]"   # visible on the card: there was more in the prompt
SKIPPED_NAME = "kanban-skipped.jsonl"
SKIPPED_MAX_BYTES = 256 * 1024
WORDING_CUT_MARK = " […]"     # end of a wording cut to WORDING_MAX (visible on the card)


def _count(stats: dict | None, why: str, n: int = 1) -> None:
    if stats is not None:
        stats[why] = stats.get(why, 0) + n


# --------------------------------------------------------------------------- #
# server calls (one place, faked in tests)
# --------------------------------------------------------------------------- #
def call(rel: dict, method: str, path: str, body: dict | None = None) -> tuple[int, dict]:
    """(status, json) of <relay>/<path>. RelayError on a network failure."""
    return vrelayops._http(rel, method, vrelayops.endpoint(rel, path), body, 15.0)


def get_cards(rel: dict, label: str) -> tuple[int, list[dict]]:
    st, out = call(rel, "GET", f"tasks?scope=all&from={quote(label, safe='')}")
    cards = out.get("cards") if isinstance(out.get("cards"), list) else []
    return st, [c for c in cards if isinstance(c, dict) and isinstance(c.get("nr"), int)]


def card_nr(out: dict) -> int | None:
    for src in (out, out.get("card"), out.get("task")):
        if isinstance(src, dict) and isinstance(src.get("nr"), int) and not isinstance(src["nr"], bool):
            return src["nr"]
    return None


def older_point(text: str, at: float) -> str:
    """One line of the collecting card: date and wording. A point holds POINT_MAX characters; a longer
    sentence ends in "…" there and stays whole as the card's order wording."""
    line = f"{datetime.fromtimestamp(at, timezone.utc).astimezone():%d.%m. %H:%M}: " + " ".join(vact.scrub(text).split())
    return line if len(line) <= POINT_MAX else line[:POINT_MAX - 1].rsplit(" ", 1)[0] + "…"


def add_older(rel: dict, label: str, nr: int | None, wording: str, at: float) -> tuple[int, int | None]:
    """Put one old order on the session's collecting card `nr` (made when missing or closed) ->
    (status, card). A wording that already is on an open card is not listed twice."""
    point = {"from": label, "text": older_point(wording, at), "wording": wording}
    if nr:
        st, _out = call(rel, "POST", f"tasks/{nr}/points", point)
        if st not in (404, 409):         # 404 / 409: that card is gone or closed, make a new one
            return st, nr
    st, out = call(rel, "POST", "tasks", {"from": label, "title": OLDER_TITLE, "wording": wording,
                                          "assignee": label, "state": "beauftragt"})
    new = card_nr(out) if st < 300 else None
    if not new or out.get("result") == "same":
        return st, None
    st, _out = call(rel, "POST", f"tasks/{new}/points", point)
    return st, new


def is_open(card: dict) -> bool:
    return str(card.get("state") or "").lower() not in DONE_STATES


# --------------------------------------------------------------------------- #
# cursor store (0600): per session key {tp, off, card, linked, tries, at}
# --------------------------------------------------------------------------- #
def _path() -> Path:
    return vact.state_root() / CURSOR_NAME


def load_all() -> dict:
    try:
        d = json.loads(_path().read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def load_cursor(key: str) -> dict | None:
    e = load_all().get(key)
    return e if isinstance(e, dict) else None


def save_cursor(key: str, cur: dict, now: float) -> None:
    try:
        d = load_all()
        d[key] = {**cur, "at": now}
        keep = sorted(((k, v) for k, v in d.items() if isinstance(v, dict)),
                      key=lambda kv: float(kv[1].get("at") or 0))[-CURSOR_KEEP:]
        vact._private_dir(vact.state_root())
        vact._write_private(_path(), json.dumps(dict(keep)))
    except Exception:  # noqa: BLE001, S110
        pass


# --------------------------------------------------------------------------- #
# transcript -> orders
# --------------------------------------------------------------------------- #
_PASTE = re.compile(r"<pasted_content\b[^>]*>.*?(?:</pasted_content[^>]*>|\Z)", re.DOTALL)
_TAG = re.compile(r"\[([^\]\n]{2,80})\]")
_WORD = r"[^\W\d_][\w.-]*"
_FROM_TO = re.compile(rf"(?:von\s+|from\s+)?({_WORD})\s*(?:\([^)\n]*\)\s*)?(?:an|to|→|->)\s+({_WORD})", re.IGNORECASE)
# Only the bare signature "Kian:", "Kian (nur gelesen):", "Von Kian:". "Kian soll …: …" is about Kian.
_SIGNED = re.compile(rf"(?:von\s+|from\s+)?({_WORD})\s*(?:\([^)\n]*\)\s*)?:", re.IGNORECASE)
HEAD_CHARS = 90               # a sender stands at the very start


def session_names(labels: list[str], own: str = "") -> set[str]:
    """Names other sessions sign with, from the session labels of this machine ("team › 🎨 Kian ·
    Head of Frontend" -> "kian"). Without the session's own name: "Kian: …" typed into Kian's
    session is the human addressing it."""
    def name(label: str) -> str:
        seg = re.split(r"\s*·\s*", str(label or "").rsplit("›", 1)[-1])[0]
        w = re.sub(r"[^\w\s.-]", "", seg).strip().casefold()
        return w if len(w) >= 3 and len(w.split()) == 1 else ""
    return {n for n in map(name, labels) if n} - {name(own)}


def local_labels() -> list[str]:
    """Labels of all sessions in this machine's registry."""
    try:
        st = json.loads((vact.state_root() / "relay-state.json").read_text(encoding="utf-8"))
        return [str(v["label"]) for v in st["sessions"].values() if isinstance(v, dict) and v.get("label")]
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return []


def human_text(d: dict, text: str, names: set[str] | frozenset = frozenset()) -> tuple[str, str]:
    """(the human's own words, "") or ("", reason). Only what the record or the first words prove
    is sorted out; in doubt it stays an order (no order of the human may get lost)."""
    if d.get("isCompactSummary"):
        return "", WHY_COMPACTION
    origin = d.get("origin")
    kind = origin.get("kind") if isinstance(origin, dict) else None
    if d.get("promptSource") == "sdk" or kind not in (None, "human"):
        return "", WHY_AUTOMAT
    own = _PASTE.sub(" ", text).strip()
    cut = own != text
    if cut and len(own.split()) < 2:
        return "", WHY_PASTED
    m = _TAG.match(own)
    if m and m.group(1).casefold() != "router":   # [Router] passes on the human's order
        return "", WHY_TAG
    head = re.sub(r"^\W+", "", own)[:HEAD_CHARS]
    m = _FROM_TO.match(head)
    if m and ":" in head and {m.group(1).casefold(), m.group(2).casefold()} & names:
        return "", WHY_MESSAGE
    m = _SIGNED.match(head)
    if m and m.group(1).casefold() in names:
        return "", WHY_MESSAGE
    return own + PASTE_LEFT_OUT if cut else own, ""


def note_skipped(label: str, tp: str, items: list[dict], now: float) -> None:
    """Remember what was sorted out: reason and place in the transcript, never the text."""
    if not items:
        return
    try:
        path = vact.state_root() / SKIPPED_NAME
        vact._private_dir(vact.state_root())
        with contextlib.suppress(OSError):
            if path.stat().st_size > SKIPPED_MAX_BYTES:
                os.replace(path, path.with_name(SKIPPED_NAME + ".1"))
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0), 0o600)
        with os.fdopen(fd, "a", encoding="utf-8") as f:
            for i in items:
                f.write(json.dumps({"at": i.get("at") or now, "label": label, "why": i["why"], "tp": tp,
                                    "off": i["off"]}, ensure_ascii=False) + "\n")
    except OSError:
        pass


def skipped_list(limit: int = 50) -> list[dict]:
    """Newest first: {at, label, why, text}. The text is read from the local transcript on demand
    ("" when that is gone)."""
    root = vact.state_root()
    lines: list[str] = []
    for n in (SKIPPED_NAME + ".1", SKIPPED_NAME):
        with contextlib.suppress(OSError):
            lines += (root / n).read_text(encoding="utf-8").splitlines()
    out = []
    for line in reversed(lines[-limit:]):
        try:
            e = json.loads(line)
        except ValueError:
            continue
        text = ""
        try:
            with open(e["tp"], "rb") as f:
                f.seek(int(e["off"]))
                text = order_text(json.loads(f.readline()))
        except (OSError, ValueError, KeyError, TypeError):
            pass
        out.append({"at": e.get("at"), "label": e.get("label"), "why": e.get("why"), "text": text})
    return out


def order_text(d: object, stats: dict | None = None) -> str:
    """The order text of one Claude Code transcript record, '' when it is not a user order
    (assistant, tool result, meta / sidechain message, system or hook output). `stats` counts
    the text parts of a user message that are skipped, per reason (SKIP_REASON, WHY_*)."""
    if not isinstance(d, dict) or d.get("type") != "user" or d.get("isMeta") or d.get("isSidechain"):
        return ""
    msg = d.get("message")
    content = msg.get("content") if isinstance(msg, dict) else None
    if isinstance(content, str):
        parts = [content]
    elif isinstance(content, list):
        if any(isinstance(c, dict) and c.get("type") == "tool_result" for c in content):
            return ""
        parts = [c.get("text") for c in content
                 if isinstance(c, dict) and c.get("type") == "text" and isinstance(c.get("text"), str)]
    else:
        return ""
    kept = []
    for p in parts:
        p = _REMINDER.sub("", p).strip()
        if not p:
            continue
        if p.startswith(_SKIP_PREFIX):
            _count(stats, next((w for k, w in SKIP_REASON.items() if p.startswith(k)), WHY_SYSTEM))
            continue
        kept.append(p)
    text = "\n".join(kept).strip()
    if text and len(text.split()) < 2:   # "ja" / "ok" is no order
        _count(stats, WHY_SHORT)
        return ""
    return text


def _ts(d: dict) -> float | None:
    v = d.get("timestamp")
    if not isinstance(v, str):
        return None
    try:
        return datetime.fromisoformat(v.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def read_orders(tp: str, off: int, since: float, first: bool,
                limit: int = MAX_ORDERS_PER_TICK, stats: dict | None = None,
                names: set[str] | frozenset = frozenset(),
                skipped: list[dict] | None = None) -> tuple[list[dict], int, int]:
    """([{text, end}], new offset, pending) from byte `off`. At most `limit` orders; the
    cursor stops after the last one returned, the rest counts as pending (next tick).
    first=True (no cursor yet): start at the last READ_MAX bytes. Orders older than `since`
    (first sight minus BACKFILL_S) are ignored. Only complete lines are consumed; a single line
    longer than READ_MAX is skipped (WHY_OVERSIZED) instead of stalling the cursor for good.
    `stats` counts what is no order, per reason (lines after the first pending order are not
    counted: they are read again next tick). `names`: other sessions (session_names); what
    human_text sorts out is added to `skipped` as {off, why, at}."""
    try:
        size = os.stat(tp).st_size
        with open(tp, "rb") as f:
            start = max(0, size - READ_MAX) if first else off
            if start > size:
                return [], size, 0
            f.seek(start)
            data = f.read(READ_MAX)
    except OSError:
        return [], off, 0
    pos = 0
    if first and start > 0:   # skip the cut line
        nl = data.find(b"\n")
        pos = len(data) if nl < 0 else nl + 1
    orders: list[dict] = []
    new_off = start + pos
    pending = 0
    while pos < len(data):
        nl = data.find(b"\n", pos)
        begin = start + pos
        if nl < 0:
            if pos == 0 and len(data) >= READ_MAX and pending == 0:
                new_off = start + len(data)     # one line over READ_MAX: never complete in a read
                _count(stats, WHY_OVERSIZED)
            break                        # incomplete last line
        end = start + nl + 1
        line = data[pos:nl]
        pos = nl + 1
        text = ""
        why: dict = {}
        if b'"user"' in line:
            try:
                d = json.loads(line)
            except ValueError:
                d = None
            text = order_text(d, why)
            if text:
                t = _ts(d)
                if t is not None and t < since:
                    text = ""
                    _count(why, WHY_OLD)
            if text:
                text, reason = human_text(d, text, names)
                if reason:
                    _count(why, reason)
                    if pending == 0 and skipped is not None:
                        skipped.append({"off": begin, "why": reason, "at": t})
        if pending == 0:                 # behind the cursor: read again next tick, count then
            for k, n in why.items():
                _count(stats, k, n)
        if text:
            if len(orders) >= limit:
                pending += 1
                continue
            orders.append({"text": text, "end": end, "at": t})
        if pending == 0:
            new_off = end
    return orders, new_off, pending


# --------------------------------------------------------------------------- #
# wording, title, classification
# --------------------------------------------------------------------------- #
def fit_wording(text: str, limit: int = WORDING_MAX) -> tuple[str, bool]:
    """(wording, cut). Whole text when it fits, else the first complete sentences up to the
    limit (or a word boundary when even the first sentence is too long), ending in
    WORDING_CUT_MARK so the card shows that the order was longer (never a silent cut)."""
    text = vact.scrub(text).strip()
    if len(text) <= limit:
        return text, False
    out, cut = _fit(text, limit - len(WORDING_CUT_MARK))
    return out + WORDING_CUT_MARK, cut


def _fit(text: str, limit: int) -> tuple[str, bool]:
    out = ""
    for sent in _SENTENCE_END.split(text):
        cand = f"{out} {sent}".strip() if out else sent
        if len(cand) > limit:
            break
        out = cand
    if not out:
        out = text[:limit].rsplit(" ", 1)[0] or text[:limit]
    return out, True


def _clean_title(s: str) -> str:
    s = " ".join(vact.scrub(str(s or "")).split()).strip("\"'`„“” ")
    if len(s) > TITLE_MAX:
        s = s[:TITLE_MAX - 1].rsplit(" ", 1)[0].rstrip(",;:.") + "…"
    return s


def fallback_title(text: str) -> str:
    """No model: the first sentence of the order, max TITLE_MAX chars."""
    t = re.sub(r"^\[Router\]\s*", "", text.strip())
    first = _SENTENCE_END.split(" ".join(t.split()), 1)[0]
    return _clean_title(first) or "Auftrag"


CLASSIFY_SYSTEM = ("Du ordnest einen Auftrag in ein Kanban ein. Antworte NUR mit einem JSON-Objekt "
                   '{"action":"new"|"sub","nr":Zahl oder null,"title":"kurzer deutscher Titel, '
                   'hoechstens 80 Zeichen"}. action sub nur, wenn der Auftrag klar zu einer der '
                   "offenen Karten gehoert (dann deren nr), sonst new.")


def _points_titles(card: dict) -> list[str]:
    """Up to POINTS_SHOWN point titles (token cap of the model prompt); more = "+N weitere"."""
    pts = card.get("points")
    out = []
    if isinstance(pts, list):
        texts = [p if isinstance(p, str) else (p.get("text") or p.get("title") or "") if isinstance(p, dict) else ""
                 for p in pts]
        texts = [str(t) for t in texts if t]
        out = [_short(t, 60) for t in texts[:POINTS_SHOWN]]
        if len(texts) > POINTS_SHOWN:
            out.append(f"+{len(texts) - POINTS_SHOWN} weitere")
    return out


def _short(s: str, n: int) -> str:
    s = " ".join(s.split())
    return s if len(s) <= n else s[:n - 1].rstrip() + "…"


def open_cards(cards: list[dict]) -> list[dict]:
    """The newest OPEN_CARDS_MAX open cards (token cap of the model prompt, visible: hidden_open)."""
    return [c for c in cards if is_open(c)][-OPEN_CARDS_MAX:]


def hidden_open(cards: list[dict]) -> int:
    """Open cards the model prompt leaves out (older than the newest OPEN_CARDS_MAX)."""
    return max(0, sum(1 for c in cards if is_open(c)) - OPEN_CARDS_MAX)


def build_classify_prompt(order: str, cards: list[dict]) -> str:
    lines = []
    for c in open_cards(cards):
        pts = _points_titles(c)
        lines.append(f"{c['nr']}: {_short(str(c.get('title') or ''), 80)}" + (f" [Punkte: {'; '.join(pts)}]" if pts else ""))
    hidden = hidden_open(cards)
    if hidden:   # the model knows the list is not complete
        lines.append(f"(+{hidden} ältere offene Karten nicht gezeigt; passt keine der gezeigten klar, nimm new)")
    return (f"{CLASSIFY_SYSTEM}\n\nOffene Karten:\n{chr(10).join(lines) or '(keine)'}\n\n"
            f"Auftrag:\n{vact.scrub(order)[:WORDING_MAX]}\n\nAntworte jetzt nur mit dem JSON.")


def parse_classification(text: str, open_nrs: set[int]) -> tuple[str, int | None, str] | None:
    """(action, nr, title) from the model answer, None when unusable. A `sub` for a card that
    is not open becomes `new`."""
    m = re.search(r"\{.*\}", text or "", re.DOTALL)
    if not m:
        return None
    try:
        d = json.loads(m.group(0))
    except ValueError:
        return None
    if not isinstance(d, dict):
        return None
    title = _clean_title(d.get("title") or "")
    nr = d.get("nr")
    if d.get("action") == "sub" and isinstance(nr, int) and not isinstance(nr, bool) and nr in open_nrs:
        return "sub", nr, title
    return ("new", None, title) if title else None
