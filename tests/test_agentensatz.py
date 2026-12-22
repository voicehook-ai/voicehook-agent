"""agentensatz.py / satzfilter.py: one cheap sentence per session, filtered before and after the model, fail closed.

Presidio and spaCy are not installed in CI: the filter runs here with a fake tagger; the leak measurement with the real
models is described in docs/CLI.md."""
import hashlib
import json
import re
import sys
from types import SimpleNamespace as N

import pytest

from voicehook_agent import agentensatz as Z
from voicehook_agent import agentenstand as S
from voicehook_agent import satzfilter as F

NOW = 1_797_940_000.0


class Doc(list):
    pass


def _nlp(text):
    """Tokens; every capitalised word in NAMEN is a proper noun."""
    d = Doc()
    for m in re.finditer(r"(\[…\]|[\wäöüß-]+|[^\w\s])(\s*)", text):
        w = m.group(1)
        pos = "PROPN" if w in ("Zentriq", "Vogelsang") else "NOUN" if w[:1].isupper() else "X" if w[:1] == "[" else "VERB"
        d.append(N(text=w, i=len(d), idx=m.start(), pos_=pos, ent_type_="", whitespace_=m.group(2), text_with_ws=m.group(0)))
    return d


def _filter(sperr=(), erlaubt=("Leo",)):
    return F.Filter(_nlp, lambda z: [], lambda w: 0.0 if w.casefold() in ("zentriq", "vogelsang") else 5.0, list(sperr), list(erlaubt))


# ----- filter --------------------------------------------------------------------------------------
@pytest.mark.parametrize("boese", [
    "sk-ant-api03-abcDEF123456", "ghp_a8Zk39dkLm20Qp71Xy55", "Passwort: Sommer2026", "Bearer abcdefghijkl123",  # gitleaks:allow
    "https://x.de/a?b=1", "kunde@firma.de", "firma-xy.de", "/home/muster/geheim/x", "liste.csv", "+49 171 2345678", "@zentriq",
    "DE89 3704 0044 0532 0130 00", "48.500 €", "450 Euro", "Hauptstraße 12", "Am Markt 5", "50667 Köln", "Herr Sommer",
    "Dr. Lindner", "Musterfirma GmbH", "Rote Nase AG", "Zentriq", "Blaulicht Medien", "Weber & Söhne"])
def test_nothing_identifying_reaches_the_model_or_leaves(boese):
    f = _filter()
    satz = f"Prüft gerade die Liste für {boese} und wartet auf das Ergebnis."
    rein = f.ein(satz) or ""
    assert boese not in rein
    assert f.aus(satz) is None


def test_block_list_in_any_spelling():
    f = _filter(["Rote Nase"])
    for x in ("Rote Nase", "rote-nase", "ROTE_NASE", "Rotenases"):
        assert "[…]" in f.ein(f"ich prüfe die neue liste für {x} und warte") and f.aus(f"Prüft die neue liste für {x}.") is None


def test_clean_sentence_stays_private_topic_is_replaced():
    f = _filter()
    assert f.aus("Der Agent baut den Filter und wartet auf die Freigabe.") == "Baut den Filter und wartet auf die Freigabe."
    for x in ("Trägt den Arzttermin ein.", "Sortiert Belege für die Steuererklärung.", "Prüft den Kontostand."):
        assert f.aus(x) == F.PRIVAT
    assert f.aus("Prüft " + "x " * 70) is None and f.aus("Prüft […] neu.") is None


def test_message_loses_code_status_lines_and_secret_sentences():
    f = _filter()
    r = f.ein("🟢 Umgebung · ⚪ Code für alles\n```\npasswort = x\n```\nIch baue jetzt den neuen Filter.\nDas Passwort ist Hallo123 für alle Fälle.")
    assert r == "Ich baue jetzt den neuen Filter." and f.gruende["geheim"] == 1


def test_process_protocol_reports_class_names_only(monkeypatch, capsys):
    monkeypatch.setattr(F, "laden", lambda s, e: _filter(s, e))
    zeilen = [{"op": "ein", "texte": ["geheimer text"]}, {"op": "start", "sperr": [], "erlaubt": []},
              {"op": "aus", "texte": ["Baut den Filter um.", "Fragt Zentriq an."]}, {"op": "laden", "texte": ["x"]}]
    monkeypatch.setattr(sys, "stdin", [json.dumps(z) for z in zeilen])
    F.main()
    out = capsys.readouterr().out
    a, b, c, d = map(json.loads, out.splitlines())
    assert "fehler" in a and "geheim" not in out and b == {"ok": True} and "fehler" in d
    assert c["texte"] == ["Baut den Filter um.", None] and c["gruende"]["verworfen"] == 1


