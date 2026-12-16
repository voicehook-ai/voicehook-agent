"""Gedächtnis-Befehle (Plan 15.12., Teil C): login/logout, invite, crawl, ask/answer."""
from __future__ import annotations

import json
import os

import pytest

from voicehook_agent import askagent as vask
from voicehook_agent import board as vboard
from voicehook_agent import caretaker as vcare
from voicehook_agent import cli
from voicehook_agent import device as vdev
from voicehook_agent import multisession as vmulti
from voicehook_agent import relayops as vrelayops
from voicehook_agent import spool as vspool
from voicehook_agent import wissen as w

DEV_TOKEN = "vhdv_" + "t" * 3 + "-gedaechtnis"   # zerlegt, kein echter Schlüssel (gitleaks)
RELAY_TOKEN = "relay" + "." + "x" * 8


@pytest.fixture(autouse=True)
def _no_local_transcripts(tmp_path, monkeypatch):
    """15.12. Art transkript: never the runner's own ~/.claude (a local session would add a settings GET)."""
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude-leer"))


def _run(argv, capsys):
    with pytest.raises(SystemExit) as e:
        cli.main(argv)
    out = capsys.readouterr()
    return e.value.code, out.out, out.err


def _connected():
    vdev.save_device(DEV_TOKEN, "acc", "https://voicehook.ai", "box")


# --------------------------------------------------------------------------- #
# login / logout
# --------------------------------------------------------------------------- #
def test_login_is_connect(monkeypatch, capsys):
    seen = []
    monkeypatch.setattr(vdev, "connect", lambda name, out: seen.append(name) or 0)
    rc, _, _ = _run(["login", "--name", "laptop", "--no-install"], capsys)
    assert rc == 0 and seen == ["laptop"]
    monkeypatch.setattr(vdev, "connect", lambda name, out: 1)
    rc, _, _ = _run(["login", "--no-install"], capsys)
    assert rc == 1   # same exit code as connect


def test_logout_is_connect_disconnect(capsys):
    _connected()
    rc, out, _ = _run(["logout"], capsys)
    assert rc == 0 and out.strip() == "disconnected" and vdev.load_device() is None
    rc, out, _ = _run(["logout"], capsys)
    assert rc == 0 and out.strip() == "was not connected"
    rc, out, _ = _run(["connect", "--disconnect"], capsys)
    assert out.strip() == "was not connected"


def test_help_lists_new_commands(capsys):
    rc, out, _ = _run(["--help"], capsys)
    assert rc == 0
    for name in ("login", "logout", "invite", "crawl"):
        assert name in out


# --------------------------------------------------------------------------- #
# invite
# --------------------------------------------------------------------------- #
class FakeDevice:
    def __init__(self, calls, helpers_status=200, agent=False):
        self.calls, self.helpers_status, self.seen, self.agent = calls, helpers_status, [], agent

    def __call__(self, method, url, body, token, timeout):
        assert token == DEV_TOKEN
        self.seen.append((method, url.split("voicehook.ai", 1)[1], body))
        if url.endswith("/api/device/calls?wait=0"):
            return 200, {"calls": self.calls}
        if url.endswith("/helpers"):
            if self.helpers_status != 200:
                return self.helpers_status, {"detail": "x"}
            return 200, {"helpers": [{"label": lab, "url": "https://voicehook.ai/api/bridge/activity/relay",
                                      "token": RELAY_TOKEN, "expires_at": 4_000_000_000.0,
                                      **({"agent": lab} if self.agent else {})}
                                     for lab in body["labels"]]}
        return 404, {}


_orig_list = vdev.list_calls
_orig_helpers = vdev.helper_credentials


def _patch(monkeypatch, fake):
    monkeypatch.setattr(vdev, "list_calls", lambda dev, wait=0, http=None: _orig_list(dev, wait, fake))
    monkeypatch.setattr(vdev, "helper_credentials",
                        lambda dev, room, labels, http=None: _orig_helpers(dev, room, labels, fake))


def test_invite_writes_helper_and_never_prints_token(monkeypatch, capsys):
    _connected()
    fake = FakeDevice([{"room": "r-1", "owner_present": True}])
    _patch(monkeypatch, fake)
    rc, out, err = _run(["invite", "Theo"], capsys)
    assert rc == 0
    o = json.loads(out)
    assert o["ok"] and o["type"] == "invite" and o["agent"] == "Theo" and o["room"] == "r-1"
    assert RELAY_TOKEN not in out + err and DEV_TOKEN not in out + err
    assert ("POST", "/api/device/calls/r-1/helpers", {"labels": ["Theo"]}) in fake.seen
    path = vmulti.helpers_dir() / "Theo.json"
    assert os.stat(path).st_mode & 0o077 == 0
    e = json.loads(path.read_text())
    assert e["room"] == "r-1" and e.get("owner_session", "") == ""


