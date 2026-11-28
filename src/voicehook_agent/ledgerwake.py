"""Bookkeeping reminders (Trello card Bv5sCimI, Oliver 10.11.: "Sessionwatcher und CLI sind dasselbe
... wie eine Buchhaltung").

The call's worker keeps a ledger per agent (server voicehook-v4 ledger.py, topic `operator.ledger`, v1):
gaps only it can see (board not updated, a routed question without answer, a question asked only as
activity instead of `decide`, status "waiting" without a decision card). Each packet is the WHOLE
state for this agent (`items: []` = all done); the worker sends it when the set of ids changes.

This module turns those packets into ONE `next` event of type `ledger`, a to-do list that wakes the
agent, but only for a real gap:

* only from the worker (cli.py: WORKER_ONLY_TOPICS) and only this agent's own state (`agent` is one of
  our identities or absent);
* wake only when an id is open that this join has not reminded of yet; an id that is still open and
  was already reminded of is listed as skipped with its reason, never silently dropped;
* a gap that closes (its id leaves the state) is forgotten, so it wakes again when it comes back;
* no fixed limits of our own: timing comes from the worker's thresholds (sent with the packet), every
  open item is in the event.

Never logs or prints a hint: stdout gets counts only (cli.py). Stdlib only, never raises.
"""
from __future__ import annotations

import re
import time

TOPIC = "operator.ledger"
TYPE = "ledger"
VERSION = 1
ID_RX = re.compile(r"^[A-Za-z0-9_.:@+-]{1,200}$")
HINT_MAX = 300

SKIP_REMINDED = "schon erinnert, noch offen"
SKIP_INVALID = "ungültiger Eintrag"


def _clean(v: object, n: int) -> str:
    return " ".join(str(v or "").split())[:n]


class LedgerWake:
    """What this join already reminded its agent of (ids only, in memory)."""

    def __init__(self, clock=time.time) -> None:
        self._clock = clock
        self.reminded: dict[str, float] = {}   # id -> reminded at
        self.last: dict = {}                    # counts of the last packet (for `status`/tests)

    def update(self, payload: object, own: set[str]) -> dict | None:
        """One `operator.ledger` packet -> a `ledger` event (wake) or None. `self.last` always says
        what happened: {n, new, skipped: [{id, reason}], rejected?}."""
        if not isinstance(payload, dict) or payload.get("v") != VERSION:
            self.last = {"rejected": "version"}
            return None
        agent = payload.get("agent")
        if agent is not None and agent not in own:
            self.last = {"rejected": "foreign"}
            return None
        raw = payload.get("items")
        if not isinstance(raw, list):
            self.last = {"rejected": "items"}
            return None
        now = self._clock()
        items: list[dict] = []
        skipped: list[dict] = []
        for it in raw:
            iid = it.get("id") if isinstance(it, dict) else None
            if not (isinstance(iid, str) and ID_RX.fullmatch(iid)):
                skipped.append({"id": _clean(iid, 64), "reason": SKIP_INVALID})
                continue
            out = {"id": iid, "kind": _clean(it.get("kind"), 40), "hint": _clean(it.get("hint"), HINT_MAX)}
            try:
                out["since"] = float(it.get("since"))
            except (TypeError, ValueError):
                pass
            items.append(out)
        open_ids = {i["id"] for i in items}
        for iid in list(self.reminded):
            if iid not in open_ids:      # closed by itself: forget, so it wakes again if it returns
                del self.reminded[iid]
        new = [i["id"] for i in items if i["id"] not in self.reminded]
        skipped += [{"id": i["id"], "reason": SKIP_REMINDED} for i in items if i["id"] in self.reminded]
        self.last = {"n": len(items), "new": new, "skipped": skipped}
        if not new:
            return None
        for iid in new:
            self.reminded[iid] = now
        return {"type": TYPE, "ts": now, "items": items, "new": new, "skipped": skipped,
                "thresholds": payload.get("thresholds") if isinstance(payload.get("thresholds"), dict) else {},
                "text": todo_text(items, new)}


def todo_text(items: list[dict], new: list[str]) -> str:
    """The to-do list for the agent (German like the worker's hints)."""
    newset = set(new)
    lines = [f"{n}) {i['hint'] or i['kind'] or i['id']}{' (neu)' if i['id'] in newset else ''}"
             for n, i in enumerate(items, 1)]
    return (f"Buchhaltung im Call, offen ({len(items)}): " + " ".join(lines)
            + " Bitte erledigen; ein Punkt schließt sich selbst, sobald die Ursache weg ist.")
