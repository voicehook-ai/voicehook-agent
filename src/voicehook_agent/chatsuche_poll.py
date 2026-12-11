"""Chat search without an agent in the call (0.39.0): the caretaker answers Delta's searches.

Server part: voicehook-v4 `chatsuche_allein.py` (switch VOICEHOOK_DELTA_CHATSUCHE_ALLEIN, default off). The
caretaker daemon runs this poller in its own thread, next to the calls long poll:

    POST /api/device/chatsuche/poll  {capabilities: ["chatsuche"], wait: 25}  (Bearer vhdv_ device token)
         -> {requests: [{id, q, bereich, expires_in}]}
    POST /api/device/chatsuche/{id}  {ok: true, treffer: [...]} | {ok: false, grund}

* The capability is announced ONLY while the local search program is set up (chatsuche.resolve_bin: regular
  file, own user, not group/other-writable, checked before every poll and every run). Otherwise no poll at all.
* Same area list (chatsuche.ERLAUBTE_BEREICHE), same limits (question 200, 8 x 300, timeout) as the join path:
  chatsuche.run does the search.
* The question travels only in bodies, never in a URL; the log gets counts and status codes only.
* Server answers: 404 = switch off on the server (back off long), 403 = not allowed (back off), 401 = device
  revoked (stop until the next connect), 429 = rate limit (back off).

stdlib only.
"""
from __future__ import annotations

import asyncio
import threading
import time
from urllib.parse import quote

from . import chatsuche as vchatsuche
from . import device as vdev

WAIT_S = 25
OFF_BACKOFF_S = 300.0       # server switch off (404) or capability refused (403)
NOT_SET_UP_S = 60.0         # no usable local program: look again later
ERROR_BACKOFF_MAX_S = 120.0


class Poller:
    def __init__(self, *, http=vdev.http_request, load_device=vdev.load_device, env: dict | None = None,
                 log=vchatsuche.log) -> None:
        self.http = http
        self.load_device = load_device
        self.env = env
        self.log = log
        self.fails = 0

    def capable(self) -> bool:
        binary, _why = vchatsuche.resolve_bin(self.env)
        return binary is not None

    def step(self) -> float:
        """One long poll + answers. Returns the seconds to wait before the next poll."""
        dev = self.load_device()
        if dev is None:
            return NOT_SET_UP_S
        if not self.capable():   # announce the capability only while the program is usable
            return NOT_SET_UP_S
        try:
            out = vdev._auth(dev, "POST", "/api/device/chatsuche/poll",
                             {"capabilities": ["chatsuche"], "wait": WAIT_S}, self.http, WAIT_S + 15.0)
        except vdev.DeviceError as e:
            self.log("poll", status=e.status)
            if e.status in (403, 404, 401):
                return OFF_BACKOFF_S
            self.fails += 1
            return min(ERROR_BACKOFF_MAX_S, 2.0 * (2 ** min(self.fails, 6)))
        self.fails = 0
        reqs = out.get("requests")
        for r in reqs if isinstance(reqs, list) else []:
            if isinstance(r, dict):
                self.answer(dev, r)
        return 0.0

    def answer(self, dev: dict, req: dict) -> None:
        rid = vchatsuche.request_id(req)
        if rid is None:
            return
        res = asyncio.run(vchatsuche.run(req.get("q"), req.get("bereich")))
        try:
            vdev._auth(dev, "POST", f"/api/device/chatsuche/{quote(rid, safe='')}", res, self.http,
                       vdev.HTTP_TIMEOUT_S)
            self.log("antwort", ok=int(bool(res.get("ok"))), treffer=len(res.get("treffer") or []))
        except vdev.DeviceError as e:
            self.log("antwort", status=e.status)

    def run(self, should_stop=lambda: False, sleep=time.sleep) -> None:
        while not should_stop():
            try:
                d = self.step()
            except Exception as e:  # noqa: BLE001  never kill the caretaker
                self.log("fehler", grund=type(e).__name__)
                d = ERROR_BACKOFF_MAX_S
            if d > 0:
                sleep(d)


def start_thread(stop: threading.Event | None = None) -> threading.Thread:
    """Run the poller next to the caretaker loop (daemon thread: ends with the process)."""
    stop = stop or threading.Event()
    p = Poller()
    t = threading.Thread(target=p.run, kwargs={"should_stop": stop.is_set, "sleep": stop.wait},
                         name="chatsuche-poll", daemon=True)
    t.start()
    return t