def test_invite_stores_bound_agent_and_ask_answer_use_it(monkeypatch, capsys):
    """Server #1235: invite keeps `agent` of the helpers answer; ask / answer with that helper
    credential go out under it (the token is not read: its label is the machine, 6 parts)."""
    _connected()
    _patch(monkeypatch, FakeDevice([{"room": "r-1", "owner_present": True}], agent=True))
    rc, out, _ = _run(["invite", "Gina"], capsys)
    assert rc == 0
    e = json.loads((vmulti.helpers_dir() / "Gina.json").read_text())
    assert e["agent"] == "Gina"
    machine_tok = "fake.relay.token.machine-label.gina-claim"   # placeholder, 6 parts, never read
    monkeypatch.setattr(w, "find_auth", lambda env=None: None)
    monkeypatch.setattr(vmulti, "load_relay", lambda **k: {**e, "token": machine_tok})
    monkeypatch.setenv("VOICEHOOK_SESSION_LABEL", "irgendwas")
    seen = []

    def http(method, url, body, token, timeout, headers=None):
        seen.append((method, body, headers))
        return 200, {"ok": True, "ask_id": "a1", "status": "answered", "text": "ok"}

    monkeypatch.setattr(vask, "_http", http)
    rc, _, _ = _run(["answer", "a1", "12"], capsys)
    assert rc == 0 and seen[-1][1] == {"text": "12", "from": "Gina"}
    rc, _, _ = _run(["ask", "Ravi", "Stand?"], capsys)
    assert rc == 0 and seen[-2][2] == {"x-vh-agent": "Gina"}
    n = len(seen)
    rc, out, _ = _run(["ask", "Ravi", "Stand?", "--as", "Kai"], capsys)
    assert rc == 2 and "gebunden" in json.loads(out)["hint"] and len(seen) == n
    # older server: no `agent` in the entry: the token is never read, nothing bound
    monkeypatch.setattr(vmulti, "load_relay", lambda **k: {**{x: v for x, v in e.items() if x != "agent"},
                                                         "token": "fake.relay.token.old-server"})
    assert vask.relay_auth().bound == ""


def test_invite_not_connected_exit_2(capsys):
    rc, out, _ = _run(["invite", "Theo"], capsys)
    assert rc == 2 and json.loads(out)["error"] == "not_connected"


def test_invite_no_call_exit_1(monkeypatch, capsys):
    _connected()
    _patch(monkeypatch, FakeDevice([]))
    rc, out, _ = _run(["invite", "Theo"], capsys)
    o = json.loads(out)
    assert rc == 1 and o["ok"] is False and o["status"] == 404


def test_invite_several_calls_needs_room(monkeypatch, capsys):
    _connected()
    fake = FakeDevice([{"room": "a", "owner_present": True}, {"room": "b", "owner_present": True}])
    _patch(monkeypatch, fake)
    rc, out, _ = _run(["invite", "Theo"], capsys)
    assert rc == 2 and json.loads(out)["status"] == 409
    rc, out, _ = _run(["invite", "Theo", "--room", "b"], capsys)
    assert rc == 0 and json.loads(out)["room"] == "b"
    rc, out, _ = _run(["invite", "Theo", "--room", "zzz"], capsys)
    assert rc == 1 and json.loads(out)["status"] == 404


def test_invite_only_owner_call_wins():
    calls = [{"room": "a", "owner_present": False}, {"room": "b", "owner_present": True}]
    assert vdev.pick_call(calls) == "b"


def test_invite_bad_label_and_server_refusal(monkeypatch, capsys):
    _connected()
    _patch(monkeypatch, FakeDevice([{"room": "r"}], helpers_status=403))
    rc, out, _ = _run(["invite", "x" * 41], capsys)
    assert rc == 2 and json.loads(out)["status"] == 422
    rc, out, _ = _run(["invite", "Theo"], capsys)
    o = json.loads(out)
    assert rc == 1 and o["status"] == 403 and "anderen Kontos" in o["reason"]
    assert not (vmulti.helpers_dir() / "Theo.json").exists()


# --------------------------------------------------------------------------- #
# crawl
# --------------------------------------------------------------------------- #
class FakeWissen:
    def __init__(self, search_status=200, hits=None):
        self.search_status, self.hits, self.urls = search_status, hits or [], []

    def __call__(self, method, url, body, token):
        assert token == "vhak_test"
        self.urls.append((method, url))
        if url.endswith("/api/wissen/import"):
            return 200, {"ok": True, "neu": len(body["items"]), "aktualisiert": 0, "abgelehnt": []}
        if "/api/wissen/suche?" in url:
            if self.search_status != 200:
                return self.search_status, {"detail": "Not Found"}
            return 200, {"ok": True, "treffer": self.hits}
        return 404, {}


