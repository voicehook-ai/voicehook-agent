"""Bereinigung von Geheimwerten in Freitext, bevor er die Maschine verlässt (wissen sync, Art transkript).

Jeder Treffer wird durch ERSATZ ("[entfernt]") ersetzt und je Muster gezählt; der Wert selbst wird nie
gezählt, geloggt oder zurückgegeben. Reihenfolge: zuerst Blöcke und Kontext-Muster (PEM, Authorization,
URLs, Zuweisungen), dann Präfix-Token, JWT, lange Zufallsketten, zuletzt der Server-Abgleich.

Quellen der Muster:
* Brunos ~/org/chatindex/scrub.py (EIGENE): jwt, bearer, schluessel-praefix (sk/pk/rk/vhak/vhdv/ghp/gho/ghs/
  github_pat/xox/AIza/sbp/sb_secret), langer-token (40+ mit Ziffern und Buchstaben), pem (ganzer Block);
* activity._SECRET_PATTERNS der CLI (Präfixe re_/whsec_/vhw_, AKIA);
* Brunos Positivkontrolle im Review voicehook-v4 #1236 (Zufallsgestalt ab 20, curl -u, Header mit
  Bindestrich/CamelCase, maskiertes JSON, pwd/pw/passphrase, Telegram, Slack-Webhook, URL-kodiert);
* Server voicehook-v4 #1236 wissen.secret_grund_hart (_VH_KEY, _HART): die zweite Linie für Verläufe;
  `server` ersetzt zuletzt jeden Rest davon, sonst lehnte der Server den Teil ab.

Bekannte Lücke (Bruno #1236): ein Passwort im Fließtext ohne Zufallsgestalt und ohne Kontextwort
("mein altes war Sonne2026") wird nicht erkannt. Die Bereinigung ist eine Schutzschicht, keine Garantie.

Git-SHAs (40 hex) und UUIDs: werden entfernt, auch im git-Kontext. Bewusst (Bruno #1236: "ein
ersetzter MD5-Wert oder eine UUID ist ein hinnehmbarer Preis, ein gespeicherter Schlüssel nicht"):
hex ab 32 ist die Form vieler API-Schlüssel (Lemlist), eine UUID dient oft als Schlüssel. Kurze SHAs
(7 bis 12 Zeichen, die übliche Schreibweise im Gespräch) bleiben.

stdlib only.
"""
from __future__ import annotations

import re
from itertools import pairwise
from urllib.parse import unquote

ERSATZ = "[entfernt]"

# Werte, die Platzhalter sind (wie der Server: $TOKEN, ${VAR}, <token>), oder schon ersetzt
_PLATZHALTER = ("$", "<", "{", ERSATZ)

# PEM: ganzer Block, auch mehrzeilig; ein BEGIN ohne END (abgeschnittene Nachricht) bis zum Textende
_PEM = re.compile(r"-----BEGIN [A-Z0-9 ]{2,40}-----[\s\S]*?(?:-----END [A-Z0-9 ]{2,40}-----|\Z)")

# Authorization-Kopfzeile: alles bis Zeilenende bzw. die nächsten zwei Wörter (Schema + Wert)
_AUTH_HDR = re.compile(r"(?i)\b(?:proxy-)?authorization\s*[:=]\s*(?P<val>\"[^\"\n]*\"|\S+(?:[ \t]+[^\s\"',;]+)?)")
_BEARER = re.compile(r"(?i)\bbearer\s+(?![$<{])[A-Za-z0-9._~+/=-]{8,}")
# Basic: nur mit base64-Form (Ziffer, +, / oder =), damit "Basic configuration" bleibt
_BASIC = re.compile(r"(?i)\bbasic\s+(?=[A-Za-z0-9+/]*[0-9+/=])[A-Za-z0-9+/]{8,}={0,2}")

