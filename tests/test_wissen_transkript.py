"""Art `transkript` in wissen sync (Oliver 15.12., Board #5, decide d6a5ead0a). Kein Netzwerk: Fake-Server."""
import json
import time

import pytest

from voicehook_agent import cli
from voicehook_agent import scrub as vscrub
from voicehook_agent import wissen as w
from voicehook_agent import wissentranskript as wt

NOW = time.time()
T0 = NOW - 3600          # vor einer Stunde
SID = "0f1e2d3c-4b5a-4968-8776-655443322110"
FAKE_KEY = "vh" + "ak" + "_" + "PLATZHALTER" + "nurTest" + "42"   # zusammengesetzt, kein Literal


def iso(ts: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(ts))


def user(text, ts=T0, **kw):
    return {"type": "user", "timestamp": iso(ts), "message": {"role": "user", "content": text}, **kw}


def assistant(blocks, ts=T0):
    return {"type": "assistant", "timestamp": iso(ts), "message": {"role": "assistant", "content": blocks}}


def write_session(claude, project_dir, sid, lines, title="Ines"):
    d = claude / "projects" / project_dir
    d.mkdir(parents=True, exist_ok=True)
    p = d / f"{sid}.jsonl"
    rows = list(lines) + [{"type": "custom-title", "customTitle": title}]
    p.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    return p


BASE = [
    user("Bau bitte den Wissen-Sync für Transkripte."),
    assistant([{"type": "thinking", "thinking": "GEHEIMES-DENKEN"},
               {"type": "text", "text": "Mache ich, ich lese zuerst wissen.py."},
               {"type": "tool_use", "name": "Bash", "input": {"command": "cat WERKZEUG-AUFRUF"}}], T0 + 60),
    user([{"type": "tool_result", "content": "DATEIINHALT-AUS-TOOL"}], T0 + 70),
    user("<system-reminder>HINWEIS-INTERN</system-reminder>", T0 + 75, isMeta=True),
    user(f"Der Schlüssel ist {FAKE_KEY}, nimm den.", T0 + 120),
    user("SIDECHAIN-TEXT", T0 + 130, isSidechain=True),
    assistant([{"type": "text", "text": "x" * 900}], T0 + 180),
]


@pytest.fixture
def claude(tmp_path, monkeypatch):
    root = tmp_path / "claude"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(root))
    monkeypatch.delenv(wt.ENV_NEVER, raising=False)
    monkeypatch.delenv("VOICEHOOK_WATCH_NEVER", raising=False)
    return root


class FakeServer:
    def __init__(self, transkripte=True, settings=True, frei=True, bereinigt=0):
        self.calls, self.store, self.frei, self.bereinigt = [], {}, frei, bereinigt
        self.settings = {"boards": True, "fragen": True, "transkripte": transkripte} if settings else None

    def __call__(self, method, url, body, token):
        self.calls.append((method, url.split("?", 1)[0].rsplit("/api/", 1)[-1]))
        if method == "GET" and url.endswith(w.SETTINGS_PATH):
            if self.settings is None:
                return 404, {"ok": False, "error": "not_found"}
            return 200, {"einstellungen": dict(self.settings), "arten_frei": self.frei}
        if method == "POST":
            neu = 0
            for it in body["items"]:
                assert len(it["text"]) <= w.TEXT_MAX and len(it["thema"]) <= w.THEMA_MAX
                assert not vscrub.server_refuses(" ".join((it["kennung"], it["typ"], it["thema"], it["text"],
                                                          it["herkunft"])))
                neu += it["kennung"] not in self.store
                self.store[it["kennung"]] = it
            return 200, {"ok": True, "neu": neu, "aktualisiert": 0, "abgelehnt": [], "bereinigt": self.bereinigt}
        return 200, {"ok": True, "deleted": 0}


AUTH = w.Auth("agent-key", "https://voicehook.ai", "vhak_test")


def transkripte(srv):
    return {k: v for k, v in srv.store.items() if v["typ"] == "transkript"}