def _crawl_env(monkeypatch, fake):
    monkeypatch.setattr(w, "find_auth", lambda env=None: w.Auth("agent-key", "https://voicehook.ai", "vhak_test"))
    monkeypatch.setattr(w, "_http", fake)
    root = w.vact.state_root()
    root.mkdir(parents=True, exist_ok=True)
    w.mark_own_room("own")
    (root / "watch-boards.json").write_text(json.dumps(
        {"Bruno": {"b": {"doing": "Baue Crawl.", "open": [], "done": [], "project": "vh"}, "at": 1765440000.0,
                   "room": "own"}}), encoding="utf-8")


def test_crawl_syncs_then_returns_hits(monkeypatch, capsys):
    hit = {"kennung": "k1", "typ": "status", "thema": "vh · Bruno", "text": "Baue Crawl.", "herkunft": "x",
           "guete": 0.9, "extra": "weg"}
    fake = FakeWissen(hits=[hit])
    _crawl_env(monkeypatch, fake)
    rc, out, _ = _run(["crawl", "Crawl", "--limit", "50", "--json"], capsys)
    o = json.loads(out)
    assert rc == 0 and o["ok"] and o["type"] == "crawl" and o["sync"]["gesendet"] == 1
    assert o["suche"]["status"] == "ok" and o["suche"]["treffer"] == [{k: v for k, v in hit.items() if k != "extra"}]
    assert [m for m, _ in fake.urls] == ["POST", "GET"]   # sync first, then the search
    assert fake.urls[1][1].endswith("/api/wissen/suche?q=Crawl&limit=10")
    assert "vhak_test" not in out


def test_crawl_search_route_missing_is_offen(monkeypatch, capsys):
    _crawl_env(monkeypatch, FakeWissen(search_status=404))
    rc, out, _ = _run(["crawl", "Crawl", "--json"], capsys)
    o = json.loads(out)
    assert rc == 0 and o["suche"]["status"] == "offen" and "/api/wissen/suche" in o["suche"]["grund"]
    rc, out, _ = _run(["crawl", "Crawl"], capsys)
    assert "offen" in out


def test_crawl_without_query_only_syncs(monkeypatch, capsys):
    fake = FakeWissen()
    _crawl_env(monkeypatch, fake)
    rc, out, _ = _run(["crawl", "--json"], capsys)
    o = json.loads(out)
    assert rc == 0 and "suche" not in o and [m for m, _ in fake.urls] == ["POST"]


def test_crawl_without_key_exit_2(monkeypatch, capsys):
    monkeypatch.setattr(w, "find_auth", lambda env=None: None)
    rc, out, _ = _run(["crawl", "x", "--json"], capsys)
    o = json.loads(out)
    assert rc == 2 and o["ok"] is False and "suche" in o and o["suche"] is None


# --------------------------------------------------------------------------- #
# ask / answer (server contract Ravi 15.12.)
# --------------------------------------------------------------------------- #


class FakeAsk:
    """POST /api/agent/ask, GET ...?wait=, POST .../answer like the server contract."""

    def __init__(self, polls=("pending", "answered"), post_status=200, post_body=None, answer_status=200):
        self.polls, self.post_status, self.answer_status = list(polls), post_status, answer_status
        self.post_body = post_body if post_body is not None else {"ok": True, "ask_id": "a1"}
        self.seen = []

    def __call__(self, method, url, body, token, timeout, headers=None):
        assert token == "vhak_test"
        path = url.split("voicehook.ai", 1)[1]
        self.seen.append((method, path, body))
        self.headers = headers
        if method == "POST" and path == "/api/agent/ask":
            return self.post_status, self.post_body
        if method == "GET" and path.startswith("/api/agent/ask/a1?wait="):
            st = self.polls.pop(0) if self.polls else "pending"
            return 200, {"status": st, **({"text": "Build ist grün."} if st == "answered" else {})}
        if method == "POST" and path == "/api/agent/ask/a1/answer":
            return self.answer_status, ({"ok": True} if self.answer_status == 200 else {"detail": "x"})
        return 404, {"detail": "Not Found"}


def _ask_env(monkeypatch, fake):
    monkeypatch.setattr(w, "find_auth", lambda env=None: w.Auth("agent-key", "https://voicehook.ai", "vhak_test"))
    monkeypatch.setattr(vask, "_http", fake)


