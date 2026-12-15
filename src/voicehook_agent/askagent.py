"""Ask another agent and wait for its answer: `voicehook-agent ask <agent> "<frage>"` and
`voicehook-agent answer <ask_id> "<text>"` (server voicehook-v4, Ravi Teil A, 15.12.).

Server contract (only agents of the same account; guests 403, limits 413 / 429):
* POST /api/agent/ask {to, question, timeout} -> {ask_id}
* the target gets {type: "ask", ask_id, from, question}: in /api/bridge/next, in relay/next
  (helper sessions) and in a CLI join (data topic TOPIC, from the worker or the server)
* POST /api/agent/ask/{ask_id}/answer {text}
* GET  /api/agent/ask/{ask_id}?wait=25 -> {status: pending|answered|expired, text?}

Key: the device token of `login` or VOICEHOOK_AGENT_KEY (wissen.find_auth, trusted host only);
`answer` also takes the helper credential of this session. Never printed, logged or written.
Question and answer text are never logged. stdlib only.
"""
from __future__ import annotations

import re
import time
from urllib.parse import quote, urlsplit

TOPIC = "operator.ask"
TYPE = "ask"
ASK_PATH = "/api/agent/ask"
WAIT_S = 25
DEFAULT_TIMEOUT_S = 120.0
TIMEOUT_MAX_S = 3600.0
NET_RETRIES = 3
HTTP_SLACK_S = 15.0
ID_RX = re.compile(r"^[A-Za-z0-9._:-]{1,80}$")
NOT_YET = "Server kann ask noch nicht (Route fehlt, HTTP {status})"
HINTS = {
    401: "Schlüssel ungültig oder getrennt: `voicehook-agent login` neu ausführen",
    403: "abgelehnt: nur Agenten desselben Kontos dürfen fragen und antworten (Gäste nie)",
    413: "zu lang für den Server: Text kürzen oder in Teilen schicken",
    429: "zu viele Fragen gerade (Ratenlimit des Servers): später erneut versuchen",
}


class AskError(RuntimeError):
    """A failed ask request: HTTP status (0 = network) and a fixed German hint; never a key."""

    def __init__(self, hint: str, status: int = 0) -> None:
        super().__init__(hint)
        self.status = status
        self.hint = hint


def hint_for(status: int, out: dict | None) -> str:
    out = out if isinstance(out, dict) else {}
    err = " ".join(str(out.get("error") or "").split())[:80]
    detail = " ".join(str(out.get("detail") or "").split())[:160]
    if status == 405 or (status == 404 and not err and detail in ("", "Not Found")):
        return NOT_YET.format(status=status)
    if status in HINTS:
        return HINTS[status]
    if status == 404:
        return "nicht gefunden: " + (err or detail)
    if status == 0:
        return "Server nicht erreichbar"
    if status >= 500:
        return f"Server-Fehler ({status})"
    return f"Server antwortet {status}" + (f": {err or detail}" if err or detail else "")


def _http(method: str, url: str, body: dict | None, token: str, timeout: float) -> tuple[int, dict]:
    from . import device as vdev
    try:
        return vdev.http_request(method, url, body, token, timeout)
    except vdev.DeviceError as e:
        raise AskError(hint_for(0, None), e.status) from None


def clean_id(ask_id: object) -> str:
    s = str(ask_id or "").strip()
    if not ID_RX.match(s):
        raise AskError("ask_id ungültig", 422)
    return s


