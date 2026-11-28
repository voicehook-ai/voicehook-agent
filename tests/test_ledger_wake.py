"""Bv5sCimI: the worker's bookkeeping (operator.ledger v1) wakes the agent with a to-do list, only for
a gap not reminded of yet; skipped items carry their reason."""
from voicehook_agent import cli, ledgerwake, midturn, spool

OWN = {"claude-ravi"}


def _pkt(*ids, agent="claude-ravi", v=1):
    return {"v": v, "ts": 1.0, "agent": agent, "thresholds": {"board_stale_s": 600.0},
            "items": [{"id": i, "kind": i.split(":")[0], "since": 5.0, "ref": "x",
                       "hint": f"Hinweis {i}"} for i in ids]}


def test_new_gap_wakes_with_todo_list():
    w = ledgerwake.LedgerWake(clock=lambda: 100.0)
    ev = w.update(_pkt("board_stale:claude-ravi", "question_not_decide:q1"), OWN)
    assert ev["type"] == "ledger" and ev["new"] == ["board_stale:claude-ravi", "question_not_decide:q1"]
    assert [i["id"] for i in ev["items"]] == ev["new"] and ev["skipped"] == []
    assert "offen (2)" in ev["text"] and "Hinweis board_stale:claude-ravi (neu)" in ev["text"]
    assert ev["thresholds"] == {"board_stale_s": 600.0}


def test_reminded_gap_does_not_wake_again_but_is_listed_with_reason():
    w = ledgerwake.LedgerWake()
    assert w.update(_pkt("board_stale:a"), OWN) is not None
    assert w.update(_pkt("board_stale:a"), OWN) is None
    assert w.last == {"n": 1, "new": [], "skipped": [{"id": "board_stale:a", "reason": ledgerwake.SKIP_REMINDED}]}
    ev = w.update(_pkt("board_stale:a", "unanswered_turn:t1"), OWN)   # one more gap: wake, old one listed
    assert ev["new"] == ["unanswered_turn:t1"] and len(ev["items"]) == 2
    assert ev["skipped"] == [{"id": "board_stale:a", "reason": ledgerwake.SKIP_REMINDED}]


def test_closed_gap_is_forgotten_and_wakes_when_it_returns():
    w = ledgerwake.LedgerWake()
    w.update(_pkt("board_stale:a"), OWN)
    assert w.update(_pkt(), OWN) is None and w.last["n"] == 0 and w.reminded == {}
    assert w.update(_pkt("board_stale:a"), OWN)["new"] == ["board_stale:a"]


def test_foreign_or_unknown_packets_never_wake():
    w = ledgerwake.LedgerWake()
    assert w.update(_pkt("board_stale:b", agent="codex-other"), OWN) is None
    assert w.last == {"rejected": "foreign"}
    assert w.update(_pkt("board_stale:b", v=2), OWN) is None and w.last == {"rejected": "version"}
    assert w.update({"v": 1, "items": "x"}, OWN) is None and w.last == {"rejected": "items"}
    assert w.update("x", OWN) is None
    assert w.reminded == {}
    assert w.update(_pkt("board_stale:b", agent=None), OWN) is not None   # older worker: no agent field


def test_invalid_item_is_skipped_visibly():
    w = ledgerwake.LedgerWake()
    p = _pkt("board_stale:a")
    p["items"].append({"id": "bad id!", "hint": "x"})
    p["items"].append("nope")
    ev = w.update(p, OWN)
    assert ev["new"] == ["board_stale:a"]
    assert [s["reason"] for s in ev["skipped"]] == [ledgerwake.SKIP_INVALID] * 2


def test_hint_is_normalized_and_bounded():
    w = ledgerwake.LedgerWake()
    p = _pkt("board_stale:a")
    p["items"][0]["hint"] = "  a \n b  " + "x" * 1000
    ev = w.update(p, OWN)
    assert ev["items"][0]["hint"].startswith("a b ") and len(ev["items"][0]["hint"]) == ledgerwake.HINT_MAX


def test_ledger_is_worker_only_and_wakes_listen_and_mid_turn():
    assert ledgerwake.TOPIC in cli.WORKER_ONLY_TOPICS
    assert "ledger" in spool.WAKE_TYPES and "ledger" in cli.LISTEN_WAKE and "ledger" in midturn.TYPES
    ev = ledgerwake.LedgerWake().update(_pkt("board_stale:a"), OWN)
    t = midturn.text_for({"events": [ev], "now": 0})
    assert "Buchhaltung im Call, offen (1)" in t and "Bestätige kurz" not in t


# ---- end-to-end through the join (fake LiveKit room of test_owner_flags) ----------------- #
def test_join_wakes_next_only_for_the_workers_own_ledger(monkeypatch, tmp_path):
    import asyncio
    import io

    import test_owner_flags as h

    monkeypatch.setenv("VOICEHOOK_AGENT_HOME", str(tmp_path / "vh"))
    monkeypatch.setattr(cli.rtc, "Room", h._Room)

    async def _mint(*a, **k):
        return {"url": "wss://fake", "token": h._jwt({})}

    monkeypatch.setattr(cli, "_mint_token", _mint)
    monkeypatch.setattr("sys.stdin", io.StringIO(""))
    h._Room.instances = []

    async def run():
        join = asyncio.create_task(cli._join(f"https://voicehook.example/r/{h.SLUG}", "me", "Claude",
                                             True, None, model="opus-5.5", idle_timeout=0))
        await h._call({"cmd": "status"})
        await h._call({"cmd": "next", "timeout": 0.1})
        room = h._Room.instances[0]
        out = []
        room.emit(ledgerwake.TOPIC, _pkt("board_stale:me", agent="me"), h.OWN_AGENT)   # forged: dropped
        out.append(await h._call({"cmd": "next", "timeout": 1}))
        room.emit(ledgerwake.TOPIC, _pkt("board_stale:me", agent="me"), h.WORKER)
        out.append(await h._call({"cmd": "next", "timeout": 2}))
        room.emit(ledgerwake.TOPIC, _pkt("board_stale:me", agent="me"), h.WORKER)       # same gap again
        out.append(await h._call({"cmd": "next", "timeout": 1}))
        st = await h._call({"cmd": "status"})
        await h._call({"cmd": "leave"})
        await asyncio.wait_for(join, 5)
        return out, st

    (forged, first, again), st = asyncio.run(run())
    assert forged.get("type") != "ledger" and st["forged_decisions"] == 1
    assert first["type"] == "ledger" and first["new"] == ["board_stale:me"]
    assert again.get("type") != "ledger"