def test_ask_waits_until_answered(monkeypatch, capsys):
    fake = FakeAsk(polls=("pending", "pending", "answered"))
    _ask_env(monkeypatch, fake)
    rc, out, _ = _run(["ask", "Theo", "Ist der Build grün?", "--timeout", "60", "--as", "Ravi"], capsys)
    o = json.loads(out)
    assert rc == 0 and o == {"ok": True, "type": "ask", "agent": "Theo", "ask_id": "a1", "status": "answered",
                             "text": "Build ist grün."}
    assert fake.seen[0] == ("POST", "/api/agent/ask", {"to": "Theo", "question": "Ist der Build grün?", "timeout": 60})
    assert [m for m, _, _ in fake.seen] == ["POST", "GET", "GET", "GET"]
    assert fake.seen[1][1] == "/api/agent/ask/a1?wait=25"
    assert "vhak_test" not in out and fake.headers == {"x-vh-agent": "Ravi"}


def test_ask_expired_exit_1(monkeypatch, capsys):
    _ask_env(monkeypatch, FakeAsk(polls=("expired",)))
    rc, out, _ = _run(["ask", "Theo", "x"], capsys)
    o = json.loads(out)
    assert rc == 1 and o["status"] == "expired" and o["ok"] is False and "abgelaufen" in o["hint"]


def test_ask_own_timeout():
    t = [0.0]
    fake = FakeAsk(polls=())

    def http(method, url, body, token, timeout, headers=None):
        t[0] += 10.0   # every poll costs 10 s
        return fake(method, url, body, token, timeout, headers)

    got = vask.ask(w.Auth("agent-key", "https://voicehook.ai", "vhak_test"), "Theo", "x", 30, http=http,
                   clock=lambda: t[0], sleep=lambda s: None)
    assert got == {"ask_id": "a1", "to": "Theo", "status": "timeout"}


@pytest.mark.parametrize("status,body,want", [
    (403, {"detail": "guest"}, "nur Agenten desselben Kontos"),
    (404, {"detail": "Not Found"}, "Server kann ask noch nicht"),
    (405, {"detail": "Method Not Allowed"}, "Server kann ask noch nicht"),
    (404, {"ok": False, "error": "not_found", "detail": "unknown agent: no agent of your account with this name"},
     "nicht gefunden: unknown agent"),
    (413, {"detail": "too large"}, "zu lang"),
    (429, {"detail": "slow"}, "Ratenlimit"),
])
def test_ask_refusals_fixed_hint(monkeypatch, capsys, status, body, want):
    _ask_env(monkeypatch, FakeAsk(post_status=status, post_body=body))
    rc, out, _ = _run(["ask", "Theo", "x"], capsys)
    o = json.loads(out)
    assert rc == 1 and o["ok"] is False and o["status"] == status and want in o["hint"]


def test_ask_without_key_and_empty_question(monkeypatch, capsys):
    monkeypatch.setattr(w, "find_auth", lambda env=None: None)
    rc, out, _ = _run(["ask", "Theo", "x"], capsys)
    assert rc == 2 and json.loads(out)["error"] == "no_key"
    _ask_env(monkeypatch, FakeAsk())
    rc, out, _ = _run(["ask", "Theo", "   "], capsys)
    assert rc == 2


def test_answer_posts_text(monkeypatch, capsys):
    fake = FakeAsk()
    _ask_env(monkeypatch, fake)
    rc, out, _ = _run(["answer", "a1", "Ja, grün."], capsys)
    assert rc == 0 and json.loads(out) == {"ok": True, "type": "answer", "ask_id": "a1"}
    assert fake.seen[-1] == ("POST", "/api/agent/ask/a1/answer", {"text": "Ja, grün."})
    _ask_env(monkeypatch, FakeAsk(answer_status=403))
    rc, out, _ = _run(["answer", "a1", "Ja"], capsys)
    assert rc == 1 and "desselben Kontos" in json.loads(out)["hint"]
    rc, out, _ = _run(["answer", "../x", "Ja"], capsys)
    assert rc == 2


def test_answer_falls_back_to_helper_credential(monkeypatch):
    monkeypatch.setattr(w, "find_auth", lambda env=None: None)
    monkeypatch.setattr(vmulti, "load_relay", lambda **k: {"url": "https://voicehook.ai/api/bridge/activity/relay",
                                                         "token": RELAY_TOKEN})
    a = vask.relay_auth()
    assert a.kind == "relay" and a.base == "https://voicehook.ai" and a.token() == RELAY_TOKEN
    assert RELAY_TOKEN not in repr(a)


