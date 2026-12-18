"""Start type of a session (`auto`): automatic runs are told apart from interactive ones by where they come from, not by name."""
import json
import os
import time

import pytest

from voicehook_agent import kontoactivity as KA
from voicehook_agent import watchjoin as J
from voicehook_agent import watchsessions as W


def _tp(root, name, *eps, pad=0):
    p = root / "proj" / f"{name}.jsonl"
    p.parent.mkdir(parents=True, exist_ok=True)
    rows = [{"type": "mode"}]
    for ep in eps:
        e = {"type": "user", "cwd": f"/x/{name}", "sessionId": name, "message": {"role": "user", "content": "hi"}}
        rows.append(e | ({"entrypoint": ep} if ep else {}))
    rows += [{"type": "x", "t": "a" * 1000}] * pad
    p.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    return str(p)


@pytest.mark.parametrize("ep,want", [("sdk-cli", True), ("sdk-py", True), ("cli", False), ("claude-vscode", None),
                                     ("sdk", None), ("", None), (None, None), (5, None)])
def test_auto_of(ep, want):
    assert J.auto_of(ep) is want


def test_transcript_auto(tmp_path):
    assert J.transcript_auto(_tp(tmp_path, "a", "sdk-cli")) is True
    assert J.transcript_auto(_tp(tmp_path, "b", "cli")) is False
    assert J.transcript_auto(_tp(tmp_path, "c", None)) is None
    assert J.transcript_auto(_tp(tmp_path, "d", "sdk-cli", "cli")) is False      # continued by hand
    assert J.transcript_auto(_tp(tmp_path, "e", "sdk-cli", pad=200)) is True     # only at the start of a long file
    assert J.transcript_auto("") is None and J.transcript_auto(str(tmp_path / "missing.jsonl")) is None


def test_huge_last_line_never_turns_a_continued_run_automatic(tmp_path):
    def big(name, *eps, size):
        p = _tp(tmp_path, name, *eps)
        with open(p, "a", encoding="utf-8") as f:
            f.write(json.dumps({"type": "x", "t": "a" * size}) + "\n")
        return p
    assert J.transcript_auto(big("a", "sdk-cli", "cli", size=100_000)) is False
    assert J.transcript_auto(big("b", "sdk-cli", size=100_000)) is True
    assert J.transcript_auto(big("c", "sdk-cli", "cli", size=5_000_000)) is None    # unknown, never automatic
    assert J.transcript_auto(big("d", "cli", size=5_000_000)) is False


def test_transcript_auto_ignores_message_text(tmp_path):
    p = tmp_path / "t.jsonl"
    p.write_text(json.dumps({"type": "user", "message": {"content": '{"entrypoint": "sdk-cli"}'}}) + "\n", encoding="utf-8")
    assert J.transcript_auto(str(p)) is None


def test_session_list_carries_auto_and_hides_nothing(tmp_path, monkeypatch):
    for n, ep in (("aaa", "sdk-cli"), ("bbb", "cli"), ("ccc", None)):
        _tp(tmp_path, n, ep)
    monkeypatch.setattr(J, "label_for", lambda stem, tp: f"name {stem}")
    rows = {r["name"]: r for r in W.Lister().build(tmp_path, time.time(), set(), set(), {})}
    assert len(rows) == 3
    assert rows["name aaa"]["auto"] is True and rows["name bbb"]["auto"] is False and "auto" not in rows["name ccc"]


@pytest.mark.parametrize("new,old,want", [("sdk-cli", "sdk-cli", True), ("sdk-cli", "cli", False), ("cli", "sdk-cli", False),
                                          ("sdk-cli", None, None), (None, "sdk-cli", None), (None, "cli", False)])
@pytest.mark.parametrize("in_call", [False, True])
def test_same_name_is_automatic_only_when_all_are(tmp_path, monkeypatch, new, old, want, in_call):
    a, b = _tp(tmp_path, "old", old), _tp(tmp_path, "new", new)
    os.utime(a, (time.time() - 100, time.time() - 100))
    monkeypatch.setattr(J, "label_for", lambda stem, tp: "Alfa")
    rows = W.Lister().build(tmp_path, time.time(), set(), {a} if in_call else set(), {})
    assert len(rows) == 1 and rows[0].get("auto") is want and rows[0]["in_call"] is in_call
    assert b


def _send(monkeypatch, event):
    got = []
    monkeypatch.setattr(KA, "enabled", lambda: True)
    monkeypatch.setattr(KA, "folder_ok", lambda cwd: True)
    monkeypatch.setattr(KA, "credential", lambda: ("https://example.invalid", "t"))
    monkeypatch.setattr(KA, "due", lambda s, t: True)
    monkeypatch.setattr(KA, "label", lambda e: "Alfa")
    assert KA.send("Tests laufen", "s", spawn=got.append, event=event)
    return got[0]


def test_activity_payload(tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_ENTRYPOINT", "cli")
    assert _send(monkeypatch, {"transcript_path": _tp(tmp_path, "a", "sdk-cli")})["auto"] is True   # file before env
    assert _send(monkeypatch, {})["auto"] is False
    monkeypatch.delenv("CLAUDE_CODE_ENTRYPOINT")
    assert "auto" not in _send(monkeypatch, {})


@pytest.mark.parametrize("extra,want", [({"auto": True}, {"auto": True}), ({"auto": False}, {"auto": False}), ({}, {}), ({"auto": "x"}, {})])
def test_activity_post_body(monkeypatch, extra, want):
    seen = []

    class R:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(KA, "credential", lambda: ("https://example.invalid", "t"))
    assert KA.post({"text": "x", **extra}, http=lambda req, timeout: seen.append(json.loads(req.data)) or R()) == 200
    assert seen == [{"text": "x", **want}]