# Zugangsdaten in URLs: user:pass@host und Query-Parameter mit Schlüssel
_URL_USERINFO = re.compile(r"(?i)\b([a-z][a-z0-9+.-]{1,15}://)[^\s/:@]+:[^\s/@]+@")
_UUID = re.compile(r"(?<![0-9A-Za-z])[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
                   r"(?![0-9A-Za-z])")
_SLACK_HOOK = re.compile(r"(?i)\b(hooks\.slack\.com/(?:services|workflows|triggers)/)[A-Za-z0-9/_-]{8,}")
_DISCORD_HOOK = re.compile(r"(?i)\b(discord(?:app)?\.com/api/webhooks/)[0-9]+/[A-Za-z0-9_-]{20,}")
# Query-Parameter, auch URL-kodiert (api%5Fkey=): Name dekodiert gegen die Liste bzw. die Namensregel
_URL_PARAM = re.compile(r"(?<=[?&;])(?P<name>[A-Za-z0-9%_.-]{1,64})=(?P<val>[^&\s#\"'<>]+)")
# curl-Anmeldung: -u user:pass, -u :pass, --user name:pass, --user=name:pass (Bruno #1236)
_CURL_USER = re.compile(r"(?<!\S)(?P<flag>-u|--user)(?:\s+|=)(?P<q>['\"]?)[^\s'\"]*:[^\s'\"]+(?P=q)")
# Telegram-Bot-Token: <bot id>:<35 Zeichen> (Bruno #1236)
_TELEGRAM = re.compile(r"(?<![A-Za-z0-9_])\d{6,12}:[A-Za-z0-9_-]{30,}(?![A-Za-z0-9_-])")
# Passwort im Fließtext mit Verb: "Passwort ist X", "das passwort lautet X" (ohne Verb bleibt es eine Lücke)
_PASS_SATZ = re.compile(r"(?i)\b(?:passwort|password|kennwort|passphrase)\s+(?:ist|is|lautet|war|heißt)\s+"
                        r"(?:\"[^\"\n]+\"|'[^'\n]+'|[^\s$<{]\S*)")
# JSON in JSON / Logzeile mit maskierten Anführungszeichen: {\"token\": \"wert\"}
_ESC_JSON = re.compile(r"\\[\"'](?P<name>[A-Za-z_][A-Za-z0-9_.-]{0,63})\\[\"']\s*:\s*"
                       r"\\[\"'](?P<val>(?:[^\"'\\\n]|\\[^\"'])*)\\[\"']")

# Zuweisungen NAME=Wert / NAME: Wert / "name": "wert" bei Namen mit Schlüsselwort (als eigenes Wortteil)
_NAMEWORTE = frozenset((
    "key", "keys", "apikey", "token", "tokens", "secret", "secrets", "password", "passwords", "passwd",
    "pass", "auth", "cookie", "cookies", "credential", "credentials", "pwd", "pw", "passphrase", "passwort",
    "kennwort"))
_ASSIGN = re.compile(
    r"(?P<q>[\"']?)(?P<name>[A-Za-z_][A-Za-z0-9_.-]{0,63})(?P=q)[ \t]*(?P<sep>:=|=|:)[ \t]*"
    r"(?P<val>\"[^\"\n]*\"|'[^'\n]*'|[^\s,;}\])]+)")
_CAMEL = re.compile(r"[A-Z]?[a-z]+|[A-Z]+(?![a-z])|\d+")

# Präfix-Token (Liste aus dem Auftrag + Bruno + activity)
_PREFIX = re.compile(
    r"(?<![A-Za-z0-9_])(?:vhak_|vhdv_|vhw_|sk-ant-|sk_live_|sk_test_|pk_live_|pk_test_|rk_live_|rk_test_|"
    r"sk-|sk_|rk_|re_|whsec_|github_pat_|ghp_|gho_|ghs_|ghu_|ghr_|xox[abpr]-|glpat-|hf_|npm_|sbp_|sb_secret_)"
    # ein Umbruch mitten im Token (Zeilenlänge im Terminal): das nächste Stück ohne Leerzeichen gehört dazu
    r"(?P<tail>[A-Za-z0-9_-]{8,}(?:\r?\n[A-Za-z0-9_-]+)?)")
