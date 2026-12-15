"""Gedächtnis-Befehle (Plan 15.12., Teil C): login/logout, invite, crawl."""
from __future__ import annotations

import json
import os

import pytest

from voicehook_agent import cli
from voicehook_agent import device as vdev
from voicehook_agent import multisession as vmulti
from voicehook_agent import wissen as w

DEV_TOKEN = "vhdv_" + "t" * 3 + "-gedaechtnis"   # zerlegt, kein echter Schlüssel (gitleaks)
RELAY_TOKEN = "relay" + "." + "x" * 8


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
    def __init__(self, calls, helpers_status=200):
        self.calls, self.helpers_status, self.seen = calls, helpers_status, []

    def __call__(self, method, url, body, token, timeout):
        assert token == DEV_TOKEN
        self.seen.append((method, url.split("voicehook.ai", 1)[1], body))
        if url.endswith("/api/device/calls?wait=0"):
            return 200, {"calls": self.calls}
        if url.endswith("/helpers"):
            if self.helpers_status != 200:
                return self.helpers_status, {"detail": "x"}
            return 200, {"helpers": [{"label": lab, "url": "https://voicehook.ai/api/bridge/activity/relay",
                                      "token": RELAY_TOKEN, "expires_at": 4_000_000_000.0}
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