# the target side: an ask event is shown, never swallowed
ASK_EV = {"type": "ask", "ask_id": "a1", "from": "Ravi", "question": "Ist der Build grün?"}


def test_ask_event_is_a_wake_type_and_relay_keeps_it():
    assert "ask" in vspool.WAKE_TYPES
    assert vrelayops._wanted(ASK_EV)
    v = vrelayops.view(ASK_EV)
    assert v["ask_id"] == "a1" and "voicehook-agent answer a1" in v["hint"]
    assert vask.event({"type": "ask", "ask_id": "../x", "question": "q"}) is None


def test_relay_next_prints_ask_from_inbox(monkeypatch, capsys):
    """A remote relay/next round that waited for a decision stashes the ask in the inbox; the next
    plain relay-next brings it (before: _wanted dropped it, it stayed there forever)."""
    w.vact._private_dir(w.vact.state_root())
    vrelayops.append_jsonl(vrelayops.inbox_path("Theo"), ASK_EV)
    got = vrelayops.take_jsonl(vrelayops.inbox_path("Theo"), vrelayops._wanted)
    assert got and got[0]["ask_id"] == "a1"


def test_hook_delivers_ask_with_answer_line():
    assert vboard._deliverable(ASK_EV)
    txt = vboard.answer_texts("s", [ASK_EV])[0]
    assert "Ist der Build grün?" in txt and "voicehook-agent answer a1" in txt and "Ravi" in txt
    assert vboard._answer_key(ASK_EV) != vboard._answer_key({**ASK_EV, "ask_id": "a2"})


def test_join_queues_ask_from_worker_or_server_only(monkeypatch):
    import asyncio
    from types import SimpleNamespace

    from test_session import _call, _FakeRoom, _join

    monkeypatch.setenv("VOICEHOOK_AGENT_HOME", str(vmulti.helpers_dir().parent / "agent-home"))
    monkeypatch.setattr(cli.rtc, "Room", _FakeRoom)

    async def _mint(*a, **k):
        return {"url": "wss://fake", "token": "t"}

    monkeypatch.setattr(cli, "_mint_token", _mint)
    import io
    monkeypatch.setattr("sys.stdin", io.StringIO(""))
    _FakeRoom.instances, _FakeRoom.peers = [], {}

    async def run():
        join = asyncio.create_task(_join(idle_timeout=0))
        await _call({"cmd": "next", "timeout": 0.1})   # arms the queue (like every agent's first next)
        room = _FakeRoom.instances[0]
        room.emit("operator.ask", {**ASK_EV, "ask_id": "forged"}, sender="guest", kind=0)
        room.emit("operator.ask", ASK_EV)   # the worker
        room.handlers["data_received"](SimpleNamespace(
            topic="operator.ask", data=json.dumps({**ASK_EV, "ask_id": "srv"}).encode(), participant=None))
        evs = []
        for _ in range(3):
            r = await _call({"cmd": "next", "timeout": 0.5})
            if r.get("type") == "ask":
                evs.append(r["ask_id"])
        await _call({"cmd": "leave"})
        await asyncio.wait_for(join, 5)
        return evs

    assert asyncio.run(run()) == ["a1", "srv"]


# --------------------------------------------------------------------------- #
# server #1232: crawl request (caretaker), search answer form, dropped kinds
# --------------------------------------------------------------------------- #


class FakeCrawl:
    """GET /api/wissen/crawl like #1232 wissen_zaehler.crawl_abholen: crawl true once per request."""

    def __init__(self, status=200):
        self.status, self.open, self.gets = status, False, 0

    def __call__(self, method, url, body, token):
        assert method == "GET" and url.endswith("/api/wissen/crawl") and token == "vhak_test"
        self.gets += 1
        if self.status != 200:
            return self.status, {"detail": "x"}
        was, self.open = self.open, False
        return 200, {"ok": True, "crawl": was, "angefordert": 1765800000.0 if was else None, "quelle_key": "k"}


def _care(monkeypatch, fake):
    monkeypatch.setenv("VOICEHOOK_WISSEN_SYNC_MIN", "10")
    monkeypatch.setattr(w, "find_auth", lambda env=None: w.Auth("agent-key", "https://voicehook.ai", "vhak_test"))
    runs = []
    monkeypatch.setattr(w, "maybe_sync", lambda **kw: runs.append(kw) or {"ok": True})
    c = vcare.Caretaker(clock=lambda: 0.0)
    c.wissen_http = fake
    return c, runs