# URL-kodierte Präfixe (ghp%5F..., sk%2Dant...)
_PREFIX_ENC = re.compile(r"(?i)(?<![A-Za-z0-9_])(?:vhak|vhdv|github%5Fpat|ghp|gho|ghs|ghu|ghr|sk|rk|pk|xox[abpr]|"
                         r"glpat|hf|npm|whsec)(?:%5F|%2D)[A-Za-z0-9%_-]{8,}")
_AIZA = re.compile(r"(?<![A-Za-z0-9_])AIza[0-9A-Za-z_-]{20,}")
_AWS = re.compile(r"(?<![A-Za-z0-9_])(?:AKIA|ASIA)[0-9A-Z]{16}(?![A-Za-z0-9])")
_JWT = re.compile(r"(?<![A-Za-z0-9_-])eyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}")

# Zufallsgestalt ab 20 Zeichen (Bruno #1236: die meisten API-Schlüssel haben 32, viele weniger als 40):
# Klein, Groß und Ziffer gemischt und viele Wechsel zwischen den Klassen (Formel wie Server
# wissen_bereinigung._zufall, WECHSEL_MIN 0,35; Zufall ~0,64, CamelCase ~0,2). Trenner zählen nicht mit.
_RAND = re.compile(r"(?<![A-Za-z0-9_+/-])[A-Za-z0-9_+/-]{20,}={0,2}(?![A-Za-z0-9_+/=-])")
WECHSEL_MIN = 0.35

# lange Zufallsketten: hex ab 32 (mit Ziffer und Buchstabe), base64/url-safe ab 40 gemischt
_HEX = re.compile(r"(?<![A-Za-z0-9_+/-])(?=[0-9a-fA-F]*[0-9])(?=[0-9a-fA-F]*[a-fA-F])[0-9a-fA-F]{32,}(?![A-Za-z0-9_+/=-])")
_B64 = re.compile(r"(?<![A-Za-z0-9_+/-])[A-Za-z0-9_+/-]{40,}={0,2}(?![A-Za-z0-9_+/=-])")

# Server-Abgleich: Kopie der zweiten Linie für typ transkript (voicehook-v4 #1236, Kopf 9c18792e,
# wissen.secret_grund_hart: _VH_KEY + _HART). Was davon nach allen Mustern übrig ist, wird ersetzt; der
# breite Altfilter (_SECRET/_LONG) gilt für Verläufe am Server nicht mehr und träfe Bezeichner wie
# VOICEHOOK_LIVE_V5_GRAPH_MIN_WORDS.
_SRV_VH_KEY = re.compile(r"\bvh(?:ak|dv|w)_[A-Za-z0-9_-]{8,}")
_SRV_HART = re.compile(
    r"\b(?:sk|rk)[_-](?:live|test|ant|proj)?[_-]?[A-Za-z0-9_-]{16,}"
    r"|\b(?:ghp|gho|ghu|ghs|ghr|github_pat)_[A-Za-z0-9_]{16,}"
    r"|\bxox[abposr]-[A-Za-z0-9-]{10,}|\bAKIA[0-9A-Z]{16}\b|\bAIza[0-9A-Za-z_-]{20,}"
    r"|\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{4,}"
    r"|://[^\s/:@]+:[^\s/@]+@"
    r"|-----BEGIN [A-Z ]*PRIVATE KEY-----"
)

_QUERY_NAMEN = frozenset((
    "access_token", "refresh_token", "id_token", "api_key", "apikey", "token", "key", "sig", "signature", "secret",
    "client_secret", "private_token", "access", "password", "passwd", "pwd", "pw", "auth", "x-amz-signature",
    "x-amz-credential", "x-amz-security-token"))

