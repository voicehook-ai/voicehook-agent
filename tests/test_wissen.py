"""0.37.0 wissen.py: the owner's knowledge from the local boards and decisions (card a7d2Gc6s)."""
import json
import os
import re

import pytest

from voicehook_agent import activity as vact
from voicehook_agent import board as vboard
from voicehook_agent import cli
from voicehook_agent import wissen as w

OWN, OTHER = "own-room", "foreign-room"


@pytest.fixture(autouse=True)
def _no_local_transcripts(tmp_path, monkeypatch):
    """15.12. Art transkript: never the runner's own ~/.claude (tests/test_wissen_transkript.py)."""
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude-leer"))


@pytest.fixture
def root():
    r = vact.state_root()
    r.mkdir(parents=True, exist_ok=True)
    w.mark_own_room(OWN)
    return r


def write_boards(root, boards: dict) -> None:
    (root / "watch-boards.json").write_text(json.dumps(boards), encoding="utf-8")


def bd(doing="Baue den Wissen-Sync.", open_=(), done=(), project="voicehook", at=1765440000.0, meta=None,
       room=OWN):
    b = {"doing": doing, "open": list(open_), "done": list(done), "project": project}
    if meta:
        b["meta"] = meta
    e = {"b": b, "at": at}
    if room is not None:
        e["room"] = room
    return e


class FakeServer:
    """POST /api/wissen/import like voicehook-v4 wissen.importieren: limits, a reject list."""

    def __init__(self, reject=None, status=200):
        self.calls, self.store, self.reject, self.status = [], {}, dict(reject or {}), status

    def __call__(self, method, url, body, token):
        self.calls.append((method, url, len((body or {}).get("items") or [])))
        assert token == "vhak_test"
        if self.status != 200:
            return self.status, {"ok": False, "error": "boom"}
        if method == "DELETE":
            k = url.split("kennung=", 1)[1] if "kennung=" in url else None
            n = 1 if k in self.store else 0
            self.store.pop(k, None)
            return 200, {"ok": True, "deleted": n}
        items = body["items"]
        assert len(items) <= w.IMPORT_MAX
        neu = akt = 0
        abgelehnt = []
        for it in items:
            if any(len(it[k]) > cap for k, cap in (("kennung", 80), ("typ", 40), ("thema", 120),
                                                   ("text", 2000), ("herkunft", 160))):
                abgelehnt.append({"kennung": it["kennung"], "grund": "zu lang"})
                continue
            if any(s in it["text"] for s in self.reject):
                abgelehnt.append({"kennung": it["kennung"],
                                  "grund": next(g for s, g in self.reject.items() if s in it["text"])})
                continue
            if it["kennung"] in self.store:
                akt += 1
            else:
                neu += 1
            self.store[it["kennung"]] = it
        return 200, {"ok": True, "neu": neu, "aktualisiert": akt, "abgelehnt": abgelehnt}


AUTH = w.Auth("agent-key", "https://voicehook.ai", "vhak_test")


def test_kennung_deterministic_and_short():
    a = w.kennung("m1", "aufgabe", "Bruno", "Zeile")
    assert a == w.kennung("m1", "aufgabe", "Bruno", "Zeile")
    assert a != w.kennung("m2", "aufgabe", "Bruno", "Zeile")      # another machine
    assert a != w.kennung("m1", "aufgabe", "Nora", "Zeile")
    assert a.startswith("vha.aufgabe.") and len(a) <= w.KENNUNG_MAX
    # the server's secret filter refuses a run of 32+ [A-Za-z0-9+=_-] with digits and letters
    longest = max(len(r) for r in re.findall(r"[A-Za-z0-9+=_-]+", w.kennung("m", "entscheidung", "x") + "-t12"))
    assert longest < 32
    assert w.base_of(a + "-t3") == a


def test_same_state_same_items(root):
    write_boards(root, {"Bruno": bd(open_=["PR bauen"], done=["Tests grün"])})
    one, _ = w.collect("m")
    two, _ = w.collect("m")
    assert one == two
    assert {i["typ"] for i in one} == {"status", "aufgabe"}
    assert all(i["thema"] == "voicehook · Bruno" for i in one)


def test_open_line_moves_to_done_under_same_kennung(root):
    write_boards(root, {"Bruno": bd(open_=["PR bauen"])})
    a = {i["kennung"]: i["text"] for i in w.collect("m")[0] if i["typ"] == "aufgabe"}
    write_boards(root, {"Bruno": bd(done=["PR bauen"])})
    b = {i["kennung"]: i["text"] for i in w.collect("m")[0] if i["typ"] == "aufgabe"}
    assert a.keys() == b.keys()
    assert next(iter(a.values())).startswith("Offen") and next(iter(b.values())).startswith("Erledigt")


