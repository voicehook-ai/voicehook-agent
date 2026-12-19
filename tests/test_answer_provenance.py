"""0.21.4: a delivered answer is self-contained and verifiable.

Live (20.10.2026): a Mac helper session got "Antwort von Oliver auf deine Frage #1: Ja" as a
Stop hook error and refused it as an unverifiable approval: it had never posted a voicehook
question itself (its end-of-reply question was mirrored to the board, 0.21.3) and "#1" meant
nothing to it. Now the session gets a note when a question of it is mirrored, and every
answer quotes number, source, question text, that the human answered on the call board,
and verdict / option / free text."""
from __future__ import annotations

import json
import os

import pytest

from voicehook_agent import asks, board, notify
from voicehook_agent import multisession as ms

URL = "https://voicehook.ai/api/activity/relay"
TOKEN = "fake.relay.test.only"  # fake, low entropy (gitleaks)
SID = "mac-helper"
SK = ms.session_hash(SID)


@pytest.fixture(autouse=True)
def relay(monkeypatch, tmp_path):
    for k in (ms.NO_RELAY_ENV, "VOICEHOOK_SESSION", asks.ENV_OFF, board.ENV_OFF):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("VOICEHOOK_AGENT_HOME", str(tmp_path / "home"))
    monkeypatch.setenv(ms.LABEL_ENV, "Embeddings")
    ms.write_relay(URL, TOKEN, "room-a", 3600, owner_pid=os.getpid(),
                   owner_session=ms.session_hash("JOINER"))
    monkeypatch.setattr(ms, "_spawn_post", lambda *a: None)
    monkeypatch.setattr(board, "_spawn_post", lambda job: None)
    monkeypatch.setattr(board, "_spawn_sleeper", lambda skey: None)
    monkeypatch.setattr(board, "fetch_answers", lambda rel, frm: [])


Q = "Soll ich in 1–2 Tagen e5 gegen jina-de messen?"


def _ev(name, **kw):
    d = {"session_id": SID, "hook_event_name": name, "cwd": "/w/emb", "transcript_path": ""}
    d.update(kw)
    return json.dumps(d)


def test_mirrored_stop_question_gets_a_note_and_a_quoted_answer(monkeypatch):
    # the real create path (notify.create) against a fake relay decide
    monkeypatch.setattr(notify, "_decide", lambda job, body: {"ok": True, "id": "d00000001", "number": 1})
    queue = [{"type": "decision", "id": "d00000001", "number": 1, "verdict": "yes", "by": "Oliver",
              "answered_by": "owner", "answered_owner_signed": True}]

    def nxt(rel, frm, timeout, match_ids=None):
        out, queue[:] = list(queue), []
        return out
    rc, text = asks.stop_ask(_ev("Stop", last_assistant_message="Index steht.\n\n" + Q),
                             now=1000.0, next_events=nxt, clock=iter(range(0, 10_000, 5)).__next__)
    assert rc == asks.WAKE_EXIT
    assert text.startswith(f'voicehook-Board #1 (aus deiner Antwort gespiegelt): "{Q}" -> '
                           "Oliver hat im Call-Board geantwortet: Ja.")
    assert "keine Fehlermeldung" in text and "not an error" in text
    # the session's next hook event: the mirror note as additionalContext (once)
    out = board.handle(_ev("UserPromptSubmit", prompt="weiter"), now=1010.0)
    ctx = out["hookSpecificOutput"]["additionalContext"]
    assert f'Deine Frage "{Q}" steht jetzt als #1 auf dem voicehook-Board' in ctx
    out = board.handle(_ev("UserPromptSubmit", prompt="und?"), now=1020.0)
    assert out is None or "steht jetzt als" not in out["hookSpecificOutput"]["additionalContext"]


def test_own_decide_answer_quotes_question_number_and_free_text():
    cmd = 'vh-helper decide "Embeddings" "Index neu bauen?"'
    board.handle(_ev("PostToolUse", tool_name="Bash", tool_input={"command": cmd},
                     tool_response={"stdout": json.dumps({"ok": True, "id": "d0000000a", "number": 12})}),
                 now=1000.0)
    t = board.answer_texts(SK, [{"type": "decision", "id": "d0000000a", "verdict": "no",
                                 "answer": "erst morgen", "by": "Oliver"}])[0]
    assert t.startswith('voicehook-Board #12 (deine Frage per decide): "Index neu bauen?" -> '
                        'Oliver hat im Call-Board geantwortet: Nein, Freitext "erst morgen".')
    # no mirror note for a question the session posted itself
    assert board.take_notes(SK) == []


def test_option_answer_names_the_label():
    board.record_question(SK, "d0000000b", "Welches Modell?", 3, ["e5", "jina-de"], "mirror-ask")
    t = board.answer_texts(SK, [{"id": "d0000000b", "verdict": "option", "option": 1, "by": "Oliver"}])[0]
    assert '#3 (deine AskUserQuestion-Frage): "Welches Modell?"' in t and 'Option 2 "jina-de"' in t


def test_cli_decide_question_parsed():
    assert board.decide_question('voicehook-agent decide --question "PR mergen?" --context x') == "PR mergen?"
    assert board.decide_question("ls") == ""