def test_inhalt_nur_texte_bereinigt_gekuerzt(claude):
    write_session(claude, "-home-oliver-voicehook", SID, BASE)
    srv = FakeServer()
    rep = w.sync(AUTH, http=srv)
    items = transkripte(srv)
    assert len(items) == 1
    it = next(iter(items.values()))
    text = it["text"]
    assert "Mensch: Bau bitte den Wissen-Sync für Transkripte." in text
    assert "Agent: Mache ich, ich lese zuerst wissen.py." in text
    for nie in ("GEHEIMES-DENKEN", "WERKZEUG-AUFRUF", "DATEIINHALT-AUS-TOOL", "HINWEIS-INTERN", "SIDECHAIN-TEXT",
                FAKE_KEY, "PLATZHALTER"):
        assert nie not in text
    assert "Der Schlüssel ist [entfernt], nimm den." in text
    assert time.strftime("%H:%M", time.localtime(T0)) + " Mensch:" in text
    day = time.strftime("%Y-%m-%d", time.localtime(T0))
    assert it["thema"].endswith(f"· Ines · {day}") and it["herkunft"].startswith("claude-code:")
    assert it["kennung"] == w.kennung(w.load_state()["machine"], "transkript", SID, day)
    assert rep["transkripte"] == "an" and rep["ausgelassen"] == {}
    t = rep["transkript"]
    assert t["erfasst"] == 1 and t["eintraege"] == 1 and t["zeilen"] == 4 and t["gekuerzt"] == 0
    assert t["ersetzungen"] == {"praefix": 1}
    zeilen = text.split("\n")          # #1236: Zeilenumbrüche bleiben bei typ transkript
    assert len(zeilen) == 4 and zeilen[-1].endswith("x" * 900)      # 900 Zeichen: nicht gekürzt


def test_subagenten_nie(claude):
    write_session(claude, "-home-oliver-voicehook", SID, BASE)
    write_session(claude, f"-home-oliver-voicehook/{SID}/subagents", "agent-a1b2", [user("SUBAGENT-AUFTRAG")])
    srv = FakeServer()
    rep = w.sync(AUTH, http=srv)
    assert rep["transkript"]["sessions"] == 1
    assert all("SUBAGENT-AUFTRAG" not in v["text"] for v in srv.store.values())


def test_aus_in_einstellungen_nichts_gesendet(claude):
    write_session(claude, "-home-oliver-voicehook", SID, BASE)
    for srv in (FakeServer(transkripte=False), FakeServer(settings=False)):
        rep = w.sync(AUTH, http=srv)
        assert transkripte(srv) == {} and rep["transkripte"] == "aus" and rep["transkript"] == {}
        assert not any(m == "POST" for m, _u in srv.calls)


def test_fehlendes_feld_heisst_aus(claude):
    write_session(claude, "-home-oliver-voicehook", SID, BASE)
    srv = FakeServer()
    srv.settings = {"boards": True, "fragen": True}
    rep = w.sync(AUTH, http=srv)
    assert transkripte(srv) == {} and rep["transkripte"] == "aus"


def test_ohne_lokale_session_keine_abfrage(claude):
    srv = FakeServer()
    rep = w.sync(AUTH, http=srv)
    assert srv.calls == [] and rep["transkripte"] == "aus"


def test_ohne_env_kein_projekt_ausgeschlossen(claude):
    """Board #9 (decide dc70f4708): keine feste Ausschlussliste mehr."""
    for i, proj in enumerate(("-home-oliver-salesengine", "-home-oliver-kunde-kampagne", "-home-oliver-nexperts",
                              "-home-oliver-voicehook")):
        write_session(claude, proj, f"{i}{SID[1:]}", BASE, title=f"Head {i}")
    srv = FakeServer()
    rep = w.sync(AUTH, http=srv)
    assert rep["ausgelassen"] == {} and rep["transkript"]["erfasst"] == 4 and len(transkripte(srv)) == 4


def test_env_sperrt_genau_die_passenden(claude, monkeypatch):
    for i, proj in enumerate(("-home-oliver-salesengine", "-home-oliver-Kunde-X", "-home-oliver-voicehook")):
        write_session(claude, proj, f"{i}{SID[1:]}", BASE, title=f"Head {i}")
    write_session(claude, "-home-oliver-privat", f"9{SID[1:]}", BASE, title="Geheimprojekt")
    monkeypatch.setenv(wt.ENV_NEVER, "salesengine, kunde ,geheimPROJEKT")
    srv = FakeServer()
    rep = w.sync(AUTH, http=srv)
    assert rep["ausgelassen"] == {"gesperrt": 3}
    assert rep["transkript"]["erfasst"] == 1 and len(transkripte(srv)) == 1
    assert next(iter(transkripte(srv).values()))["thema"].split(" · ")[-2] == "Head 2"


