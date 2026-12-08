"""0.37.0 caller seat (callerseat.py; server voicehook-v4 #1111, card J8rCaBl0).

A create_call invite without an agent key: the CLI lets the server pick the identity, remembers it per
room (private file) and joins with it again after a restart. The join prints `caller-agent: granted` or
`guest`, never a reason for a guest."""
from __future__ import annotations

import asyncio
import json
import os
import stat

import pytest

cli = pytest.importorskip("voicehook_agent.cli", reason="livekit/httpx not installed in this environment")
from voicehook_agent import callerseat as cs

BASE, SLUG, INV = "https://voicehook.ai", "tide-bright-calm-AB12", "v1.abc.sig"


@pytest.fixture
def state(tmp_path, monkeypatch):
    monkeypatch.setenv("VOICEHOOK_STATE_DIR", str(tmp_path))
    monkeypatch.delenv("VOICEHOOK_AGENT_KEY", raising=False)
    from voicehook_agent import activity
    monkeypatch.setattr(activity, "state_root", lambda: tmp_path)
    return tmp_path


def _mint(monkeypatch, answers):
    """Replace _mint_token: each call takes the next answer (dict = body, int = HTTP status)."""
    calls = []

    async def fake(api_base, slug, identity, **kw):
        calls.append({"identity": identity, **kw})
        a = answers.pop(0)
        if isinstance(a, int):
            raise cli.TokenMintError(a, "x", None)
        return a
    monkeypatch.setattr(cli, "_mint_token", fake)
    return calls


async def _nosleep(_s):
    return None


def _seat(**kw):
    kw.setdefault("transport", "auto")
    kw.setdefault("json_mode", True)
    return asyncio.run(cli._caller_seat(BASE, SLUG, kw.pop("invite", INV), sleep=_nosleep, **kw))


# ---- C1: ask without identity, remember the answer privately ------------------------------------- #
def test_c1_server_picks_identity_and_it_is_stored_private(state, monkeypatch):
    tok = {"token": "t", "url": "u", "identity": "theo-bridge-ab12", "caller_agent": True, "caller_scope": "question"}
    calls = _mint(monkeypatch, [tok])
    assert _seat(name="Theo", model="m") == ("theo-bridge-ab12", tok)
    assert calls == [{"identity": None, "name": "Theo", "model": "m", "op_invite": INV, "username": None, "voice": None}]
    p = cs.path(BASE, SLUG)
    assert json.loads(p.read_text()) == {"v": 1, "identity": "theo-bridge-ab12"}
    assert stat.S_IMODE(p.stat().st_mode) == 0o600 and stat.S_IMODE(p.parent.stat().st_mode) == 0o700
    assert p.parent == state / "caller" and SLUG not in p.name          # room name is not in the path
    assert INV not in p.read_text()


def test_c1_mint_without_identity_sends_no_identity_param(monkeypatch):
    sent = {}

    class _Resp:
        status_code, text = 200, ""
        def json(self): return {"token": "t", "url": "u", "identity": "x-bridge-0001"}

    class _Client:
        def __init__(self, *a, **k): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False
        async def get(self, url, params=None):
            sent.update(params)
            return _Resp()
    monkeypatch.setattr(cli.httpx, "AsyncClient", _Client)
    asyncio.run(cli._mint_token(BASE, SLUG, None, op_invite=INV))
    assert "identity" not in sent and sent["op_invite"] == INV and sent["invite"] == "1"
    asyncio.run(cli._mint_token(BASE, SLUG, "me-1", op_invite=INV))
    assert sent["identity"] == "me-1"                                    # unchanged for everyone else


def test_c1_guest_answer_is_used_but_not_stored(state, monkeypatch):
    tok = {"token": "t", "identity": "theo-bridge-ab12", "caller_agent": False, "guest": True}
    _mint(monkeypatch, [tok])
    assert _seat() == ("theo-bridge-ab12", tok) and not cs.path(BASE, SLUG).exists()


@pytest.mark.parametrize("status", [422, 403, 410, 426, 500])
def test_c1_not_applicable_or_error_falls_back_to_the_local_identity(state, monkeypatch, status):
    calls = _mint(monkeypatch, [status])
    assert _seat() == (None, None) and len(calls) == 1 and not cs.path(BASE, SLUG).exists()


@pytest.mark.parametrize("bad", [None, "", 7, "has space", "a" * 65, "x/../y", "theo-bridge-ab12\n", "\n"])
def test_c1_identity_from_the_server_must_look_like_one(state, monkeypatch, bad):
    _mint(monkeypatch, [{"token": "t", "identity": bad, "caller_agent": True}])
    assert _seat() == (None, None) and not cs.path(BASE, SLUG).exists()


