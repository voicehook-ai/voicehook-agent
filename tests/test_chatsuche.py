"""0.38.0 chatsuche.py: the join answers Delta's `delta.chatsuche` from a local chat index."""
import asyncio
import json
import os
import stat
import sys

import pytest

from voicehook_agent import chatsuche as cs
from voicehook_agent import cli


def _fake(tmp_path, body: str, mode: int = 0o700):
    """A fake search program (python), records its argv in argv.json next to it."""
    p = tmp_path / "suche"
    rec = tmp_path / "argv.json"
    p.write_text(f"#!{sys.executable}\nimport json, sys\n"
                 f"open({str(rec)!r}, 'w').write(json.dumps(sys.argv[1:]))\n{body}\n")
    os.chmod(p, mode)
    return p, rec


ROWS = [{"bereich": "voicehook", "ts": "2026-12-10 09:15", "head": "-home-someone-myrepo",
         "session": "abcdef12", "rolle": "assistant", "score": -3.2,
         "text": "Signatur-Login im Cockpit fertig, Datei /home/someone/repo/x.py geändert"}]


def _env(p):
    return {cs.ENV_BIN: str(p)}


def run(coro):
    return asyncio.run(coro)


# --- program checks (security review: regular file, own user, not g+w / o+w) ---------------

def test_missing_program_is_not_set_up(tmp_path):
    assert cs.resolve_bin(_env(tmp_path / "gibtsnicht")) == (None, "fehlt")
    assert run(cs.run("frage", env=_env(tmp_path / "gibtsnicht"))) == {"ok": False, "grund": "nicht_eingerichtet"}


def test_own_program_is_accepted(tmp_path):
    p, _ = _fake(tmp_path, "print('[]')")
    real, why = cs.resolve_bin(_env(p))
    assert why == "ok" and real == os.path.realpath(p)


@pytest.mark.parametrize("extra", [stat.S_IWGRP, stat.S_IWOTH])
def test_group_or_other_writable_is_refused(tmp_path, extra):
    p, rec = _fake(tmp_path, "print('[]')", 0o700 | extra)
    os.chmod(p, 0o700 | extra)
    assert cs.resolve_bin(_env(p)) == (None, "fremd_beschreibbar")
    assert run(cs.run("frage", env=_env(p)))["grund"] == "nicht_eingerichtet"
    assert not rec.exists()   # never started


def test_foreign_owner_is_refused(tmp_path, monkeypatch):
    p, rec = _fake(tmp_path, "print('[]')")
    monkeypatch.setattr(os, "getuid", lambda: os.stat(p).st_uid + 1)
    assert cs.resolve_bin(_env(p)) == (None, "fremder_besitzer")
    assert run(cs.run("frage", env=_env(p)))["grund"] == "nicht_eingerichtet"
    assert not rec.exists()


def test_symlink_target_is_checked(tmp_path):
    p, _ = _fake(tmp_path, "print('[]')", 0o772)
    os.chmod(p, 0o772)
    link = tmp_path / "link"
    link.symlink_to(p)
    assert cs.resolve_bin(_env(link)) == (None, "fremd_beschreibbar")
    os.chmod(p, 0o700)
    assert cs.resolve_bin(_env(link))[1] == "ok"


def test_directory_is_refused(tmp_path):
    d = tmp_path / "dir"
    d.mkdir(mode=0o700)
    assert cs.resolve_bin(_env(d)) == (None, "keine_datei")


def test_not_set_up_reason_never_names_the_path(tmp_path):
    p, _ = _fake(tmp_path, "print('[]')", 0o777)
    os.chmod(p, 0o777)
    run(cs.run("frage", env=_env(p)))
    from voicehook_agent import activity as vact
    log = (vact.state_root() / cs.LOG_NAME).read_text()
    assert "fremd_beschreibbar" in log and str(tmp_path) not in log and "frage" not in log


# --- argv / question --------------------------------------------------------------------------

