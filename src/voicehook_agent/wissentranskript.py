"""Art `transkript` für wissen sync (Oliver 15.12.2026, Board #5 "Ja", decide d6a5ead0a).

Nur wenn der Inhaber die Art in den Einstellungen anschaltet (GET /api/wissen/einstellungen,
`einstellungen.transkripte` true; Standard aus). Dann gilt:

Quelle: nur die lokalen Claude-Code-Verläufe des eigenen OS-Nutzers ($CLAUDE_CONFIG_DIR oder
~/.claude, projects/*/<session>.jsonl, Datei gehört dem Nutzer), nur Hauptsessions nach den Regeln
der Sessionliste des Session Watchers (watchsessions.Lister.build): projects/*/*.jsonl (Subagenten
liegen in <session>/subagents/ und werden nie gelesen; Zeilen mit isSidechain auch nicht), zuletzt
geschrieben in den letzten watchsessions.LIST_DAYS Tagen, VOICEHOOK_WATCH_NEVER gilt. Ohne das
Limit LIST_MAX der Liste: keine stille Obergrenze. Gesendet werden nur Tage innerhalb dieses Fensters.

Freiwillige Sperre: VOICEHOOK_TRANSKRIPT_NEVER (Komma-Muster, ohne Groß/klein) gegen Projektordner,
Projekt und Sessionnamen. Ohne die Variable ist keine Session gesperrt (Oliver, Board #9, decide
dc70f4708). Gesperrte Sessions erscheinen im Ergebnis als Anzahl: `ausgelassen: {gesperrt: n}`
(VOICEHOOK_WATCH_NEVER: `watch_never`), nie still.

Inhalt, kein Rohverlauf: nur Texte des Menschen (user-Nachrichten mit Text, keine tool_result,
keine Meta-Zeilen, ohne System-Hinweise und Befehls-Ausgaben) und sichtbare Text-Blöcke des Agenten
(assistant, type text). Keine Tool-Aufrufe, keine Tool-Ergebnisse, keine Dateiinhalte, kein thinking.
Jede Nachricht wird VOR allem anderen bereinigt (scrub.py), dann "HH:MM Mensch: ..." /
"HH:MM Agent: ...", je Zeile höchstens ZEILE_MAX Zeichen (gekürzte Zeilen werden gezählt).

Einheit: ein Eintrag je Session und Tag, thema "<project> · <session> · <JJJJ-MM-TT>", herkunft
"claude-code:<project>/<session>", kennung = wissen.kennung(machine, "transkript", session_id, tag)
(Teile über wissen.expand). Nur Geändertes geht raus (Hash-Logik von wissen.sync).

stdlib only.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
from datetime import datetime
from pathlib import Path

from . import scrub as vscrub

T_TRANSKRIPT = "transkript"
ENV_NEVER = "VOICEHOOK_TRANSKRIPT_NEVER"
ZEILE_MAX = 2000      # = wissen.TEXT_MAX (Koordinator 15.12.: bei 600 war fast jede zweite Zeile gekürzt)
GRUND_GESPERRT = "gesperrt"
GRUND_WATCH_NEVER = "watch_never"


def never_patterns(env=None) -> list[str]:
    env = os.environ if env is None else env
    return [p.strip().lower() for p in str(env.get(ENV_NEVER) or "").split(",") if p.strip()]


def is_blocked(hay: str, env=None) -> bool:
    pats = never_patterns(env)
    h = hay.lower()
    return any(p in h for p in pats)


def _claude_root() -> Path:
    from . import relayops as vrelayops
    return vrelayops._config_dir() / "projects"


def _ts(v: object) -> float:
    if not isinstance(v, str) or not v:
        return 0.0
    try:
        return datetime.fromisoformat(v.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


# Bruno #231 (Kommentar 7738092298) und Zählung echter Verläufe auf crown 15.12. (nur Tag-Namen):
# Umhüllungen, deren INHALT nie gesendet wird (kein Mensch: Hooks, Befehlsausgaben, andere Sessions,
# eingebettete Artefakte, Benachrichtigungen). Gezählt je Tag-Name in stats["umhuellungen"].
DROP_TAGS = ("system-reminder", "task-notification", "artifact-content-authored-by-others",
             "artifact-view-context", "cross-session-message", "agent-message", "tools-used-before-summary",
             "user-prompt-submit-hook", "hook-additional-context", "additional-context")
DROP_PREFIXES = ("command-", "local-command-", "bash-")      # command-name/-message/-args, bash-input/-stdout/-stderr
PASTED_TAG = "pasted_content"
EINGEFUEGT = "[eingefügt, nicht übernommen]"
# ganze user-Nachricht ist ein Hook-Text (kein Mensch)
HOOK_PREFIXES = ("Stop hook feedback", "PreToolUse", "PostToolUse", "UserPromptSubmit", "SessionStart",
                 "SubagentStop", "Notification hook", "PreCompact")
_OPEN = re.compile(r"<(?P<tag>[a-zA-Z][a-zA-Z0-9_-]{0,60})(?:\s[^>]*)?>")


def _drop_tag(tag: str) -> bool:
    t = tag.lower()
    return t in DROP_TAGS or t.startswith(DROP_PREFIXES)


def _strip_blocks(text: str, stats: dict | None) -> str:
    """Entfernt Umhüllungs-Blöcke ganz (Inhalt inklusive); pasted_content wird zu EINGEFUEGT. Ein Block ohne
    Ende (abgeschnitten) wird bis zum Textende entfernt. Zählt Blöcke je Tag und die entfernten Zeichen."""
    out, pos = [], 0
    while True:
        m = next((x for x in _OPEN.finditer(text, pos)
                  if _drop_tag(x.group("tag")) or x.group("tag").lower() == PASTED_TAG), None)
        if m is None:
            out.append(text[pos:])
            break
        tag = m.group("tag")
        end_m = re.compile(r"</" + re.escape(tag) + r"\s*>", re.IGNORECASE).search(text, m.end())
        end = end_m.end() if end_m else len(text)
        out.append(text[pos:m.start()])
        block = end - m.start()
        if stats is not None:
            if tag.lower() == PASTED_TAG:
                stats["eingefuegt_entfernt"] = stats.get("eingefuegt_entfernt", 0) + 1
                _add(stats, "zeichen", "eingefuegt", block)
            else:
                _add(stats, "umhuellungen", tag.lower(), 1)
                _add(stats, "zeichen", "umhuellung", block)
        out.append(f" {EINGEFUEGT} " if tag.lower() == PASTED_TAG else " ")
        pos = end
    return "".join(out)


def _add(stats: dict, key: str, sub: str, n: int) -> None:
    d = stats.setdefault(key, {})
    d[sub] = d.get(sub, 0) + n


def human_text(d: dict, stats: dict | None = None) -> str:
    """Text des Menschen in einer user-Zeile ('' für tool_result, Meta, Kompakt-Zusammenfassungen, Hook-Texte).
    Umhüllungen (Hooks, Befehle, andere Sessions, Artefakte) werden ganz entfernt, eingefügte Blöcke
    (pasted_content) durch EINGEFUEGT ersetzt. `stats` bekommt nur Zahlen."""
    from . import sessionnames as vnames
    if d.get("type") != "user" or d.get("isMeta") or d.get("isSidechain"):
        return ""
    msg = d.get("message")
    content = msg.get("content") if isinstance(msg, dict) else None
    if isinstance(content, list):
        if any(isinstance(c, dict) and c.get("type") == "tool_result" for c in content):
            return ""
        content = "\n".join(str(c.get("text") or "") for c in content
                            if isinstance(c, dict) and c.get("type") == "text")
    if not isinstance(content, str) or not content.strip():
        return ""
    if d.get("isCompactSummary") or d.get("isVisibleInTranscriptOnly"):
        if stats is not None:     # Kompakt-Zusammenfassung (Bruno #231): verdichtete Tool-Ergebnisse, kein Mensch
            _add(stats, "ausgelassen", "kompakt", 1)
            _add(stats, "zeichen", "kompakt", len(content))
        return ""
    if content.lstrip().startswith(HOOK_PREFIXES):
        if stats is not None:
            _add(stats, "ausgelassen", "hook", 1)
            _add(stats, "zeichen", "hook", len(content))
        return ""
    text = _strip_blocks(content, stats)
    text = vnames._WRAPPERS.sub(" ", text)
    if text.lstrip().startswith(("Caveat:", "[Request interrupted")):
        return ""
    text = vnames._TAG.sub(" ", text).strip()
    if text == EINGEFUEGT:
        return ""                 # nur ein eingefügter Block, kein eigenes Wort
    if stats is not None:
        _add(stats, "zeichen", "mensch", len(text))
    return text


def agent_text(d: dict) -> str:
    """Sichtbare Text-Blöcke einer assistant-Zeile (nie tool_use, nie thinking)."""
    if d.get("type") != "assistant" or d.get("isSidechain") or d.get("isMeta"):
        return ""
    msg = d.get("message")
    content = msg.get("content") if isinstance(msg, dict) else None
    if isinstance(content, str):
        return content.strip()
    if not isinstance(content, list):
        return ""
    return "\n".join(str(c.get("text") or "") for c in content
                     if isinstance(c, dict) and c.get("type") == "text").strip()


def session_label(tp: str) -> str:
    """Name der Session ohne Nebenwirkung: /rename-Titel > abgeleiteter Name > ai-title > Ordner."""
    from . import multisession as vmulti
    from . import sessionnames as vnames
    from . import watchjoin as J
    stem = Path(tp).stem
    custom, ai = vmulti._transcript_titles(tp)
    skey = vmulti.session_hash(stem)
    for raw, own in ((custom, True), (vnames.derived_name(skey), False), (ai, False)):
        lbl = vmulti._clean_label(raw)
        if lbl and (own or not vnames.is_slug(lbl)):
            return lbl
    cwd = J.transcript_cwd(tp)
    return vmulti._clean_label(Path(cwd).name if cwd else "") or "Session"


def _project(tp: str) -> str:
    from . import sessionnames as vnames
    return vnames.clean(vnames.project_of(vnames.latest_cwd(tp))) or vnames.clean(Path(tp).parent.name)


def main_sessions(now: float, root: Path | None = None) -> list[str]:
    """Transkripte der Hauptsessions des eigenen Nutzers, geschrieben in den letzten LIST_DAYS Tagen."""
    from . import watchsessions as WS
    root = root or _claude_root()
    out = []
    try:
        paths = list(root.glob("*/*.jsonl"))
    except OSError:
        return []
    uid = os.getuid() if hasattr(os, "getuid") else None
    for p in paths:
        try:
            st = p.stat()
        except OSError:
            continue
        if uid is not None and st.st_uid != uid:
            continue
        if now - st.st_mtime <= WS.LIST_DAYS * 86400.0:
            out.append(str(p))
    return sorted(out)


def _line(ts: float, who: str, text: str, stats: dict) -> str:
    body = " ".join(vscrub.scrub(text, stats["ersetzungen"]).split())
    if not body:
        return ""
    head = f"{time.strftime('%H:%M', time.localtime(ts))} {who}: "
    line = head + body
    if len(line) > ZEILE_MAX:
        stats["gekuerzt"] += 1
        line = line[:ZEILE_MAX - 1].rstrip() + "…"
    stats["zeilen"] += 1
    return line


def session_days(tp: str, since: float, stats: dict) -> dict[str, list[str]]:
    """{JJJJ-MM-TT: [Zeilen]} einer Session, nur Tage ab `since` (lokale Zeit)."""
    days: dict[str, list[str]] = {}
    try:
        with open(tp, encoding="utf-8", errors="replace") as fh:
            _read_days(fh, since, stats, days)
    except OSError:
        pass
    return days


def _read_days(fh, since: float, stats: dict, days: dict[str, list[str]]) -> None:
    for raw in fh:
        if '"user"' not in raw and '"assistant"' not in raw:
            continue
        if '"toolUseResult"' in raw:
            continue          # Tool-Ergebnis (oft groß): nie gesendet, nicht erst parsen
        try:
            d = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(d, dict):
            continue
        ts = _ts(d.get("timestamp"))
        if ts <= 0 or ts < since:
            continue
        who, text = "", ""
        if d.get("type") == "user":
            who, text = "Mensch", human_text(d, stats)
        elif d.get("type") == "assistant":
            who, text = "Agent", agent_text(d)
        if not text:
            continue
        line = _line(ts, who, text, stats)
        if line:
            days.setdefault(time.strftime("%Y-%m-%d", time.localtime(ts)), []).append(line)


def new_stats() -> dict:
    return {"sessions": 0, "erfasst": 0, "gelesen": 0, "unveraendert": 0, "eintraege": 0, "zeilen": 0,
            "gekuerzt": 0, "ersetzungen": {}, "ausgelassen": {}, "eingefuegt_entfernt": 0, "umhuellungen": {},
            "zeichen": {}}


def file_key(tp: str) -> str:
    return hashlib.sha256(f"vh-transkript|{tp}".encode()).hexdigest()[:16]


def file_sig(tp: str) -> str:
    """Stand einer Datei: Größe und Änderungszeit."""
    try:
        st = os.stat(tp)
    except OSError:
        return ""
    return f"{st.st_size}:{st.st_mtime_ns}"


def entries(machine: str, now: float | None = None, root: Path | None = None, env=None,
            stats: dict | None = None, skip: dict | None = None,
            read: dict | None = None) -> list[tuple[str, str, str, str, str]]:
    """[(base kennung, typ, thema, text, herkunft)] je Session und Tag; `stats` bekommt nur Zahlen.
    skip {file_key: sig}: Dateien in genau diesem Stand wurden schon vollständig gesendet und werden
    nicht neu gelesen (2,7 GB Verläufe in 7 Tagen auf crown, 15.12.). read bekommt {file_key: [sig,
    [base kennungen]]} der gelesenen Dateien (wissen.sync merkt sie sich nach erfolgreichem Senden)."""
    from . import watchjoin as J
    from . import watchsessions as WS
    from . import wissen as vw
    now = time.time() if now is None else now
    stats = new_stats() if stats is None else stats
    since = now - WS.LIST_DAYS * 86400.0
    out = []
    for tp in main_sessions(now, root):
        stats["sessions"] += 1
        label = session_label(tp)
        if J.is_never(label, tp, env):
            stats["ausgelassen"][GRUND_WATCH_NEVER] = stats["ausgelassen"].get(GRUND_WATCH_NEVER, 0) + 1
            continue
        project = _project(tp)
        if is_blocked(f"{label}\n{project}\n{Path(tp).parent.name}", env):
            stats["ausgelassen"][GRUND_GESPERRT] = stats["ausgelassen"].get(GRUND_GESPERRT, 0) + 1
            continue
        stats["erfasst"] += 1
        fk, sig = file_key(tp), file_sig(tp)
        if skip and sig and skip.get(fk) == sig:
            stats["unveraendert"] += 1
            continue
        stats["gelesen"] += 1
        sid = Path(tp).stem
        bases: list[str] = []
        name = vscrub.scrub(label, stats["ersetzungen"])
        proj = vscrub.scrub(project, stats["ersetzungen"])
        herkunft = f"claude-code:{proj}/{name}"
        for day, lines in sorted(session_days(tp, since, stats).items()):
            thema = f"{proj} · {name} · {day}" if proj else f"{name} · {day}"
            base = vw.kennung(machine, T_TRANSKRIPT, sid, day)
            out.append((base, T_TRANSKRIPT, thema, "\n".join(lines), herkunft))
            bases.append(base)
            stats["eintraege"] += 1
        if read is not None and sig:
            read[fk] = [sig, bases]
    return out


_SAFE = re.compile(r"^[a-z_]+$")


def stats_text(stats: dict) -> str:
    """Eine Zeile nur mit Zahlen (für Log und CLI)."""
    aus = ",".join(f"{k}:{v}" for k, v in sorted((stats.get("ausgelassen") or {}).items()) if _SAFE.match(k))
    ers = sum(int(v) for v in (stats.get("ersetzungen") or {}).values())
    return (f"sessions {stats.get('erfasst', 0)}/{stats.get('sessions', 0)} (gelesen {stats.get('gelesen', 0)}), "
            f"eintraege {stats.get('eintraege', 0)}, "
            f"zeilen {stats.get('zeilen', 0)}, gekuerzt {stats.get('gekuerzt', 0)}, ersetzungen {ers}, "
            f"eingefuegt_entfernt {stats.get('eingefuegt_entfernt', 0)}, "
            f"umhuellungen {sum(int(v) for v in (stats.get('umhuellungen') or {}).values())}"
            + (f", ausgelassen {aus}" if aus else ""))