MUSTER = ("pem", "authorization", "bearer", "basic", "url_zugang", "webhook", "url_parameter", "curl_user", "telegram",
          "passwort_satz", "json_maskiert", "zuweisung", "praefix", "aiza", "aws", "jwt", "uuid", "hex", "base64",
          "zufall", "server")


def _klasse(c: str) -> int:
    return 0 if c.islower() else 1 if c.isupper() else 2 if c.isdigit() else 3


def zufall(run: str) -> bool:
    """Zufallsgestalt: Klein, Groß und Ziffer, Wechselanteil >= WECHSEL_MIN (ohne Trenner)."""
    t = "".join(c for c in run if c.isalnum())
    if len(t) < 16 or not (any(c.islower() for c in t) and any(c.isupper() for c in t)
                           and any(c.isdigit() for c in t)):
        return False
    wechsel = sum(1 for a, b in pairwise(t) if _klasse(a) != _klasse(b))
    return wechsel >= WECHSEL_MIN * (len(t) - 1)


def _rand_secret(run: str) -> bool:
    if "/" not in run:
        return zufall(run)
    return any(len(seg) >= 20 and zufall(seg) for seg in run.split("/"))   # Pfad: nur zufällige Segmente


def _mixed(s: str) -> bool:
    return any(c.isdigit() for c in s) and any(c.isalpha() for c in s)


def _name_secret(name: str) -> bool:
    parts = [p.lower() for p in _CAMEL.findall(name)]
    if any(p in _NAMEWORTE for p in parts):
        return True
    return name.lower().replace("-", "_").replace(".", "_") in ("api_key", "access_key", "private_key")


def _assign_sub(m: re.Match, cnt: dict) -> str:
    name, val = m.group("name"), m.group("val")
    if not _name_secret(name):
        return m.group(0)
    v = val.strip("\"'")
    if not v or v.startswith(_PLATZHALTER) or v in ("true", "false", "null", "None"):
        return m.group(0)
    if m.group("sep") == ":" and not m.group("q") and not val.startswith(("\"", "'")) and len(v) < 6 \
            and not _mixed(v):
        return m.group(0)       # "Key: ja" in einem Satz; der Server-Abgleich fängt, was er ablehnen würde
    cnt["zuweisung"] = cnt.get("zuweisung", 0) + 1
    return ERSATZ


def _b64_secret(s: str) -> bool:
    core = s.rstrip("=")
    if not _mixed(core):
        return False
    if "/" not in core:
        # mit Trennern (- _): url-sicheres base64 hat Zufallsgestalt; lange Bezeichner wie
        # test_namen_v2_mit_409_und_mehr_2026 oder -home-oliver-projekt-v4-... bleiben (Messung 15.12.: 267)
        return zufall(core) if ("-" in core or "_" in core) else True
    # mit "/": Dateipfad oder base64? Standard-base64 (mit "/") kennt kein "-" und "_" (das ist das
    # url-sichere Alphabet ohne "/"): beides zusammen ist ein Pfad (Messung 15.12.: 393 Pfade wie
    # /tmp/claude-1000/-home-...-Abc12/...). Sonst: "+", "=" am Ende oder ein langes gemischtes Stück
    # mit Groß- und Kleinbuchstaben und Ziffern; ein Pfad besteht aus Wörtern.
    if "-" in core or "_" in core:
        return False
    if "+" in core or s.endswith("="):
        return True
    return any(len(seg) >= 16 and _mixed(seg) and seg != seg.lower() and seg != seg.upper()
               for seg in core.split("/"))


def _sub(rx: re.Pattern, name: str, text: str, cnt: dict, keep=None) -> str:
    def f(m: re.Match) -> str:
        if keep is not None and keep(m):
            return m.group(0)
        cnt[name] = cnt.get(name, 0) + 1
        return ERSATZ
    return rx.sub(f, text)