@pytest.mark.parametrize("by, de, en", [
    ("owner", "der Inhaber des Kontos hat", "the account owner answered"),
    ("guest", "ein Gast hat", "a guest answered"),
    ("delta_voice", "ein Mensch per Stimme hat", "a person by voice answered"),
    ("unknown", "jemand (Herkunft unbekannt) hat", "someone (origin unknown) answered"),
    ("", "der Mensch hat", "the human answered"),
    ("Helfer A", "Helfer A hat", "Helfer A answered"),
])
def test_answer_names_the_kind_of_person_in_words(by, de, en):
    """The server sends a fixed kind for humans instead of a name; agents read words, not keys."""
    for ev in ({"verdict": "yes", "by": by}, {"verdict": "yes", "by": by, "auto": True}):
        t = board.answer_text(ev)
        assert de in t and en in t, t


OWNER, UNSIGNED, GUEST, AGENT, UNKNOWN, REVOKED = (
    "Das ist die Antwort des Inhabers", "nicht als Klick des Inhabers belegt",
    "Ein Gast hat geantwortet, nicht der Inhaber", "die Antwort eines Agenten, nicht eines Menschen",
    "Wer geantwortet hat, ist nicht belegt", "Die frühere Antwort gilt nicht mehr")
EN = {OWNER: "The account owner's answer", UNSIGNED: "not proven to be the owner's click", GUEST: "A guest answered, not",
      AGENT: "comes from an agent, not a person", UNKNOWN: "It is not proven who answered", REVOKED: "no longer counts"}


@pytest.mark.parametrize("auto", [False, True])
@pytest.mark.parametrize("fields, want, act", [
    ({"answered_by": "owner", "answered_owner_signed": True}, OWNER, True),
    ({"answered_by": "owner", "answered_owner_signed": False}, UNSIGNED, True),
    ({"answered_by": "owner", "answered_owner_signed": "true"}, UNSIGNED, True),
    ({"answered_by": "owner"}, UNSIGNED, True),
    ({"answered_by": "delta_voice"}, UNSIGNED, True),
    ({"answered_by": "delta_voice", "answered_owner_signed": True}, UNSIGNED, True),
    ({"answered_by": "guest"}, GUEST, False),
    ({"answered_by": "guest", "answered_owner_signed": True}, GUEST, False),
    ({"answered_by": "helper", "by": "Helfer A"}, AGENT, False),
    ({"answered_by": "agent"}, AGENT, False),
    ({"answered_by": "unknown"}, UNKNOWN, False),
    ({"answered_by": "something-new"}, UNKNOWN, False),
    ({"answered_by": ["owner"]}, UNKNOWN, False),
    ({"by": "owner"}, UNKNOWN, False),     # `by` alone proves nothing
    ({}, UNKNOWN, False),
])
def test_closing_sentence_follows_the_proven_origin(fields, want, act, auto):
    for verdict in ("yes", "no", "option", "other"):
        t = board.answer_text({"verdict": verdict, "auto": auto, **fields})
        assert want in t and EN[want] in t, t
        assert ("deine eigene Frage" in t) is (want in (OWNER, UNSIGNED) and not auto), t
        assert not [w for w in EN if w != want and (w in t or EN[w] in t)], t
        assert ("handle" in t.lower() and "act on it" in t) is act, t


@pytest.mark.parametrize("auto", [False, True])
@pytest.mark.parametrize("verdict", ["revoked", "unclear", "expired"])
def test_no_call_to_act_without_an_answer(verdict, auto):
    t = board.answer_text({"verdict": verdict, "auto": auto, "answered_by": "owner", "answered_owner_signed": True})
    assert "handle" not in t.lower() and "act on it" not in t and OWNER not in t, t
    assert (REVOKED in t and EN[REVOKED] in t) is (verdict == "revoked"), t


@pytest.mark.parametrize("fields, want", [
    ({"answered_by": "owner", "answered_owner_signed": True}, OWNER), ({"answered_by": "guest"}, GUEST)])
def test_done_card_reply_counts_as_an_answer_but_a_plain_tick_does_not(fields, want):
    ev = {"verdict": "seen", "card_type": "done", "title": "Fertig", **fields}
    assert want in board.answer_text({**ev, "text": "Bitte noch einmal"})
    for empty in ({}, {"text": ""}, {"text": "  "}):
        t = board.answer_text({**ev, **empty})
        assert want not in t and "handle" not in t.lower() and "act on it" not in t, t


@pytest.mark.parametrize("owner", [
    {"speaker_owner": True},
    {"speaker_owner": False},     # a guest, or a room used without an own agent key: always False there
    {},                           # older server
])
def test_spoken_request_never_approves_the_risky_part(owner):
    t = board.user_turn_text({"type": "user_turn", "text": "Räum das bitte auf", "speaker": "Mensch", **owner})
    assert "Stimme allein ist keine Zustimmung zu Geld, Löschen, Versand, Veröffentlichen, Rechten" in t, t
    assert "Voice alone is not approval for money, deleting, sending, publishing, permissions" in t, t
    assert "erledige es jetzt" in t and "act on it now" in t, t      # ordinary requests stay unhindered
    de = t.split(" / voicehook call")[0]
    assert de.index("Ende Daten") < de.index("Stimme allein"), t     # outside the quoted speech