def test_crawl_request_runs_sync_at_once_exactly_once(monkeypatch):
    fake = FakeCrawl()
    c, runs = _care(monkeypatch, fake)
    assert c.poll_crawl(0.0) is False and runs == []          # nothing requested
    fake.open = True
    assert vcare.WISSEN_CRAWL_GAP_S == 30.0
    assert c.poll_crawl(29.0) is False and fake.gets == 1     # min gap 30 s: not asked again yet
    assert c.poll_crawl(30.0) is True and runs[0]["force"] is True
    assert c.poll_crawl(59.0) is False and fake.gets == 2     # at most 2 a minute
    assert c.poll_crawl(60.0) is False and len(runs) == 1     # the request is answered once


def test_crawl_route_missing_quietly_hourly(monkeypatch):
    fake = FakeCrawl(status=404)
    c, runs = _care(monkeypatch, fake)
    assert c.poll_crawl(0.0) is False
    assert c.poll_crawl(3000.0) is False and fake.gets == 1
    c.poll_crawl(3601.0)
    assert fake.gets == 2 and runs == []


def test_crawl_401_403_back_off_doubling(monkeypatch):
    fake = FakeCrawl(status=403)
    c, _ = _care(monkeypatch, fake)
    c.poll_crawl(0.0)
    assert c.crawl_next == vcare.CRAWL_BACKOFF_S
    c.poll_crawl(vcare.CRAWL_BACKOFF_S)
    assert c.crawl_next == vcare.CRAWL_BACKOFF_S + 2 * vcare.CRAWL_BACKOFF_S
    fake.status = 200
    c.poll_crawl(1000.0)
    assert c.crawl_gap == vcare.CRAWL_BACKOFF_S


def test_crawl_never_while_sync_off(monkeypatch):
    fake = FakeCrawl()
    c, _ = _care(monkeypatch, fake)
    monkeypatch.setenv("VOICEHOOK_WISSEN_SYNC_MIN", "0")
    fake.open = True
    assert c.poll_crawl(0.0) is False and fake.gets == 0 and fake.open   # stays open on the server


def test_forced_sync_skips_interval_not_off(monkeypatch):
    monkeypatch.setenv("VOICEHOOK_WISSEN_SYNC_MIN", "10")
    st = w.load_state()
    st["at"] = 1e12      # just synced
    w.save_state(st)
    monkeypatch.setattr(w, "find_auth", lambda env=None: w.Auth("agent-key", "https://voicehook.ai", "vhak_test"))
    monkeypatch.setattr(w, "sync", lambda auth, **kw: {"ok": True, "eintraege": 0, "gesendet": 0, "neu": 0,
                                                        "aktualisiert": 0, "abgelehnt": [], "lokal_aussortiert": [],
                                                        "fremder_call": 0, "dauer_s": 0.0})
    monkeypatch.setattr(w, "announce_once", lambda log=None, err=None: False)
    assert w.maybe_sync(now=1e12 + 5) is None
    assert w.maybe_sync(now=1e12 + 5, force=True)["ok"]
    monkeypatch.setenv("VOICEHOOK_WISSEN_SYNC_MIN", "0")
    assert w.maybe_sync(now=1e12 + 5, force=True) is None


def test_crawl_parses_the_real_search_answer(monkeypatch, capsys):
    """Answer exactly as #1232 api_suche: _ok({"treffer": [{k: h.get(k) for k in SUCHE_FELDER}]})."""
    real = {"ok": True, "treffer": [{"kennung": "vh-1", "typ": "aufgabe", "thema": "vh · Theo",
                                     "text": "Crawl-Knopf gebaut.", "herkunft": "box", "guete": "hoch"}]}

    class Fake(FakeWissen):
        def __call__(self, method, url, body, token):
            if "/api/wissen/suche?" in url:
                self.urls.append((method, url))
                return 200, real
            return super().__call__(method, url, body, token)

    _crawl_env(monkeypatch, Fake())
    rc, out, _ = _run(["crawl", "Crawl-Knopf", "--json"], capsys)
    assert rc == 0 and json.loads(out)["suche"] == {"status": "ok", "treffer": real["treffer"]}


class FakeDropping(FakeWissen):
    """#1232 import: kinds off in the settings are dropped visibly (verworfen, _grund, _je_art)."""

    def __init__(self, off=("boards",), with_ids=True):
        super().__init__()
        self.off, self.imported, self.with_ids = set(off), [], with_ids

    def __call__(self, method, url, body, token):
        self.urls.append((method, url))
        if url.endswith("/api/wissen/einstellungen"):
            return 200, {"ok": True, "einstellungen": {a: a not in self.off for a in ("boards", "fragen", "transkripte")}}
        if url.endswith("/api/wissen/import"):
            keep, je = [], {}
            for it in body["items"]:
                art = w.art_of(it["typ"])
                if art in self.off:
                    je[art] = je.get(art, 0) + 1
                else:
                    keep.append(it)
            self.imported += keep
            n = sum(je.values())
            out = {"ok": True, "neu": len(keep), "aktualisiert": 0, "abgelehnt": [], "verworfen": n,
                   "verworfen_grund": ("in den Einstellungen aus: " + ", ".join(sorted(je))) if n else "",
                   "verworfen_je_art": je, "quelle_key": "k"}
            if self.with_ids:   # #1232 9e7d8ef0
                out["verworfen_kennungen"] = [it["kennung"] for it in body["items"] if it not in keep]
            return 200, out
        return super().__call__(method, url, body, token)