def _server_hit(s: str) -> re.Match | None:
    for rx in (_SRV_VH_KEY, _SRV_HART):
        m = rx.search(s)
        if m:
            return m
    return None


def server_refuses(text: str) -> bool:
    """True, wenn der Server (voicehook-v4 #1236 wissen.secret_grund_hart) einen Verlauf mit diesem Text ablehnte."""
    return _server_hit(str(text or "")) is not None


def scrub(text: str, counts: dict | None = None) -> str:
    """`text` mit jedem Geheimwert durch ERSATZ ersetzt. `counts` (Muster -> Anzahl) wird ergänzt."""
    cnt: dict[str, int] = {}
    s = str(text or "")
    s = _sub(_PEM, "pem", s, cnt)
    s = _sub(_AUTH_HDR, "authorization", s, cnt,
             keep=lambda m: any(w.strip("\"'").startswith(_PLATZHALTER[:3]) for w in m.group("val").split()[-1:]))
    s = _sub(_BEARER, "bearer", s, cnt)
    s = _sub(_BASIC, "basic", s, cnt)

    def userinfo(m: re.Match) -> str:
        cnt["url_zugang"] = cnt.get("url_zugang", 0) + 1
        return f"{m.group(1)}{ERSATZ}@"
    s = _URL_USERINFO.sub(userinfo, s)
    s = _sub(_SLACK_HOOK, "webhook", s, cnt)
    s = _sub(_DISCORD_HOOK, "webhook", s, cnt)

    def param(m: re.Match) -> str:
        name = unquote(m.group("name")).lower()
        val = m.group("val")
        if (name in _QUERY_NAMEN or _name_secret(unquote(m.group("name")))) and not val.startswith(_PLATZHALTER):
            cnt["url_parameter"] = cnt.get("url_parameter", 0) + 1
            return ERSATZ
        return m.group(0)
    s = _URL_PARAM.sub(param, s)
    s = _sub(_PREFIX_ENC, "praefix", s, cnt)

    def curl_user(m: re.Match) -> str:
        cnt["curl_user"] = cnt.get("curl_user", 0) + 1
        return f"{m.group('flag')} {ERSATZ}"
    s = _CURL_USER.sub(curl_user, s)
    s = _sub(_TELEGRAM, "telegram", s, cnt)
    s = _sub(_PASS_SATZ, "passwort_satz", s, cnt)
    s = _sub(_ESC_JSON, "json_maskiert", s, cnt,
             keep=lambda m: not _name_secret(m.group("name")) or not m.group("val")
             or m.group("val").startswith(_PLATZHALTER))
    s = _ASSIGN.sub(lambda m: _assign_sub(m, cnt), s)
    s = _sub(_PREFIX, "praefix", s, cnt,
             keep=lambda m: len(m.group("tail")) < 20 and not any(c.isdigit() for c in m.group("tail")))
    s = _sub(_AIZA, "aiza", s, cnt)
    s = _sub(_AWS, "aws", s, cnt)
    s = _sub(_JWT, "jwt", s, cnt)
    s = _sub(_UUID, "uuid", s, cnt)
    s = _sub(_HEX, "hex", s, cnt)
    s = _sub(_B64, "base64", s, cnt, keep=lambda m: not _b64_secret(m.group(0)))
    s = _sub(_RAND, "zufall", s, cnt, keep=lambda m: not _rand_secret(m.group(0)))
    for _ in range(len(s) + 1):               # Rest, den der Server ablehnen würde (endet: jeder Schritt kürzt)
        m = _server_hit(s)
        if m is None:
            break
        cnt["server"] = cnt.get("server", 0) + 1
        s = s[:m.start()] + ERSATZ + s[m.end():]
    if counts is not None:
        for k, v in cnt.items():
            counts[k] = counts.get(k, 0) + v
    return s