def test_argv_fixed_area_and_one_argument():
    a = cs.argv("/x/suche", "voicehook", "$(id); rm -rf ~")
    assert a == ["/x/suche", "--bereich", "voicehook", "-n", "8", "--json", "--", "$(id); rm -rf ~"]
    assert cs.argv("/x/suche", "alle", "q")[1:3] == ["--bereich", "alle"]   # all four allowed
    for bad in ("privat", "alle; rm", "ALLE"):
        with pytest.raises(ValueError):
            cs.argv("/x/suche", bad, "q")


ALL4 = ("voicehook", "salesengine", "org", "unzugeordnet")
ALL3 = ("voicehook", "salesengine", "org")


def test_default_allows_every_area_but_privat():
    assert cs.ERLAUBTE_BEREICHE == ALL4
    assert cs.areas(None) == ALL4 and cs.areas("alle") == ALL4 and cs.areas("ALLE") == ALL4
    assert cs.areas("salesengine") == ("salesengine",) and cs.areas("org") == ("org",)
    assert cs.areas("privat") is None and cs.areas(3) is None and cs.areas("alle; rm") is None


def test_only_voicehook_allowed(monkeypatch):
    monkeypatch.setattr(cs, "ERLAUBTE_BEREICHE", ("voicehook",))
    assert cs.areas(None) == ("voicehook",) and cs.areas("salesengine") is None
    with pytest.raises(ValueError):
        cs.argv("/x/suche", "alle", "q")   # the program's alle would be more than allowed


def test_privat_never_even_if_listed(monkeypatch):
    monkeypatch.setattr(cs, "ERLAUBTE_BEREICHE", ("voicehook", "privat", "alle"))
    assert cs.areas("privat") is None and cs.areas(None) == ("voicehook",)


def test_refused_area_never_starts_the_program(tmp_path, monkeypatch):
    p, rec = _fake(tmp_path, "print('[]')")
    for b in ("privat", "alle; rm", ["voicehook"]):
        assert run(cs.run("frage", b, env=_env(p))) == {"ok": False, "grund": "bereich_unzulaessig"}
    monkeypatch.setattr(cs, "ERLAUBTE_BEREICHE", ("voicehook",))
    assert run(cs.run("frage", "salesengine", env=_env(p)))["grund"] == "bereich_unzulaessig"
    assert not rec.exists()


def test_default_alle_is_one_run_with_program_alle(tmp_path):
    p, rec = _fake(tmp_path, "print(json.dumps([{'bereich': b, 'ts': 't', 'head': 'h', 'text': b}"
                             " for b in ('salesengine', 'privat', 'org')]))")
    res = run(cs.run("frage", env=_env(p)))
    assert json.loads(rec.read_text())[:2] == ["--bereich", "alle"]
    assert [h["bereich"] for h in res["treffer"]] == ["salesengine", "org"]   # privat row dropped


def test_alle_with_fewer_allowed_runs_each_and_merges(tmp_path, monkeypatch):
    monkeypatch.setattr(cs, "ERLAUBTE_BEREICHE", ALL3)
    p, _ = _fake(tmp_path, "a = sys.argv[2]\n"
                 "print(json.dumps([{'bereich': a, 'ts': 't', 'head': 'h', 'text': a + ' x',"
                 " 'score': {'voicehook': -1, 'salesengine': -5, 'org': -3}[a]}]))")
    res = run(cs.run("frage", env=_env(p)))
    assert [h["bereich"] for h in res["treffer"]] == ["salesengine", "org", "voicehook"]
    assert all(set(h) == {"bereich", "zeit", "head", "text"} for h in res["treffer"])


def test_question_cut_and_cleaned():
    assert cs.clean_query("a\x00b\n  c" + "x" * 500) == ("a b c" + "x" * 500)[:200]
    assert cs.clean_query(None) == "" and cs.clean_query(["x"]) == ""


def test_shell_characters_run_without_error_and_stay_literal(tmp_path):
    marker = tmp_path / "pwned"
    p, rec = _fake(tmp_path, "print('[]')")
    q = f"$(touch {marker}); rm -rf {tmp_path} `id` | cat"
    res = run(cs.run(q, env=_env(p)))
    assert res == {"ok": True, "treffer": []}
    assert json.loads(rec.read_text()) == ["--bereich", "alle", "-n", "8", "--json", "--", q]
    assert not marker.exists() and p.exists()