def test_c1_never_asked_with_key_without_invite_or_on_forced_bridge(state, monkeypatch):
    calls = _mint(monkeypatch, [])
    assert _seat(invite=None) == (None, None)
    assert _seat(transport="bridge") == (None, None)
    monkeypatch.setattr(cli.vtransport, "initial_transport", lambda t: ("bridge", "https proxy"))
    assert _seat(transport="auto") == (None, None)                       # auto that starts on the bridge
    monkeypatch.undo()
    monkeypatch.setattr(cli, "_mint_token", lambda *a, **k: calls.append(1))
    monkeypatch.setenv("VOICEHOOK_AGENT_KEY", "vhak_" + "a" * 40)
    monkeypatch.setattr(cli.vagentkey, "for_base", lambda k, b: "vhak_x")
    assert _seat() == (None, None) and calls == []


# ---- C2: restart with the remembered identity; 409 waits up to the existing limit ---------------- #
def test_c2_restart_uses_the_stored_identity_without_a_request(state, monkeypatch):
    assert cs.save(BASE, SLUG, "theo-bridge-ab12")
    calls = _mint(monkeypatch, [])
    assert _seat() == ("theo-bridge-ab12", None) and calls == []
    assert cs.load(BASE, "other-room-AB12") is None and cs.load("https://other.example", SLUG) is None


def test_c2_no_human_yet_waits_and_retries_then_gets_the_seat(state, monkeypatch, capsys):
    tok = {"token": "t", "identity": "theo-bridge-ab12", "caller_agent": True}
    calls = _mint(monkeypatch, [409, 409, tok])
    assert _seat() == ("theo-bridge-ab12", tok) and len(calls) == 3
    assert capsys.readouterr().err.count("no human in the room yet") == 1


def test_c2_gives_up_at_the_existing_limit_with_exit_6(state, monkeypatch, capsys):
    n = int(cli.NO_HUMAN_WAIT_MAX_S / cli.NO_HUMAN_RETRY_S) + 1
    calls = _mint(monkeypatch, [409] * (n + 5))
    assert _seat() == 6 and len(calls) == n
    assert "still no human in the room" in capsys.readouterr().err


def test_c2_stored_file_is_never_trusted_blindly(state):
    p = cs.path(BASE, SLUG)
    p.parent.mkdir(parents=True)
    for junk in ("", "nope", "[]", '{"identity": 5}', '{"identity": "a b"}', '{"identity": "' + "a" * 70 + '"}'):
        p.write_text(junk)
        assert cs.load(BASE, SLUG) is None
    p.unlink()
    target = state / "elsewhere.json"
    target.write_text('{"v": 1, "identity": "planted-0001"}')
    os.symlink(target, p)
    assert cs.load(BASE, SLUG) is None                                   # a symlink is not followed
    assert cs.save(BASE, SLUG, "theo-bridge-ab12") and not p.is_symlink()
    assert json.loads(target.read_text())["identity"] == "planted-0001"  # and never written through
    assert cs.save(BASE, SLUG, "a b") is False


def test_pre_fetched_token_is_used_once(monkeypatch):
    """The answer of the identity request is the join's first token; a reconnect asks again."""
    pre = [{"token": "t1"}]
    assert (pre.pop() if pre else None) == {"token": "t1"} and (pre.pop() if pre else None) is None
    import inspect
    src = inspect.getsource(cli._connect_and_listen)
    assert "pre_tok.pop() if pre_tok else None" in src and "pre_tok=pre_tok" in inspect.getsource(cli._join)


# ---- C3: one state line ----------------------------------------------------------------------------- #
@pytest.mark.parametrize(("tok", "want"), [
    ({"caller_agent": True, "caller_scope": "last_sentence"}, ("caller-agent: granted", {"caller_agent": True, "caller_scope": "last_sentence"})),
    ({"caller_agent": True}, ("caller-agent: granted", {"caller_agent": True})),
    ({"guest": True, "hint": "full access: the owner's agent link or an agent key", "caller_agent": False}, ("guest", {"guest": True})),
    ({"owner_agent": True, "caller_agent": False, "guest": False}, None),   # the owner-agent line exists already
    ({"token": "t"}, None),                                                  # older server
    (None, None),
])
def test_c3_state_line(tok, want):
    assert cs.state_line(tok) == want


def test_c3_guest_line_never_carries_a_reason():
    line, extra = cs.state_line({"guest": True, "hint": "x", "guest_reason": "account"})
    assert line == "guest" and extra == {"guest": True}