def test_watch_never_gilt(claude, monkeypatch):
    write_session(claude, "-home-oliver-se-testwall", SID, BASE)
    monkeypatch.setenv("VOICEHOOK_WATCH_NEVER", "testwall")
    rep = w.sync(AUTH, http=FakeServer())
    assert rep["ausgelassen"] == {"watch_never": 1} and rep["transkript"]["erfasst"] == 0


def test_nur_geaendertes_tag_einheit_und_teile(claude):
    day1 = NOW - 2 * 86400
    long_day = [user(f"Satz {i} über den Wissen-Sync mit genug Inhalt.", day1 + i) for i in range(120)]
    p = write_session(claude, "-home-oliver-voicehook", SID, long_day + BASE)
    srv = FakeServer()
    rep = w.sync(AUTH, http=srv)
    items = transkripte(srv)
    assert rep["transkript"]["eintraege"] == 2
    parts = [k for k in items if "-t" in k]
    assert parts and all(w.base_of(k) in items for k in parts)
    srv.calls.clear()
    rep = w.sync(AUTH, http=srv)
    assert rep["gesendet"] == 0 and not any(m == "POST" for m, _u in srv.calls)
    rows = [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines()]
    rows.insert(-1, user("Neue Zeile heute.", NOW - 60))
    p.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    rep = w.sync(AUTH, http=srv)
    assert rep["gesendet"] == 1      # nur der heutige Tag (ein Teil)


def test_alte_tage_ausserhalb_des_fensters_nicht(claude):
    write_session(claude, "-home-oliver-voicehook", SID, [user("Uralt.", NOW - 30 * 86400)] + BASE)
    srv = FakeServer()
    w.sync(AUTH, http=srv)
    assert all("Uralt." not in v["text"] for v in transkripte(srv).values())


def test_fremde_datei_nie(claude, monkeypatch):
    write_session(claude, "-home-oliver-voicehook", SID, BASE)
    monkeypatch.setattr(wt.os, "getuid", lambda: 123456)
    rep = w.sync(AUTH, http=FakeServer())
    assert rep["transkripte"] == "aus" or rep["transkript"]["sessions"] == 0


def test_logzeile_nur_zahlen(claude, monkeypatch):
    write_session(claude, "-home-oliver-voicehook", SID, BASE)
    monkeypatch.setenv("VOICEHOOK_AGENT_KEY", "vhak_test")
    monkeypatch.setenv("VOICEHOOK_WISSEN_SYNC_MIN", "10")
    got = []
    w.maybe_sync(http=FakeServer(), log=lambda ev, **kw: got.append((ev, kw)), force=True)
    kw = dict(next(k for e, k in got if e == "wissen"))
    assert kw["transkripte"] == "an" and kw["t_sessions"] == 1 and kw["t_eintraege"] == 1
    assert kw["t_ersetzungen"] == 1 and kw["t_gekuerzt"] == 0 and kw["t_ausgelassen"] == ""
    assert "Wissen-Sync" not in json.dumps(kw) and FAKE_KEY not in json.dumps(kw)


def test_cli_zeile_zeigt_aus_und_ausgelassen(claude, monkeypatch, capsys):
    write_session(claude, "-home-oliver-salesengine", SID, BASE)
    monkeypatch.setenv(wt.ENV_NEVER, "salesengine")
    monkeypatch.setattr(w, "find_auth", lambda env=None: AUTH)
    monkeypatch.setattr(w, "_http", FakeServer())
    with pytest.raises(SystemExit) as e:
        cli.main(["wissen", "sync", "--json"])
    assert e.value.code == 0
    rep = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert rep["transkripte"] == "an" and rep["ausgelassen"] == {"gesperrt": 1}
    assert wt.stats_text(dict(rep["transkript"], ausgelassen=rep["ausgelassen"])).endswith("ausgelassen gesperrt:1")
    monkeypatch.setattr(w, "_http", FakeServer(transkripte=False))
    with pytest.raises(SystemExit):
        cli.main(["wissen", "sync"])
    assert "Transkripte: aus" in capsys.readouterr().out