def test_question_starting_with_dash_is_not_an_option(tmp_path):
    p, rec = _fake(tmp_path, "print('[]')")
    run(cs.run("--bereich salesengine", "voicehook", env=_env(p)))
    got = json.loads(rec.read_text())
    assert got[:6] == ["--bereich", "voicehook", "-n", "8", "--json", "--"] and got[6:] == ["--bereich salesengine"]


def test_timeout(tmp_path):
    p, _ = _fake(tmp_path, "import time; time.sleep(5)")
    assert run(cs.run("frage", env=_env(p), timeout=0.3)) == {"ok": False, "grund": "timeout"}


def test_program_error(tmp_path):
    p, _ = _fake(tmp_path, "sys.exit(1)")
    assert run(cs.run("frage", env=_env(p))) == {"ok": False, "grund": "fehler"}


# --- output: only excerpts, time, head ---------------------------------------------------------

def test_parse_keeps_only_time_head_excerpt(tmp_path):
    p, _ = _fake(tmp_path, f"print({json.dumps(json.dumps(ROWS))})")
    res = run(cs.run("Signatur-Login Cockpit", env=_env(p)))
    assert res["ok"] and len(res["treffer"]) == 1
    h = res["treffer"][0]
    assert set(h) == {"bereich", "zeit", "head", "text"}
    assert h["zeit"] == "2026-12-10 09:15" and h["head"] == "myrepo"
    assert "/home/" not in h["text"] and "<pfad>" in h["text"] and "abcdef12" not in json.dumps(h)


def test_parse_caps_and_drops_other_areas():
    rows = [{"bereich": "voicehook", "ts": "t", "head": "h", "text": "x" * 1000} for _ in range(20)]
    rows.insert(0, {"bereich": "salesengine", "ts": "t", "head": "h", "text": "testwall_ro calendly"})
    hits = cs.parse(json.dumps(rows), "voicehook")
    assert len(hits) == 8 and all(len(h["text"]) <= 300 for h in hits)
    assert not any("testwall" in h["text"] for h in hits)


def test_parse_garbage():
    assert cs.parse("kein json", "org") == [] and cs.parse('{"a": 1}', "org") == [] and cs.parse("[1, null]", "org") == []


# --- request / answer ---------------------------------------------------------------------------

def test_only_owner_main_agent_searches(tmp_path):
    p, rec = _fake(tmp_path, "print('[]')")
    for owner in (False, None):
        assert run(cs.answer({"id": "a1", "q": "x"}, owner, env=_env(p))) == \
            {"id": "a1", "ok": False, "grund": "kein_haupt_agent"}
    assert not rec.exists()
    assert run(cs.answer({"id": "a1", "q": "x"}, True, env=_env(p))) == {"id": "a1", "ok": True, "treffer": []}


def test_invalid_request_gets_no_answer():
    assert run(cs.answer({"id": "../x", "q": "x"}, True)) is None
    assert run(cs.answer("x", True)) is None


def test_join_publishes_only_to_the_worker(tmp_path, monkeypatch):
    p, _ = _fake(tmp_path, f"print({json.dumps(json.dumps(ROWS))})")
    monkeypatch.setenv(cs.ENV_BIN, str(p))
    sent = []

    class LP:
        async def publish_data(self, data, **kw):
            sent.append((json.loads(data), kw))

    class Room:
        local_participant = LP()

    run(cli._answer_chatsuche(Room(), "agent-worker", {"id": "r1", "q": "Signatur-Login Cockpit"}, True))
    (pkt, kw), = sent
    assert kw == {"reliable": True, "topic": "delta.chatsuche_result", "destination_identities": ["agent-worker"]}
    assert pkt["id"] == "r1" and pkt["ok"] and len(pkt["treffer"]) == 1


def test_topic_is_worker_only():
    assert "delta.chatsuche" in cli.WORKER_ONLY_TOPICS


# --- optional: the real local index (only where it is set up) ------------------------------------

_REAL = os.environ.get("VOICEHOOK_CHATSUCHE_REAL") == "1"