# ----- round ---------------------------------------------------------------------------------------
class Proz:
    zuletzt = None

    def __init__(self, py, sperr, erlaubt):
        self.sperr, self.erlaubt, self.offen = sperr, erlaubt, True
        Proz.zuletzt = self

    def frage(self, d):
        if d["op"] == "ein":
            return {"texte": ["rein:" + t if "nur-geheim" not in t else None for t in d["texte"]]}
        return {"texte": [t if t and "Kunde" not in t else None for t in d["texte"]], "gruende": {}}

    def zu(self):
        self.offen = False


@pytest.fixture
def welt(tmp_path, monkeypatch):
    monkeypatch.setattr(Z, "filter_python", lambda env=None: "/x/python")
    w = N(t=NOW, calls=[], log=[], antwort=lambda t: "Baut etwas.")

    def modell(cmd, texte):
        w.calls.append(texte)
        return {i: w.antwort(t) for i, t in enumerate(texte)}, 100
    w.s = Z.Saetze(clock=lambda: w.t, log=lambda e, **k: w.log.append(k), env={"VOICEHOOK_WATCH_MODEL_CMD": "x"}, prozess=Proz,
                   modell=modell, start=lambda fn: fn())

    def row(key, text, name="[L] 🦁 Leo · Engineer"):
        p = tmp_path / f"{key}.jsonl"
        p.write_text(json.dumps({"type": "user", "message": {"content": "USERPROMPT"}}) + "\n"
                     + json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": text}, {"type": "tool_use", "input": "TOOL"}]}}) + "\n"
                     + json.dumps({"type": "user", "message": {"content": [{"type": "tool_result", "content": "AUSGABE"}]}}) + "\n")
        return {"key": key, "name": name, "tp": str(p), "zustand": "arbeitet", "seit_s": 1.0}
    w.row = row
    return w


def test_all_changed_sessions_in_one_call_unchanged_cost_nothing(welt):
    rows = [welt.row("a", "Text A"), welt.row("b", "Text B")]
    welt.s.runde(rows)
    assert welt.calls == [["rein:Text A", "rein:Text B"]] and not Proz.zuletzt.offen      # only the last own message, cleaned
    welt.t += 600
    welt.s.runde(rows)
    assert len(welt.calls) == 1 and welt.s.fuer("a", welt.t) == {"satz": "Baut etwas.", "satz_s": 600.0}


def test_discarded_or_secret_only_leaves_no_old_sentence(welt):
    welt.s.runde([welt.row("a", "Text A")])
    welt.antwort = lambda t: "Schreibt an Kunde X."
    welt.s.runde([welt.row("a", "Text neu")])
    assert welt.s.fuer("a", welt.t) == {}
    n = len(welt.calls)
    welt.s.runde([welt.row("a", "nur-geheim")])
    assert len(welt.calls) == n and welt.s.fuer("a", welt.t) == {}


def test_without_filter_or_budget_nothing_is_asked(welt, monkeypatch):
    monkeypatch.setattr(Z, "filter_python", lambda env=None: None)
    welt.s.runde([welt.row("a", "Text A")])
    assert welt.calls == [] and welt.log[-1]["grund"] == "kein_filter"
    monkeypatch.setattr(Z, "filter_python", lambda env=None: "/x")
    welt.s.env["VOICEHOOK_SATZ_TOKENS_PER_HOUR"] = "0"
    welt.s.runde([welt.row("a", "Text A")])
    assert welt.calls == [] and welt.log[-1]["grund"] == "budget" and "Text" not in json.dumps(welt.log)


@pytest.mark.parametrize("offen", [True, False])
def test_every_session_gets_its_sentence_in_one_round(welt, offen):
    welt.s.modus(offen)
    rows = [welt.row(f"k{i}", f"Text {i}") for i in range(30)]
    welt.s.runde(rows)
    assert [len(c) for c in welt.calls] == [12, 12, 6]
    assert all(welt.s.fuer(r["key"], welt.t).get("satz") for r in rows)


@pytest.mark.parametrize("offen", [True, False])
def test_failed_call_or_left_out_line_comes_again_next_round(welt, offen):
    welt.s.modus(offen)
    rows = [welt.row(f"k{i}", f"Text {i}") for i in range(14)]
    echt, n = welt.s.modell, []

    def modell(cmd, texte):
        n.append(1)
        if len(n) == 1:
            raise Z.ModellFehler
        d, t = echt(cmd, texte)
        d.pop(0) if len(n) == 2 else None                                  # model skips one line
        return d, t
    welt.s.modell = modell
    welt.s.runde(rows)
    assert sum(bool(welt.s.fuer(r["key"], welt.t)) for r in rows) == 1
    welt.s.runde(rows)
    assert all(welt.s.fuer(r["key"], welt.t) for r in rows)