def test_unveraenderte_datei_wird_nicht_neu_gelesen(claude, monkeypatch):
    p = write_session(claude, "-home-oliver-voicehook", SID, BASE)
    srv = FakeServer()
    w.sync(AUTH, http=srv)
    seen = []
    real = wt.session_days
    monkeypatch.setattr(wt, "session_days", lambda tp, since, stats: seen.append(tp) or real(tp, since, stats))
    rep = w.sync(AUTH, http=srv)
    assert seen == [] and rep["transkript"]["unveraendert"] == 1 and rep["gesendet"] == 0
    with p.open("a", encoding="utf-8") as f:
        f.write(json.dumps(user("Noch ein Satz.", NOW - 30)) + "\n")
    rep = w.sync(AUTH, http=srv)
    assert len(seen) == 1 and rep["gesendet"] == 1
    assert "Noch ein Satz." in next(iter(transkripte(srv).values()))["text"]


def test_forget_vergisst_auch_die_dateistaende(claude):
    write_session(claude, "-home-oliver-voicehook", SID, BASE)
    srv = FakeServer()
    w.sync(AUTH, http=srv)
    assert w.load_state()["transkript_dateien"]
    w.forget(AUTH, http=srv)
    assert w.load_state()["transkript_dateien"] == {}


def test_arten_frei_aus_heisst_transkripte_aus(claude):
    """#1236: transkripte=an zählt nur, wenn der Server auch arten_frei meldet."""
    write_session(claude, "-home-oliver-voicehook", SID, BASE)
    srv = FakeServer(frei=False)
    rep = w.sync(AUTH, http=srv)
    assert transkripte(srv) == {} and rep["transkripte"] == "aus"


def test_bereinigt_vom_server_im_ergebnis_und_log(claude, monkeypatch):
    write_session(claude, "-home-oliver-voicehook", SID, BASE)
    monkeypatch.setenv("VOICEHOOK_AGENT_KEY", "vhak_test")
    monkeypatch.setenv("VOICEHOOK_WISSEN_SYNC_MIN", "10")
    got = []
    rep = w.maybe_sync(http=FakeServer(bereinigt=2), log=lambda ev, **kw: got.append((ev, kw)), force=True)
    assert rep["bereinigt"] == 2
    assert dict(next(k for e, k in got if e == "wissen"))["bereinigt"] == 2


def test_teile_behalten_zeilenumbrueche():
    lines = [f"10:{i % 60:02d} Mensch: " + "Wort " * 100 for i in range(30)]
    parts = w.split_lines("\n".join(lines))
    assert len(parts) > 1 and all(len(p) <= w.TEXT_MAX for p in parts)
    body = "\n".join(p.split(") ", 1)[1] for p in parts)
    assert body.split("\n") == [" ".join(x.split()) for x in lines]
    long_line = "x" * 4500
    assert "".join(p.split(") ", 1)[1] for p in w.split_lines(long_line)) == long_line


def test_zeile_ueber_zeile_max_gekuerzt_und_gezaehlt(claude):
    """Koordinator 15.12.: ZEILE_MAX = TEXT_MAX (2000); eine längere Zeile wird gekürzt und gezählt."""
    write_session(claude, "-home-oliver-voicehook", SID, [user("Kurz."), assistant([{"type": "text", "text": "x" * 2500}],
                                                                                    T0 + 60)])
    srv = FakeServer()
    rep = w.sync(AUTH, http=srv)
    assert wt.ZEILE_MAX == w.TEXT_MAX
    assert rep["transkript"]["gekuerzt"] == 1 and rep["transkript"]["zeilen"] == 2
    body = "".join(v["text"].split(") ", 1)[1] if v["text"].startswith("(Teil ") else v["text"]
                   for _k, v in sorted(transkripte(srv).items(), key=lambda kv: (len(kv[0]), kv[0])))
    assert body.endswith("…") and "x" * 1900 in body and "x" * 2000 not in body