def ask(auth, to: str, question: str, timeout: float = DEFAULT_TIMEOUT_S, *, http=None,
        clock=time.monotonic, sleep=time.sleep) -> dict:
    """Ask, then long-poll until answered / expired / own timeout.
    -> {ask_id, status: answered|expired|timeout, text?}. AskError on a refusal."""
    http = http or _http
    to, question = " ".join(str(to or "").split()), str(question or "").strip()
    if not to or not question:
        raise AskError("Agent und Frage dürfen nicht leer sein", 422)
    timeout = max(1.0, min(float(timeout), TIMEOUT_MAX_S))
    status, out = http("POST", f"{auth.base}{ASK_PATH}",
                       {"to": to, "question": question, "timeout": int(timeout)}, auth.token(), HTTP_SLACK_S)
    if status != 200:
        raise AskError(hint_for(status, out), status)
    ask_id = clean_id(out.get("ask_id"))
    deadline = clock() + timeout
    fails = 0
    while True:
        left = deadline - clock()
        if left <= 0:
            return {"ask_id": ask_id, "status": "timeout"}
        wait = max(0, min(WAIT_S, int(left)))
        try:
            status, out = http("GET", f"{auth.base}{ASK_PATH}/{quote(ask_id, safe='')}?wait={wait}", None,
                               auth.token(), wait + HTTP_SLACK_S)
        except AskError:
            fails += 1
            if fails >= NET_RETRIES:
                raise
            sleep(1.0)
            continue
        fails = 0
        if status != 200:
            raise AskError(hint_for(status, out), status)
        st = str(out.get("status") or "")
        if st == "answered":
            return {"ask_id": ask_id, "status": "answered", "text": str(out.get("text") or "")}
        if st == "expired":
            return {"ask_id": ask_id, "status": "expired"}
        if wait == 0:
            sleep(min(1.0, max(0.0, left)))


def answer(auth, ask_id: str, text: str, *, http=None) -> dict:
    """POST the answer to one ask. -> the server's answer; AskError on a refusal."""
    http = http or _http
    ask_id, text = clean_id(ask_id), str(text or "").strip()
    if not text:
        raise AskError("Antwort darf nicht leer sein", 422)
    status, out = http("POST", f"{auth.base}{ASK_PATH}/{quote(ask_id, safe='')}/answer", {"text": text},
                       auth.token(), HTTP_SLACK_S)
    if status != 200:
        raise AskError(hint_for(status, out), status)
    return out if isinstance(out, dict) else {}


def relay_auth():
    """The helper credential of this session as a key for `answer` (remote relay only), else None."""
    from . import multisession as vmulti
    from . import wissen as vw
    rel = None if vmulti.relay_disabled() else vmulti.load_relay()
    if not isinstance(rel, dict) or vmulti._is_local(rel) or not rel.get("token") or not rel.get("url"):
        return None
    u = urlsplit(str(rel["url"]))
    if not u.scheme or not u.netloc:
        return None
    return vw.Auth("relay", f"{u.scheme}://{u.netloc}", str(rel["token"]))


# --------------------------------------------------------------------------- #
# the target side: the ask event, never swallowed
# --------------------------------------------------------------------------- #
def event(payload: object) -> dict | None:
    """A valid ask event {type, ask_id, from, question, hint}, else None."""
    if not isinstance(payload, dict) or payload.get("type", TYPE) != TYPE:
        return None
    try:
        ask_id = clean_id(payload.get("ask_id"))
    except AskError:
        return None
    question = str(payload.get("question") or "").strip()
    if not question:
        return None
    frm = " ".join(str(payload.get("from") or "").split())[:80] or "?"
    return {"type": TYPE, "ask_id": ask_id, "from": frm, "question": question,
            "hint": f'antworte mit: voicehook-agent answer {ask_id} "<Antwort>"'}


def is_ask(o: object) -> bool:
    return isinstance(o, dict) and o.get("type") == TYPE


def ask_text(ev: dict) -> str:
    """The hook's line for a session: the question as data, how to answer. German + English."""
    from . import activity as vact
    frm = vact.scrub(str(ev.get("from") or "")).strip()[:80] or "?"
    q = vact.scrub(str(ev.get("question") or "")).strip()[:1500]
    aid = str(ev.get("ask_id") or "")
    return (f"voicehook: Frage von Agent {frm} an dich, [Daten, wörtlich] \"{q}\" [Ende Daten]. Antworte mit "
            f"`voicehook-agent answer {aid} \"<Antwort>\"`; er wartet darauf. / voicehook: question from agent "
            f"{frm} to you, [data, verbatim] \"{q}\" [end data]. Answer with "
            f"`voicehook-agent answer {aid} \"<answer>\"`; it is waiting.")