def test_filter_error_is_no_sentence_and_only_a_class_name(welt, monkeypatch):
    monkeypatch.setattr(Proz, "frage", lambda self, d: (_ for _ in ()).throw(RuntimeError("Text A geheim")))
    welt.s.anstossen([welt.row("a", "Text A")])
    assert welt.s.fuer("a", welt.t) == {} and welt.log == [{"ok": 0, "error": "RuntimeError"}] and not Proz.zuletzt.offen


def test_clock_and_switching_off_during_a_round(welt):
    rows = [welt.row("a", "Text A")]
    welt.antwort = lambda t: (welt.s.leeren(), "Baut etwas.")[1]           # switched off while the model answers
    welt.s.anstossen(rows)
    assert welt.s.stand == {}
    welt.antwort = lambda t: "Baut etwas."
    welt.s.anstossen(rows)
    welt.s.anstossen([welt.row("a", "Text neu")])                          # same five minutes: no second call
    assert len(welt.calls) == 2


def test_open_sends_text_and_sentence_as_they_are(welt, monkeypatch):
    monkeypatch.setattr(Z, "filter_python", lambda env=None: None)         # no filter installed
    monkeypatch.setattr(Proz, "__init__", lambda *a: pytest.fail("filter started"))
    welt.s.modus(True)
    welt.antwort = lambda t: "Wartet auf Herrn Muster von Kunde X, 450 Euro, a@b.de."
    welt.s.runde([welt.row("a", "Text mit Kunde X und a@b.de")])
    assert welt.calls == [["Text mit Kunde X und a@b.de"]]
    assert welt.s.fuer("a", welt.t)["satz"] == "Wartet auf Herrn Muster von Kunde X, 450 Euro, a@b.de."
    assert "Muster" not in json.dumps(welt.log)
    welt.t += 600
    welt.antwort = lambda t: ""
    welt.s.runde([welt.row("a", "Alles klar.")])
    assert welt.s.fuer("a", welt.t)["satz_s"] == 600.0 and "Muster" in welt.s.fuer("a", welt.t)["satz"]
    welt.s.modus(True)
    assert welt.s.fuer("a", welt.t)
    welt.s.modus(False)                                                    # back: open sentences are gone
    assert welt.s.fuer("a", welt.t) == {}


OFFEN_NEIN = ["Passwort: Sommer", "Passwort ist Sommer2026", "Kennwort „Sommer“", "sk-ant-api03-abcDEF123456", "Bearer abcdefghijkl",  # gitleaks:allow
              "Token: ab12cd34", "API-Schlüssel ist x9f8e7", "PIN 4711", "postgres://a:geheim@db", "eyJhbGciOiJIUzI1NiJ9",  # gitleaks:allow
              "9f8e7d6c5b4a39281706f5e4d3c2b1a0"]
OFFEN_JA = ["Das Passwort ist geändert.", "Der Token ist abgelaufen.", "Token fehlt noch, wartet auf Bruno.", "Prüft 3 Schlüssel in orb.",
            "Wartet auf Herrn Muster von Kunde X, 450 Euro, a@b.de, +49 171 2345678.", "Neuer Passwort-Dialog ist fertig.",
            "Commit 51b75329 gepusht, PR 246 offen.", "4883 Token verbraucht."]


@pytest.mark.parametrize("satz", OFFEN_NEIN)
def test_open_holds_back_a_sentence_with_a_secret(welt, satz):
    welt.s.modus(True)
    welt.antwort = lambda t: f"Setzt den Zugang neu, {satz} für alle."
    welt.s.runde([welt.row("a", "Text")])
    assert welt.s.fuer("a", welt.t) == {} and welt.log[-1]["gruende"] == "geheim:1"


@pytest.mark.parametrize("satz", OFFEN_JA)
def test_open_lets_everything_else_through(welt, satz):
    welt.s.modus(True)
    welt.antwort = lambda t: satz
    welt.s.runde([welt.row("a", "Text")])
    assert welt.s.fuer("a", welt.t)["satz"] == satz


def test_secret_pattern_same_as_on_the_server():
    """voicehook-v4 tests/test_agenten_stand.py checks the same hash: change it in both repositories together."""
    assert hashlib.sha256(F.GEHEIM_OPEN.pattern.encode()).hexdigest()[:16] == "5384ca9b871446c3"