def test_watcher_sentence_is_no_status(root):
    write_boards(root, {"Bruno (Session Watcher)": bd(doing="inaktiv seit 5 Minuten")})
    assert [i for i in w.collect("m")[0] if i["typ"] == "status"] == []


def test_split_long_text_keeps_everything():
    text = " ".join(f"Satz Nummer {i} erklärt etwas." for i in range(400))
    parts = w.split_text(text)
    assert len(parts) > 1 and all(len(p) <= w.TEXT_MAX for p in parts)
    assert parts[0].startswith(f"(Teil 1/{len(parts)}) ")
    joined = " ".join(p.split(") ", 1)[1] for p in parts)
    assert joined == " ".join(text.split())
    # one endless word is sliced, never dropped
    word = "x" * 4500
    parts = w.split_text(word)
    assert "".join(p.split(") ", 1)[1] for p in parts) == word and all(len(p) <= w.TEXT_MAX for p in parts)


def test_long_entry_parts_and_obsolete_parts_deleted(root):
    long_ctx = " ".join(f"Kontext {i} ist wichtig." for i in range(300))
    write_boards(root, {"Bruno": bd(meta={"doing": {"context": long_ctx}})})
    srv = FakeServer()
    rep = w.sync(AUTH, http=srv)
    st = [k for k in srv.store if k.startswith("vha.status.")]
    assert len(st) >= 3 and all(len(srv.store[k]["text"]) <= w.TEXT_MAX for k in st)
    assert rep["abgelehnt"] == []
    write_boards(root, {"Bruno": bd(meta={"doing": {"context": "kurz"}})})
    rep = w.sync(AUTH, http=srv)
    assert [k for k in srv.store if k.startswith("vha.status.")] == [w.base_of(st[0])]
    assert rep["teile_geloescht"] == len(st) - 1


def test_portions_over_2000(root):
    write_boards(root, {"Bruno": bd(open_=[f"Aufgabe {i}" for i in range(4500)])})
    srv = FakeServer()
    rep = w.sync(AUTH, http=srv)
    posts = [n for m, _u, n in srv.calls if m == "POST"]
    assert posts == [2000, 2000, 501]          # 4500 lines + the status
    assert rep["portionen"] == 3 and rep["neu"] == 4501 and rep["abgelehnt"] == []


def test_only_changed_is_sent(root):
    write_boards(root, {"Bruno": bd(open_=["A", "B"]), "Nora": bd(doing="Plane den Tag.")})
    srv = FakeServer()
    first = w.sync(AUTH, http=srv)
    assert first["gesendet"] == 4 and first["neu"] == 4
    srv.calls.clear()
    again = w.sync(AUTH, http=srv)
    assert srv.calls == [] and again["gesendet"] == 0 and again["unveraendert"] == 4
    write_boards(root, {"Bruno": bd(open_=["A", "B"]), "Nora": bd(doing="Schreibe den Bericht.")})
    third = w.sync(AUTH, http=srv)
    assert third["gesendet"] == 1 and third["aktualisiert"] == 1 and third["neu"] == 0


def test_refusals_counted_with_reason_and_not_resent(root):
    write_boards(root, {"Bruno": bd(open_=["normal", "enthält GEHEIM"])})
    srv = FakeServer(reject={"GEHEIM": "sieht nach Schlüssel oder Token aus"})
    rep = w.sync(AUTH, http=srv)
    assert len(rep["abgelehnt"]) == 1
    assert rep["abgelehnt"][0]["grund"] == "sieht nach Schlüssel oder Token aus"
    assert rep["abgelehnt"][0]["typ"] == "aufgabe" and rep["abgelehnt"][0]["thema"] == "voicehook · Bruno"
    st = w.load_state()
    assert st["totals"]["abgelehnt"] == 1 and st["last"]["abgelehnt"] == 1
    assert st["refused_reasons"][0]["grund"] == "sieht nach Schlüssel oder Token aus"
    srv.calls.clear()
    rep = w.sync(AUTH, http=srv)
    assert srv.calls == [] and rep["weiter_abgelehnt"] == 1     # unchanged: not sent again, still visible
    assert w.load_state()["refused_reasons"]


def test_local_secret_never_leaves(root):
    write_boards(root, {"Bruno": bd(open_=["token ghp_" + "a" * 36])})
    srv = FakeServer()
    rep = w.sync(AUTH, http=srv)
    assert all("ghp_" not in it["text"] for it in srv.store.values())
    assert len(rep["lokal_aussortiert"]) == 1 and "Geheimwerte" in rep["lokal_aussortiert"][0]["grund"]
    assert w.load_state()["totals"]["lokal_aussortiert"] == 1
    rep = w.sync(AUTH, http=srv)
    assert rep["lokal_aussortiert"] == [] and rep["weiter_abgelehnt"] == 1
    assert w.load_state()["totals"]["lokal_aussortiert"] == 1     # counted once