# --------------------------------------------------------------------------- #
# Bruno #231 (Kommentar 7738092298): was als "Mensch" gilt
# --------------------------------------------------------------------------- #
def _human(content, **flags):
    st = wt.new_stats()
    return wt.human_text({"type": "user", "timestamp": iso(T0), "message": {"role": "user", "content": content},
                          **flags}, st), st


def test_kompakt_zusammenfassung_nie():
    """Echte Zeilenform: user-Zeile mit isCompactSummary und isVisibleInTranscriptOnly, Text beginnt mit
    'This session is being continued from a previous conversation'."""
    txt = ("This session is being continued from a previous conversation that ran out of context. "
           "Summary: 1. Primary Request ... cat ~/.ssh/config ... DATEIINHALT")
    for flags in ({"isCompactSummary": True, "isVisibleInTranscriptOnly": True}, {"isCompactSummary": True},
                  {"isVisibleInTranscriptOnly": True}):
        out, st = _human(txt, **flags)
        assert out == "" and st["ausgelassen"] == {"kompakt": 1} and st["zeichen"]["kompakt"] == len(txt)


def test_pasted_content_ganz_entfernt_und_gezaehlt():
    out, st = _human("Schau dir das an:\n<pasted_content>\nLOG-ZEILE TOKEN=abc\n</pasted_content>\nwas meinst du?")
    assert "LOG-ZEILE" not in out and wt.EINGEFUEGT in out and "was meinst du?" in out
    assert st["eingefuegt_entfernt"] == 1
    out, st = _human("<pasted_content>nur eingefügt</pasted_content>")
    assert out == "" and st["eingefuegt_entfernt"] == 1


@pytest.mark.parametrize("tag", ["bash-input", "bash-stdout", "bash-stderr", "system-reminder", "command-name",
                                 "command-message", "command-args", "local-command-stdout", "local-command-caveat",
                                 "task-notification", "cross-session-message", "agent-message",
                                 "artifact-content-authored-by-others", "artifact-view-context",
                                 "tools-used-before-summary"])
def test_umhuellung_ganz_entfernt_und_gezaehlt(tag):
    out, st = _human(f"Eigene Worte. <{tag} x=\"1\">INHALT-DER-UMHUELLUNG\nzweite Zeile</{tag}> Ende.")
    assert "INHALT-DER-UMHUELLUNG" not in out and "zweite Zeile" not in out
    assert out.startswith("Eigene Worte.") and out.endswith("Ende.")
    assert st["umhuellungen"] == {tag: 1}


def test_umhuellung_ohne_ende_bis_textende():
    out, st = _human("Ja. <bash-stdout>AUSGABE ohne Ende")
    assert out == "Ja." and st["umhuellungen"] == {"bash-stdout": 1}


def test_task_notification_mit_unterelementen():
    out, st = _human("<task-notification>\n<task-id>b1</task-id>\n<status>completed</status>\n<summary>S</summary>\n"
                     "<result>ERGEBNIS</result>\n</task-notification>")
    assert out == "" and st["umhuellungen"] == {"task-notification": 1}


@pytest.mark.parametrize("prefix", ["Stop hook feedback:\n- [x]: Bitte weiter", "PreToolUse:Bash hook error: nein"])
def test_hook_text_ganze_nachricht_nie(prefix):
    out, st = _human(prefix)
    assert out == "" and st["ausgelassen"] == {"hook": 1}


def test_platzhalter_in_spitzen_klammern_bleiben_text():
    out, st = _human("Nimm <PR> und <datei> aus dem Auftrag.")
    assert "Nimm" in out and "aus dem Auftrag." in out and st["umhuellungen"] == {}


def test_kompakt_im_sync_als_ausgelassen(claude):
    rows = BASE + [user("This session is being continued ... GEHEIMNIS-AUS-KOMPAKT", T0 + 200,
                        isCompactSummary=True, isVisibleInTranscriptOnly=True)]
    write_session(claude, "-home-oliver-voicehook", SID, rows)
    srv = FakeServer()
    rep = w.sync(AUTH, http=srv)
    assert rep["ausgelassen"] == {"kompakt": 1}
    assert all("GEHEIMNIS-AUS-KOMPAKT" not in v["text"] for v in srv.store.values())