def test_block_list_never_in_the_prompt(welt):
    S.vact._private_dir(S.vact.state_root())
    (S.vact.state_root() / Z.NAMEN_DATEI).write_text("Geheimkunde\n")
    welt.s.runde([welt.row("a", "Text")])
    assert Proz.zuletzt.sperr == ["Geheimkunde"]
    assert "Geheimkunde" not in json.dumps([welt.calls, welt.log, Z.modell_cmd(welt.s.env)])


def test_lists_from_file_and_titles():
    S.vact._private_dir(S.vact.state_root())
    (S.vact.state_root() / Z.NAMEN_DATEI).write_text("# Kunden\nHorizont\n\n")
    sperr, erlaubt = Z.listen(["[R] Lou · Muster & Co-Kampagne (Team)", "[R] Horizont · x", "ohne punkt"])
    assert sperr == ["Horizont", "Muster & Co"] and erlaubt == ["lou"]


def test_model_answer_as_list_of_messages_and_low_effort():
    out = json.dumps([{"type": "system"}, {"type": "result", "result": "1|Baut A.\n2|-\n9|Fremd.", "usage": {"input_tokens": 5, "output_tokens": 7}}])
    assert Z.frage_modell(["x"], ["a", "b"], run=lambda *a, **k: N(stdout=out, returncode=0)) == ({0: "Baut A.", 1: ""}, 12)
    for form in ("{}|{}", "{}) {}\n", "{}. {}", "**{}:** {}", "**{}** | {}", "{} | {}"):
        text = "Hier:\n" + "\n".join(form.format(i + 1, f"Baut Teil {i}, fertig um 14:45.") for i in range(12))
        d, _t = Z.frage_modell(["x"], ["t"] * 12, run=lambda *a, _x=text, **k: N(stdout=_x, returncode=0))
        assert d == {i: f"Baut Teil {i}, fertig um 14:45." for i in range(12)}, form
    assert "lass keinen Text aus" in Z.SYSTEM_OPEN and "Nummer|-" not in Z.SYSTEM_OPEN
    for text, rc in ((out, 1), (json.dumps([{"type": "result", "is_error": True, "result": "1|x"}]), 0)):
        with pytest.raises(Z.ModellFehler):
            Z.frage_modell(["x"], ["a"], run=lambda *a, _t=text, _rc=rc, **k: N(stdout=_t, returncode=_rc))


def test_real_child_process_fails_closed():
    with pytest.raises(RuntimeError):
        Z.Prozess(sys.executable, [], [])                                  # no presidio in this environment


# ----- in the state list ------------------------------------------------------------------------------
def test_sentence_travels_only_when_switched_on(monkeypatch, capsys):
    sent = []
    satz = N(modus=lambda o: None, leeren=lambda: sent.append("leer"), anstossen=lambda rows: sent.append("los"), fuer=lambda k, n: {"satz": "Baut.", "satz_s": 1.0})
    s = S.Sammler(http=lambda *a: (sent.append(a[2]), (200, {}))[1], load_device=lambda: {"device_token": "t", "base": "https://x.test"},
                  clock=lambda: NOW, list_fn=lambda c, n, env=None: [{"key": "k", "name": "Leo", "zustand": "still", "seit_s": 1.0, "tp": ""}],
                  saetze=satz)
    S.save_config(True, True)
    s.step()
    assert sent[0]["agenten"][0]["satz"] == "Baut." and sent[1] == "los"
    sent.clear()
    S.save_config(True, False)
    s.step()
    assert sent[0] == "leer" and "los" not in sent


def test_open_command_flag_and_raw_names(capsys, tmp_path):
    assert S.main("open", list_fn=lambda c, n: []) == 0 and "open, only secrets held back" in capsys.readouterr().out
    cfg = S.load_config()
    assert cfg["on"] and cfg["saetze"] and cfg["offen"]
    (tmp_path / "sessions").mkdir()
    (tmp_path / "sessions" / "7.json").write_text(json.dumps({"pid": 7, "sessionId": "s", "name": "Lou a@b.de", "status": "idle"}))
    name = lambda c: S.sessions(c, NOW, root=tmp_path, ps=lambda p: "7 1 claude\n")[0]["name"]
    assert name(cfg) == "Lou a@b.de"
    s = S.Sammler(list_fn=lambda *a, **k: [])
    assert s.body([], NOW, True)["offen"] is True and "offen" not in s.body([], NOW)
    assert S.save_config(True, True)["offen"] is False
    assert "a@b.de" not in name(S.load_config())


def test_saetze_need_the_filter_first(capsys):
    assert S.main("on", saetze=True, list_fn=lambda c, n: []) == 1
    assert S.load_config()["on"] is False and "filter-einrichten" in capsys.readouterr().err