def test_server_error_keeps_hashes_unchanged(root):
    write_boards(root, {"Bruno": bd()})
    rep = w.sync(AUTH, http=FakeServer(status=500))
    assert not rep["ok"] and "HTTP 500" in rep["fehler"]
    srv = FakeServer()
    assert w.sync(AUTH, http=srv)["gesendet"] == 1


def test_decision_with_answer(root):
    skey = "s1"
    (root / "board-state.json").write_text(json.dumps({"sessions": {skey: {
        "from": "Bruno", "room": OWN, "qs": {"d1": {"question": "Deploy jetzt?", "options": ["Ja", "Später"], "number": 4,
                                       "src": "decide"}}}}}), encoding="utf-8")
    vboard.take_new(skey, [("Bruno", {"type": "decision", "id": "d1", "verdict": "option", "option": 1})])
    items, _ = w.collect("m")
    (it,) = [i for i in items if i["typ"] == "entscheidung"]
    assert it["text"] == 'Frage von Bruno (#4): Deploy jetzt? Optionen: Ja / Später. Antwort: Option 2 "Später".'
    assert it["thema"] == "Bruno"


def test_thema_shortened_visibly():
    t = w.fit_thema("x" * 300)
    assert len(t) == w.THEMA_MAX and t.endswith("…")


def test_switch_zero_is_off(root, monkeypatch):
    write_boards(root, {"Bruno": bd()})
    srv = FakeServer()
    monkeypatch.setenv("VOICEHOOK_AGENT_KEY", "vhak_test")
    monkeypatch.setenv("VOICEHOOK_WISSEN_SYNC_MIN", "0")
    assert w.maybe_sync(now=1e10, http=srv) is None and srv.calls == []
    assert not (root / w.STATE_NAME).exists()
    monkeypatch.setenv("VOICEHOOK_WISSEN_SYNC_MIN", "off")
    assert w.interval_min() == 0


def test_auto_runs_at_most_every_n_minutes(root, monkeypatch):
    write_boards(root, {"Bruno": bd()})
    srv = FakeServer()
    monkeypatch.setenv("VOICEHOOK_AGENT_KEY", "vhak_test")
    monkeypatch.delenv("VOICEHOOK_WISSEN_SYNC_MIN")
    assert w.interval_min() == w.DEFAULT_MIN
    logged = []
    rep = w.maybe_sync(log=lambda ev, **kv: logged.append((ev, kv)), http=srv)
    assert rep is not None and rep["gesendet"] == 1
    assert logged and logged[-1][0] == "wissen" and logged[-1][1]["abgelehnt"] == 0
    assert "text" not in json.dumps(logged)     # counts only
    assert w.maybe_sync(http=srv) is None        # within 10 minutes
    st = w.load_state()
    assert w.due(st["at"] + 601, state=st)


def test_auto_without_key_waits_an_interval(root, monkeypatch):
    monkeypatch.delenv("VOICEHOOK_AGENT_KEY", raising=False)
    monkeypatch.setenv("VOICEHOOK_WISSEN_SYNC_MIN", "10")
    srv = FakeServer()
    assert w.maybe_sync(http=srv) is None and srv.calls == []
    assert not w.due(w.load_state()["at"] + 5)


def test_state_file_private(root):
    write_boards(root, {"Bruno": bd()})
    w.sync(AUTH, http=FakeServer())
    assert oct(os.stat(root / w.STATE_NAME).st_mode & 0o777) == "0o600"
    assert "vhak_test" not in (root / w.STATE_NAME).read_text(encoding="utf-8")


def test_agent_key_only_to_trusted_host(monkeypatch):
    monkeypatch.setenv("VOICEHOOK_AGENT_KEY", "vhak_test")
    monkeypatch.setenv("VOICEHOOK_API_BASE", "https://evil.example")
    assert w.find_auth() is None
    monkeypatch.delenv("VOICEHOOK_API_BASE")
    a = w.find_auth()
    assert a.kind == "agent-key" and a.base == "https://voicehook.ai" and "vhak" not in repr(a)


def test_cli_sync_without_key_exit_2(root, monkeypatch, capsys):
    monkeypatch.delenv("VOICEHOOK_AGENT_KEY", raising=False)
    write_boards(root, {"Bruno": bd()})
    with pytest.raises(SystemExit) as e:
        cli.main(["wissen", "sync", "--json"])
    assert e.value.code == 2
    rep = json.loads(capsys.readouterr().out)
    assert rep["ok"] is False and rep["eintraege"] == 1


