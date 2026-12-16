#!/usr/bin/env python3
"""Messung der Art `transkript` an den echten lokalen Verläufen (wissentranskript.py + scrub.py).

Läuft wie `wissen sync` über die Hauptsessions des eigenen Nutzers, sendet NICHTS und gibt NUR Zahlen
aus: Sessions gesamt / ausgelassen je Grund / erfasst, Einträge (Session-Tage), Teile, Zeilen,
gekürzte Zeilen, Ersetzungen je Muster, Einträge, die der Server trotz Bereinigung ablehnen würde,
und "verdacht_fehltreffer": die Form der Treffer der Gestalt-Muster (hex, uuid, base64, zufall), z. B.
Git-SHA (40 hex), MD5-Form (32 hex), UUID, mit Trennzeichen; nur Anzahlen je Form.
Nie Inhalte, nie Pfade, nie Treffer. Aufruf: python scripts/messung_transkripte.py [--json]
"""
from __future__ import annotations

import json
import re
import sys
import time

from voicehook_agent import scrub as vscrub
from voicehook_agent import wissen as vw
from voicehook_agent import wissentranskript as wt


def _form(v: str) -> str:
    if re.fullmatch(r"[0-9a-f]{40}", v):
        return "git_sha40"
    if re.fullmatch(r"[0-9a-fA-F]{32}", v):
        return "hex32_md5_form"
    if re.fullmatch(r"[0-9a-fA-F]{64}", v):
        return "hex64_sha256_form"
    if re.fullmatch(r"[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}", v):
        return "uuid"
    if re.fullmatch(r"[0-9a-fA-F]+", v):
        return "hex_sonst"
    if "/" in v:
        return "mit_slash"
    if "-" in v or "_" in v:
        return "mit_trenner"
    return "ohne_trenner"


def _zaehle_formen(formen: dict) -> None:
    """Die Gestalt-Muster zählen ihre Treffer zusätzlich nach Form (nie der Wert)."""
    orig = vscrub._sub

    def sub(rx, name, text, cnt, keep=None):
        def k2(m):
            if keep is not None and keep(m):
                return True
            if name in ("hex", "uuid", "base64", "zufall"):
                f = formen.setdefault(name, {})
                k = _form(m.group(0))
                f[k] = f.get(k, 0) + 1
            return False
        return orig(rx, name, text, cnt, keep=k2)
    vscrub._sub = sub


def main() -> int:
    t0 = time.time()
    formen: dict = {}
    _zaehle_formen(formen)
    stats = wt.new_stats()
    entries = wt.entries("messung", stats=stats)
    teile = rest = 0
    for base, typ, thema, text, herk in entries:
        for it in vw.expand(base, typ, thema, text, herk):
            teile += 1
            rest += vscrub.server_refuses(" ".join((it["kennung"], it["typ"], it["thema"], it["text"],
                                                    it["herkunft"])))
    out = {"sessions_gesamt": stats["sessions"], "ausgelassen": stats["ausgelassen"],
           "erfasst": stats["erfasst"], "eintraege": stats["eintraege"], "teile": teile,
           "zeilen": stats["zeilen"], "gekuerzt": stats["gekuerzt"],
           "ersetzungen_je_muster": {k: stats["ersetzungen"].get(k, 0) for k in vscrub.MUSTER},
           "server_wuerde_ablehnen": rest,
           "ausgelassen_zeilen": {k: v for k, v in stats["ausgelassen"].items() if k in ("kompakt", "hook")},
           "eingefuegt_entfernt": stats["eingefuegt_entfernt"], "umhuellungen_je_tag": stats["umhuellungen"],
           "mensch_zeichen_nachher": stats["zeichen"].get("mensch", 0),
           "mensch_zeichen_vorher": sum(stats["zeichen"].get(k, 0)
                                        for k in ("mensch", "kompakt", "hook", "eingefuegt", "umhuellung")),
           "zeichen_je_ausschlussgrund": {k: v for k, v in stats["zeichen"].items() if k != "mensch"}, "verdacht_fehltreffer": formen, "dauer_s": round(time.time() - t0, 1)}
    if "--json" in sys.argv:
        print(json.dumps(out, ensure_ascii=False))
    else:
        for k, v in out.items():
            print(f"{k}: {v}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