@pytest.mark.skipif(not _REAL, reason="nur mit eingerichtetem lokalem Chat-Index (VOICEHOOK_CHATSUCHE_REAL=1)")
def test_real_index_cases():
    pos = run(cs.run("Signatur-Login Cockpit", "voicehook"))
    assert pos["ok"] and len(pos["treffer"]) >= 1
    vh = run(cs.run("testwall_ro calendly", "voicehook"))
    assert vh["ok"] and not any("testwall" in h["text"].lower() for h in vh["treffer"])
    se = run(cs.run("testwall_ro calendly", "salesengine"))
    assert se["ok"] and len(se["treffer"]) >= 1
    assert run(cs.run("x", "privat"))["grund"] == "bereich_unzulaessig"
    assert run(cs.run("$(id); rm"))["ok"]
    alle = run(cs.run("Signatur-Login Cockpit"))
    assert alle["ok"] and alle["treffer"] and {h["bereich"] for h in alle["treffer"]} <= set(ALL4)


# --- `voicehook-agent suche` ---------------------------------------------------------------

def _suche(monkeypatch, p, *argv):
    monkeypatch.setenv(cs.ENV_BIN, str(p))
    with pytest.raises(SystemExit) as e:
        cli.main(["suche", *argv])
    return e.value.code


def test_suche_prints_hits(tmp_path, monkeypatch, capsys):
    p, rec = _fake(tmp_path, f"print(json.dumps({ROWS!r}))")
    assert _suche(monkeypatch, p, "Signatur Login") == 0
    out = capsys.readouterr().out
    assert "2026-12-10 09:15 · myrepo" in out and "Signatur-Login" in out
    assert "/home/someone" not in out and "abcdef12" not in out
    assert json.loads(rec.read_text())[-2:] == ["--", "Signatur Login"]


def test_suche_refused_is_not_no_hits(tmp_path, monkeypatch, capsys):
    p, _ = _fake(tmp_path, "sys.exit(3)")
    assert _suche(monkeypatch, p, "frage") == 3
    cap = capsys.readouterr()
    assert "Gesperrt" in cap.err and "Keine Treffer" not in cap.out + cap.err
    assert _suche(monkeypatch, p, "frage", "--json") == 3
    assert json.loads(capsys.readouterr().out) == {"ok": False, "grund": "gesperrt"}


def test_suche_no_hits_error_and_not_set_up_differ(tmp_path, monkeypatch, capsys):
    p, _ = _fake(tmp_path, "print('[]')")
    assert _suche(monkeypatch, p, "frage") == 0
    assert "Keine Treffer." in capsys.readouterr().out
    p, _ = _fake(tmp_path, "sys.exit(1)")
    assert _suche(monkeypatch, p, "frage") == 1
    assert _suche(monkeypatch, tmp_path / "gibtsnicht", "frage") == 4
    assert _suche(monkeypatch, p, "  ") == 2
    assert "Keine Treffer" not in capsys.readouterr().out


def test_suche_program_sees_the_callers_directory_and_environment(tmp_path, monkeypatch, capsys):
    """The program recognizes the caller by itself: working directory and TMUX must pass unchanged."""
    p, _ = _fake(tmp_path, "import os\nprint(json.dumps([{'bereich': 'org', 'ts': '', 'head': 'x',"
                           " 'text': os.path.basename(os.getcwd()) + ' ' + os.environ.get('TMUX', '-')}]))")
    d = tmp_path / "kundenordner"
    d.mkdir()
    monkeypatch.chdir(d)
    monkeypatch.setenv("TMUX", "tmuxwert")
    assert _suche(monkeypatch, p, "frage") == 0
    assert "kundenordner tmuxwert" in capsys.readouterr().out


@pytest.mark.parametrize("opt", ["--bereich", "--head", "--kunde"])
def test_suche_has_no_option_for_caller_or_area(tmp_path, monkeypatch, opt):
    p, rec = _fake(tmp_path, "print('[]')")
    assert _suche(monkeypatch, p, "frage", opt, "org") == 2
    assert not rec.exists()