def test_cli_dry_run_shows_no_text(root, monkeypatch, capsys):
    write_boards(root, {"Bruno": bd(doing="Ein ganz eigener Satz.")})
    with pytest.raises(SystemExit) as e:
        cli.main(["wissen", "sync", "--dry-run"])
    assert e.value.code == 0
    out = capsys.readouterr().out
    assert "Probelauf" in out and "Ein ganz eigener Satz" not in out


def test_foreign_call_never_sent_and_counted(root, capsys):
    """Coordinator 11.12.: a guest in someone else's call puts nothing of that call into the own
    knowledge: no board of a foreign or unproven room, no question / answer of a foreign owner."""
    write_boards(root, {"Bruno": bd(doing="Eigener Stand."),
                        "Gast": bd(doing="Stand im fremden Call.", open_=["fremde Zeile"], room=OTHER),
                        "Alt": bd(doing="Board ohne Raum (ältere CLI).", room=None)})
    (root / "board-state.json").write_text(json.dumps({"sessions": {
        "s1": {"from": "Bruno", "room": OWN, "qs": {"d1": {"question": "Eigene Frage?", "answer": "Ja"}}},
        "s2": {"from": "Bruno", "room": OTHER, "qs": {"d2": {"question": "Frage im fremden Call?",
                                                             "answer": "Antwort des fremden Inhabers"}}}}}),
        encoding="utf-8")
    srv = FakeServer()
    rep = w.sync(AUTH, http=srv)
    sent = " ".join(it["text"] for it in srv.store.values())
    assert "Eigener Stand" in sent and "Eigene Frage" in sent
    for bad in ("fremden Call", "fremde Zeile", "ältere CLI", "fremden Inhabers"):
        assert bad not in sent
    assert rep["fremder_call"] == 4        # Gast status + 1 line, Alt status, the foreign question
    assert {r["grund"] for r in rep["lokal_aussortiert"]} == {w.FOREIGN}
    assert any(r["grund"] == w.FOREIGN for r in w.load_state()["refused_reasons"])
    # counted once, still visible as "weiter abgelehnt"
    again = w.sync(AUTH, http=srv)
    assert again["fremder_call"] == 0 and again["weiter_abgelehnt"] == 4


def test_own_room_only_by_server_signal(root):
    assert OWN in w.own_rooms() and OTHER not in w.own_rooms()
    w.mark_own_room("")
    assert "" not in w.own_rooms()
    assert oct(os.stat(root / w.OWN_NAME).st_mode & 0o777) == "0o600"


def test_remember_board_keeps_the_room(root):
    from voicehook_agent import watch as W
    W.mark_self("Bruno", board={"doing": "x"}, room=OWN)
    d = json.loads((root / "watch-boards.json").read_text(encoding="utf-8"))
    assert d["Bruno"]["room"] == OWN


def test_first_automatic_run_announces_exactly_once(root, monkeypatch, capsys):
    """Review Bruno: the first automatic run says once what goes where, how to stop and delete."""
    write_boards(root, {"Bruno": bd()})
    monkeypatch.setenv("VOICEHOOK_AGENT_KEY", "vhak_test")
    monkeypatch.setenv("VOICEHOOK_WISSEN_SYNC_MIN", "10")
    logged = []
    srv = FakeServer()
    assert w.maybe_sync(log=lambda ev, **kv: logged.append(ev), http=srv) is not None
    first = capsys.readouterr().err
    assert first.count("Wissens-Sync ist an") == 1
    for must in ("eigenen Calls", "voicehook.ai", "VOICEHOOK_WISSEN_SYNC_MIN=0", "wissen forget"):
        assert must in first
    assert logged.count("wissen-hinweis") == 1
    assert oct(os.stat(root / w.NOTICE_NAME).st_mode & 0o777) == "0o600"
    later = w.load_state()["at"] + 601
    assert w.maybe_sync(now=later, log=lambda ev, **kv: logged.append(ev), http=srv) is not None
    assert "Wissens-Sync ist an" not in capsys.readouterr().err
    assert logged.count("wissen-hinweis") == 1 and logged.count("wissen") == 2


def test_no_announcement_when_off_or_without_key(root, monkeypatch, capsys):
    monkeypatch.setenv("VOICEHOOK_WISSEN_SYNC_MIN", "0")
    w.maybe_sync(http=FakeServer())
    monkeypatch.setenv("VOICEHOOK_WISSEN_SYNC_MIN", "10")
    monkeypatch.delenv("VOICEHOOK_AGENT_KEY", raising=False)
    w.maybe_sync(http=FakeServer())
    assert "Wissens-Sync" not in capsys.readouterr().err and not (root / w.NOTICE_NAME).exists()