def test_sync_and_crawl_show_dropped_and_resend_once_on(monkeypatch, capsys):
    fake = FakeDropping()
    _crawl_env(monkeypatch, fake)
    rc, out, _ = _run(["wissen", "sync"], capsys)
    assert rc == 0 and "verworfen: 1 (boards 1): in den Einstellungen aus: boards" in out
    rc, out, _ = _run(["crawl", "--json"], capsys)
    o = json.loads(out)["sync"]
    assert o["verworfen"] == 0 and o["weiter_verworfen"] == 1 and o["gesendet"] == 0   # still off: not again
    rc, out, _ = _run(["wissen", "sync", "--json"], capsys)
    rep = json.loads(out)
    assert rep["weiter_verworfen"] == 1 and rep["verworfen_je_art"] == {}
    fake.off = set()                     # owner turns boards on: sent again, now imported
    rc, out, _ = _run(["crawl", "--json"], capsys)
    o = json.loads(out)["sync"]
    assert o["gesendet"] == 1 and o["verworfen"] == 0 and len(fake.imported) == 1


def test_bound_helper_name_sent_and_foreign_as_refused_before_request(monkeypatch, capsys):
    """Server #1235: a helper credential answers only under the agent the server bound it to (`agent` of
    the entry, never read from the token), not under the local session name."""
    monkeypatch.setattr(w, "find_auth", lambda env=None: None)
    monkeypatch.setattr(vmulti, "load_relay", lambda **k: {"url": "https://voicehook.ai/api/bridge/activity/relay",
                                                         "token": RELAY_TOKEN, "helper": "Theo", "label": "Theo",
                                                         "agent": "Gina"})
    seen = []

    def http(method, url, body, token, timeout, headers=None):
        seen.append((url, body, headers))
        return 200, {"ok": True, "ask_id": "a1", "status": "answered"}

    monkeypatch.setattr(vask, "_http", http)
    monkeypatch.setenv("VOICEHOOK_SESSION_LABEL", "irgendwas")
    rc, out, _ = _run(["answer", "a1", "12 Calls"], capsys)
    assert rc == 0 and seen[-1][1] == {"text": "12 Calls", "from": "Gina"} and seen[-1][2] == {}
    rc, out, _ = _run(["answer", "a1", "x", "--as", "gina"], capsys)     # same name: fine
    assert rc == 0 and seen[-1][1]["from"] == "Gina"
    n = len(seen)
    rc, out, _ = _run(["answer", "a1", "x", "--as", "Kai"], capsys)
    o = json.loads(out)
    assert rc == 2 and "gebunden" in o["hint"] and "Gina" in o["hint"] and len(seen) == n   # nothing sent


def test_free_name_with_key_and_429_shows_server_detail(monkeypatch, capsys):
    fake = FakeAsk()
    _ask_env(monkeypatch, fake)
    rc, _, _ = _run(["answer", "a1", "Ja", "--as", "Ravi"], capsys)
    assert rc == 0 and fake.headers == {"x-vh-agent": "Ravi"}
    assert "Server: max 30 asks per hour" in vask.hint_for(429, {"error": "too_many", "detail": "max 30 asks per hour"})


@pytest.mark.parametrize("with_ids", [True, False])
def test_dropped_by_kennung_and_fallback_without_field(monkeypatch, capsys, with_ids):
    """#1232 verworfen_kennungen: exactly those count as not sent; an older server: by kind as before."""
    fake = FakeDropping(with_ids=with_ids)
    _crawl_env(monkeypatch, fake)
    rc, out, _ = _run(["wissen", "sync", "--json"], capsys)
    rep = json.loads(out)
    assert rc == 0 and rep["verworfen"] == 1
    st = w.load_state()
    assert len(st["verworfen"]) == 1 and not st["sent"]
    assert w.art_of("status") == "boards" and w.art_of("entscheidung") == "fragen" and w.art_of("board") == ""


