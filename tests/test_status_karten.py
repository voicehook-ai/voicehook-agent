"""`status`: the voicebot names the Kanban card of each line, `--card N` sends it back (Oliver 17.12.)."""
import asyncio
import json
from types import SimpleNamespace

import pytest

from voicehook_agent import cli, relay


def _ctl(owner, answer=None):
    ctl = cli._Control("room", "claude-x", relay.SayTracker(), relay.EchoSuppressor(False), 0.0)
    ctl.owner_agent = owner
    sent = []

    async def publish_data(data, reliable=True, topic=""):
        b = json.loads(data)
        sent.append(b)
        if answer and "cards_req" in b:
            cli._on_cards(ctl, {"type": "cards", "req": b["cards_req"], **answer})
    ctl.attach(SimpleNamespace(local_participant=SimpleNamespace(identity="claude-x", publish_data=publish_data),
                               remote_participants={}))
    return ctl, sent


def _board(ctl, **b):
    return cli._control_handler(ctl, {"cmd": "board", "board": {"doing": "x", "open": [], "done": [], **b}})


def test_answer_carries_the_card_of_each_line():
    cards = {"doing": 14, "open": [15, None], "done": []}

    async def go():
        ctl, _sent = _ctl(True, {"cards": cards, "refused": [99]})
        out = await _board(ctl, open=["a b", "c d"])
        assert out["ok"] and out["cards"] == cards and out["cards_refused"] == [99]
        assert "cards_req" not in out["board"] and ctl.cards_wait == {}
    asyncio.run(go())


@pytest.mark.parametrize("owner", [False, None])
def test_guest_agent_never_asks(owner):
    async def go():
        ctl, sent = _ctl(owner)
        assert "cards" not in await _board(ctl) and "cards_req" not in sent[0]
    asyncio.run(go())


def test_server_without_the_answer_is_waited_for_once(monkeypatch):
    monkeypatch.setattr(cli, "CARDS_WAIT_S", 0.01)

    async def go():
        ctl, sent = _ctl(True)
        assert "cards" not in await _board(ctl) and ctl.cards_silent
        monkeypatch.setattr(cli, "CARDS_WAIT_S", 60)
        out = await asyncio.wait_for(_board(ctl), 1)      # no second wait, the board still goes out
        assert out["ok"] and len(sent) == 2
        cli._on_cards(ctl, {"req": "late"})               # any answer: ask and wait again
        assert ctl.cards_silent is False
    asyncio.run(go())


def test_only_the_worker_may_answer():
    assert "operator.cards" in cli.WORKER_ONLY_TOPICS


def test_card_flag_belongs_to_the_item_it_follows():
    board = {"doing": "d", "open": ["file", "a", "b"], "done": ["c"]}
    seq = [("doing", "d"), ("card", 14), ("open", "a"), ("open", "b"), ("card", 15), ("done", "c")]
    assert cli.status_cards(seq, board, 2, 1) == {"doing": 14, "open": [None, None, 15], "done": [None]}
    assert cli.status_cards([("doing", "d"), ("open", "a")], board, 1, 0) == {}
    assert cli.status_cards([("card", 3)], {"doing": "text", "open": [], "done": []}, 0, 0)["doing"] == 3


def test_status_command_sends_the_numbers(monkeypatch):
    seen = {}
    monkeypatch.setattr(cli, "_run_client", lambda a: seen.setdefault("req", cli._client_request(a)) and 0)
    monkeypatch.setattr("sys.argv", ["voicehook-agent", "status", "--doing", "Export bauen", "--card", "14",
                                     "--open", "Bericht schreiben"])
    with pytest.raises(SystemExit):
        cli.main()
    assert seen["req"]["board"]["cards"] == {"doing": 14, "open": [None], "done": []}