def test_dropped_kennungen_win_over_kind(monkeypatch, capsys):
    """The server's list decides: an entry of a dropped kind that is not in the list counts as sent."""
    class Partial(FakeDropping):
        def __call__(self, method, url, body, token):
            st, out = super().__call__(method, url, body, token)
            if url.endswith("/api/wissen/import"):
                out["verworfen_kennungen"] = []
            return st, out
    _crawl_env(monkeypatch, Partial())
    _run(["wissen", "sync", "--json"], capsys)
    st = w.load_state()
    assert not st["verworfen"] and len(st["sent"]) == 1


def test_ask_text_shows_from_via_and_verified():
    v = vask.event({**ASK_EV, "from": "Gina", "from_via": "helper", "from_verified": True})
    assert v["from_via"] == "helper" and v["from_verified"] is True
    assert "Gina (verifiziert / verified, helper)" in vask.ask_text(v)
    k = vask.event({**ASK_EV, "from_via": "key", "from_verified": False})
    assert "Ravi (Name selbst angegeben / self-declared, key)" in vask.ask_text(k)
    assert "self-declared" in vask.ask_text(vask.event(ASK_EV))   # old server: no fields, never "verified"


def test_hints_by_server_error():
    assert "Call ist vorbei" in vask.hint_for(410, {"error": "call_ended", "detail": "x"})
    assert "Helfer-Zugang gilt nicht mehr" in vask.hint_for(410, {"error": "credential_gone", "detail": "x"})
    assert "abgelaufen" in vask.hint_for(410, {"error": "expired", "detail": "x"})
    s = vask.hint_for(429, {"error": "storage_full", "detail": "ask storage full (max 200)"})
    r = vask.hint_for(429, {"error": "rate_limited", "detail": "slow"})
    assert "Speicher" in s and "max 200" in s and "Ratenlimit" in r and s != r
    assert not hasattr(vask, "token_label")     # the CLI never reads a token


def test_helper_without_agent_sends_session_name_and_old_server_hint(monkeypatch, capsys):
    """Older server (no `agent` in the helpers answer): the session name goes out; a refusal by the server
    gets the fixed hint to answer over login."""
    monkeypatch.setattr(w, "find_auth", lambda env=None: None)
    monkeypatch.setattr(vmulti, "load_relay", lambda **k: {"url": "https://voicehook.ai/api/bridge/activity/relay",
                                                         "token": RELAY_TOKEN, "helper": "Gina", "label": "Gina"})
    seen = []

    def http(method, url, body, token, timeout, headers=None):
        seen.append(body)
        return 404, {"ok": False, "error": "not_found", "detail": "unknown ask"}

    monkeypatch.setattr(vask, "_http", http)
    monkeypatch.setenv("VOICEHOOK_SESSION_LABEL", "Gina")
    rc, out, _ = _run(["answer", "a1", "12"], capsys)
    assert seen[-1] == {"text": "12", "from": "Gina"}
    o = json.loads(out)
    assert rc == 1 and o["hint"] == vask.OLD_SERVER_HELPER


def test_ask_question_never_on_disk_and_lost_after_restart(tmp_path):
    """Bruno #230: ask is VOLATILE like transcript. The spool file keeps ask_id, sender and expiry,
    never the question; next still gets it from memory; after a join restart the stub is marked lost."""
    import asyncio

    question = "Wie hoch ist der Umsatz PLATZHALTER-FRAGE-42?"

    async def run():
        q = vspool.SpoolQueue(tmp_path, armed=True)
        q.put_nowait(vask.event({"type": "ask", "ask_id": "ask_abc123", "from": "Gina", "question": question,
                                 "from_via": "helper", "from_verified": True, "expires_in": 60}))
        await asyncio.sleep(0)
        disk = (tmp_path / vspool.EVENTS_NAME).read_text()
        assert "PLATZHALTER-FRAGE-42" not in disk and '"volatile": true' in disk and "ask_abc123" in disk
        ev = await q.get(0)
        assert ev["question"] == question and ev["from"] == "Gina"
        q.put_nowait(vask.event({"type": "ask", "ask_id": "ask_def456", "from": "Gina", "question": question}))
        await asyncio.sleep(0)
        q._compact()
        assert "PLATZHALTER-FRAGE-42" not in (tmp_path / vspool.EVENTS_NAME).read_text()
        q2 = vspool.SpoolQueue(tmp_path)
        assert q2.resume() == 1
        ev2 = await q2.get(0)
        assert ev2["type"] == "ask" and ev2["ask_id"] == "ask_def456" and ev2["lost"] is True
        assert ev2["question"] == "" and ev2["hint"] == vspool.ASK_LOST_HINT
    asyncio.run(run())
