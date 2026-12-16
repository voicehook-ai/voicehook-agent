"""scrub.py: jedes Muster mit einem erfundenen Test-Geheimwert (nie ein echter), plus Negativ-Tests.

Die Werte werden zur Laufzeit zusammengesetzt, damit kein Scanner sie im Quelltext für echt hält.
Rot, sobald ein Wert durchkommt oder der Server (wissen.secret_grund, Kopie in scrub) den bereinigten
Text noch ablehnen würde.
"""
import pytest

from voicehook_agent import scrub as s

A = "A1b2C3d4E5f6G7h8J9k0"            # 20 Zeichen, gemischt
B = "Zq9Xw8Vu7Ts6Rp5On4Ml3Kj2Hg1Fd0Sa"  # 32 Zeichen, gemischt


def j(*parts: str) -> str:
    return "".join(parts)


SECRETS = [
    ("vhak", j("vh", "ak_"), A),
    ("vhdv", j("vh", "dv_"), A),
    ("sk-", j("s", "k-"), A + B),
    ("sk-ant-", j("sk", "-ant-"), "api03-" + A + B),
    ("ghp", j("gh", "p_"), A + "abcdefghijklmnop"),
    ("gho", j("gh", "o_"), A + "abcdefghijklmnop"),
    ("ghs", j("gh", "s_"), A + "abcdefghijklmnop"),
    ("github_pat", j("github", "_pat_"), "11ABCDEFG0" + A + B),
    ("xoxb", j("xo", "xb-"), "1234567890-" + A),
    ("xoxa", j("xo", "xa-"), "1234567890-" + A),
    ("xoxp", j("xo", "xp-"), "1234567890-" + A),
    ("xoxr", j("xo", "xr-"), "1234567890-" + A),
    ("AIza", j("AI", "za"), "Sy" + A + "xyz12345678901"),
    ("AKIA", j("AK", "IA"), "ABCDEFGH12345678"),
    ("ASIA", j("AS", "IA"), "ABCDEFGH12345678"),
    ("glpat", j("gl", "pat-"), A),
    ("hf", j("h", "f_"), A + "abcdefghijklmn"),
    ("rk_", j("r", "k_"), A),
    ("rk_live", j("rk", "_live_"), A + B),
    ("pk_live", j("pk", "_live_"), A + B),
    ("sk_live", j("sk", "_live_"), A + B),
    ("npm", j("np", "m_"), A + "abcdefghijklmnop"),
]


@pytest.mark.parametrize("name,prefix,tail", SECRETS, ids=[x[0] for x in SECRETS])
def test_praefix_token_entfernt(name, prefix, tail):
    secret = prefix + tail
    out = s.scrub(f"Hier ist der Wert {secret} für den Test.")
    assert secret not in out and tail[:12] not in out
    assert s.ERSATZ in out and out.startswith("Hier ist der Wert") and out.endswith("für den Test.")
    assert not s.server_refuses(out)


CONTEXT = [
    ("authorization-bearer", "curl -H 'Authorization: Bearer " + A + B + "' https://x.example", A),
    ("authorization-basic", "Authorization: Basic dXNlcjpwYXNzd29yZDEyMw==", "dXNlcjpwYXNzd29yZDEyMw"),
    ("bearer", "nimm bearer " + A + " dafür", A),
    ("basic", "Header basic dXNlcjpwYXNzd29yZDEyMw== gesetzt", "dXNlcjpwYXNzd29yZDEyMw"),
    ("url-token", "https://api.example.com/v1?token=" + A + "&x=1", A),
    ("url-key", "https://api.example.com/v1?key=" + A, A),
    ("url-sig", "https://cdn.example.com/f.png?expires=1&sig=" + A, A),
    ("url-secret", "https://h.example/cb?secret=" + A, A),
    ("url-password", "https://h.example/login?user=a&password=Hunter2isGood", "Hunter2isGood"),
    ("url-access_token", "https://h.example/#x?access_token=" + A, A),
    ("url-userpass", j("git clone https://olli:", "Platzhalter", "Pw0rd", "@github.com/x/y.git"), j("Platzhalter", "Pw0rd")),
    ("url-userpass-postgres", j("postgres://app:", "platz", "halter77", "@db.internal:5432/main"), j("platz", "halter77")),
    ("jwt", "Token " + ".".join((j("ey", "JhbGciOi", "JIUzI1NiJ9"), j("ey", "JzdWIiOi", "JQbGF0emhhbHRlciJ9"),
                                 j("PLATZ", "halter_", "SIG_", "nur_test_99"))) + " ok", j("PLATZ", "halter_", "SIG")),
    ("env-KEY", "export LEMLIST_API_KEY=" + A, A),
    ("env-TOKEN", "GH_TOKEN=Zz9" + A + " gh pr list", "Zz9" + A),
    ("env-SECRET", "CLIENT_SECRET='geheim-wert-77'", "geheim-wert-77"),
    ("env-PASSWORD", "DB_PASSWORD=Sommer2026!", "Sommer2026!"),
    ("env-PASSWD", j("PASS", "WD=", "Platzhalter", "2027x"), j("Platzhalter", "2027x")),
    ("env-PASS", "SMTP_PASS=MailPass99", "MailPass99"),
    ("env-AUTH", "NPM_AUTH=abc123def456", "abc123def456"),
    ("env-COOKIE", "SESSION_COOKIE=c00kieWert42", "c00kieWert42"),
    ("env-CREDENTIAL", "AZURE_CREDENTIAL=cr3dWert99x", "cr3dWert99x"),
    ("json-password", '{"user": "a", "password": "hunter2hunter2"}', "hunter2hunter2"),
    ("json-apiKey", '{"apiKey": "k3y-Wert-xyz"}', "k3y-Wert-xyz"),
    ("yaml-token", "token: tok3nWert77", "tok3nWert77"),
    ("hex32", "Hash 0123456789abcdef0123456789abcdef im Text", "0123456789abcdef0123456789abcdef"),
    ("hex64", "salt=" + "a1" * 32, "a1" * 32),
    ("base64-40", "Wert " + "Qm9vZ2llV29vZ2llMTIzNDU2Nzg5MGFiY2RlZmdo+/AbC=" + " Ende", "Qm9vZ2llV29vZ2llMTIzNDU2"),
    ("base64-slash", "Wert " + "Qm9vZ2llV29vZ2llMTIz/NDU2Nzg5MGFiY2RlZmdoQWJj" + " Ende", "Qm9vZ2llV29vZ2llMTIz"),
    ("urlsafe-40", "Wert " + "aB3_dE6-gH9_jK2-mN5_pQ8-sT1_vW4-yZ7_bC0-eF" + " Ende", "aB3_dE6-gH9_jK2"),
]


@pytest.mark.parametrize("name,text,secret", CONTEXT, ids=[x[0] for x in CONTEXT])
def test_kontext_muster_entfernt(name, text, secret):
    out = s.scrub(text)
    assert secret not in out, name
    assert s.ERSATZ in out
    assert not s.server_refuses(out)


def test_pem_ganzer_block_mehrzeilig():
    head, tail = j("-----BEGIN ", "RSA PRIVATE", " KEY-----"), j("-----END ", "RSA PRIVATE", " KEY-----")
    pem = head + "\n" + j("MIIEow", "PLATZHALTER", "zeile1") + "\n" + j("Zm9v", "PLATZHALTER", "zeile2") + "\n" + tail
    out = s.scrub(f"Schlüssel:\n{pem}\nDanach geht es weiter.")
    assert "MIIEow" not in out and "Zm9v" not in out and "BEGIN" not in out and "END RSA" not in out
    assert out.endswith("Danach geht es weiter.") and not s.server_refuses(out)


def test_pem_ohne_ende_bis_textende():
    out = s.scrub("Anfang " + j("-----BEGIN ", "OPENSSH PRIVATE", " KEY-----") + "\n" + j("b3Bl", "PLATZHALTER") + "\nabgeschnitten")
    assert out.startswith("Anfang ") and "b3Bl" not in out and "abgeschnitten" not in out


def test_zaehler_je_muster():
    c = {}
    s.scrub(j("vh", "ak_") + A + " und https://a:b1234567@h.example und 0123456789abcdef0123456789abcdef", c)
    assert c.get("praefix") == 1 and c.get("url_zugang") == 1 and c.get("hex") == 1
    assert set(c) <= set(s.MUSTER)


def test_git_sha_40_wird_entfernt_kurzer_bleibt():
    """Bewusst: der Server lehnt 32+ gemischte Zeichen ab (ganzer Eintrag weg), darum geht ein voller
    SHA auch im git-Kontext raus; der kurze SHA (übliche Schreibweise) bleibt."""
    sha = "53c903a7e1f2d3c4b5a6978877665544332211aa"
    out = s.scrub(f"git show {sha} und kurz 53c903a7")
    assert sha not in out and "kurz 53c903a7" in out and not s.server_refuses(out)


NORMAL = [
    "Ich baue jetzt den Wissen-Sync und melde mich, wenn die Tests grün sind.",
    "Der PR #230 ist gestapelt auf feat/gedaechtnis-befehle, Kopf 53c903a7.",
    "Pfad: /home/oliver/voicehook-v4-call-link-fix/src/voicehook_agent/wissentranskript.py",
    "Wir brauchen einen neuen Token für den Deploy, frag Oliver.",
    "Basic configuration reicht für den ersten Lauf.",
    "author: Oliver, reviewer: Bruno",
    "bypass: nein, wir gehen über die Kette.",
    "curl -H 'Authorization: Bearer $VOICEHOOK_AGENT_KEY' ist der Platzhalter.",
    "TOKEN=${VOICEHOOK_AGENT_KEY} bleibt als Platzhalter stehen.",
    "Öffne https://voicehook.ai/r/abc-def?lang=de im Browser.",
    "Die Datei test_einstellungen_standard_put_und_freigabe läuft grün.",
    "Um 14:05 hat Nora gesagt: passt so, mach weiter.",
    "Der Schlüssel liegt im orb unter GITHUB_TOKEN, nie auf der Platte.",
    "sk-learn ist keine Abhängigkeit, und hf_transfer auch nicht.",
    "Schalter VOICEHOOK_LIVE_V5_GRAPH_MIN_WORDS und test_namen_mit_409 bleiben lesbar.",
    "Die Klasse WissenTranskriptSyncHandler2026 und getUserSettingsForAccount laufen.",
    "Branch feat/wissen-transkripte-v2-Abschluss ist gepusht.",
    "Ordner -home-oliver-voicehook-v4-call-link-fix-worktree-2026-12-15 bleibt.",
    "Test test_einstellungen_standard_put_und_freigabe_v2_2026_mit_409 läuft.",
    "Log unter /tmp/claude-1000/-home-oliver-Projekt2026-Abc/e6cc8cce-b72e/tasks/Br8s5QimiXy12_ab/out",
]


@pytest.mark.parametrize("text", NORMAL)
def test_normale_saetze_bleiben(text):
    assert s.scrub(text) == text


def test_server_abgleich_greift_als_letztes():
    """Ein Präfix-Token ohne Ziffer unter 20 Zeichen lässt das Präfix-Muster bewusst stehen (hf_transfer);
    die zweite Linie des Servers (secret_grund_hart, ab 16) fängt es trotzdem."""
    c = {}
    out = s.scrub("Wert " + j("gh", "o_") + "abcdefghijklmnopq" + " ok", c)
    assert not s.server_refuses(out) and c.get("server", 0) == 1


# --------------------------------------------------------------------------- #
# Brunos Positivkontrolle (voicehook-v4 #1236, Kommentar 7737313662): jede Form der Tabelle als Fall.
# Werte zur Laufzeit erzeugt (fester Seed), kein Literal im Quelltext.
# --------------------------------------------------------------------------- #
def _rnd(n: int, seed: int, alphabet: str = "") -> str:
    import random
    abc = alphabet or "abcdefghijkmnopqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    r = random.Random(seed)
    while True:
        v = "".join(r.choice(abc) for _ in range(n))
        if alphabet or (any(c.islower() for c in v) and any(c.isupper() for c in v)
                        and any(c.isdigit() for c in v)):
            return v


R20, R24, R32 = _rnd(20, 1), _rnd(24, 2), _rnd(32, 3)
HEX32 = _rnd(32, 4, "0123456789abcdef")
UUID = "-".join((_rnd(8, 5, "0123456789abcdef"), _rnd(4, 6, "0123456789abcdef"), "4" + _rnd(3, 7, "0123456789abcdef"),
                 "8" + _rnd(3, 8, "0123456789abcdef"), _rnd(12, 9, "0123456789abcdef")))
CURL, URL = "cu" + "rl", " https://api.example.com/v1"   # zusammengesetzt, damit gitleaks curl-auth-user nicht anschlägt
PW = "Sonne" + "2026" + "Mond"          # Wert ohne Zufallsgestalt: nur der Name/Kontext darf ihn finden
PW2 = "Hg7!" + "kd92Lq"
TG = "1234" + "56789:AA" + _rnd(33, 10, "abcdefghijkmnopqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ0123456789_-")

BRUNO = [
    ("zufall-32-ohne-name", f"der Wert ist {R32}", R32),
    ("zufall-24-ohne-name", f"nimm {R24} als Schlüssel", R24),
    ("zufall-20-ohne-name", f"Schlüssel {R20} gilt bis morgen", R20),
    ("hex32-lemlist", f"lemlist key {HEX32}", HEX32),
    ("uuid-als-schluessel", f"der Schlüssel ist die UUID {UUID}", UUID),
    ("zuweisung-ohne-wort", f"LEMLIST_PROD={R32}", R32),
    ("export-ohne-wort", f"export LEMLIST={HEX32}", HEX32),
    ("zuweisung-ohne-wort-24", f"ZAPMAIL={R24} danach", R24),
    ("curl-u-nur-pass", j(CURL, " -u :", PW, URL), PW),
    ("curl-u-user-pass", j(CURL, " -u olli:", PW, URL), PW),
    ("curl-user-lang", j(CURL, " --user olli:", PW, URL), PW),
    ("curl-user-gleich", j(CURL, " --user=olli:", PW, URL), PW),
    ("curl-u-quote", j(CURL, " -u ", chr(39), "olli:", PW, chr(39), URL), PW),
    ("header-x-api-key", f"x-api-key: {PW}", PW),
    ("header-X-API-Key-curl", f"curl -H 'X-API-Key: {PW}' https://api.example.com", PW),
    ("header-x-auth-token", f"x-auth-token: {PW}", PW),
    ("header-api-key", f"api-key: {PW}", PW),
    ("header-x-access-token", f"-H \"x-access-token: {PW}\"", PW),
    ("camel-ClientSecret", f"ClientSecret: {PW}", PW),
    ("camel-apiKey", f"apiKey: {PW}", PW),
    ("camel-accessToken", f"accessToken={PW}", PW),
    ("camel-refreshToken", f"refreshToken: {PW}", PW),
    ("json-maskiert-token", f'{{\\"token\\": \\"{PW}\\"}}', PW),
    ("json-maskiert-apiKey", f'log: {{\\"apiKey\\":\\"{PW}\\",\\"n\\":1}}', PW),
    ("json-maskiert-password", f'\\"password\\" : \\"{PW2}\\"', PW2),
    ("query-access", f"https://h.example/cb?access={PW}&x=1", PW),
    ("query-client_secret", f"https://h.example/t?client_secret={PW}", PW),
    ("pwd-gleich", f"pwd={PW}", PW),
    ("pw-doppelpunkt", f"pw: {PW}", PW),
    ("passphrase", f"passphrase: {PW}", PW),
    ("telegram-bot", f"Bot-Token {TG} für den Kanal", TG),
    ("telegram-url", f"https://api.telegram.org/bot{TG}/sendMessage", TG.split(":")[1]),
    ("passwort-ist", f"Passwort ist {PW2}", PW2),
    ("passwort-lautet", f"das passwort lautet {PW2}", PW2),
    ("password-is", f"the password is {PW2} for now", PW2),
    ("header-mehrzeilig", f"Header:\nx-api-key: {PW}\nnächste Zeile", PW),
    # Zusätze aus dem Review #1236 (Koordinator 15.12.)
    ("json-maskiert-api_key", f'{{\\"api_key\\": \\"{PW}\\"}}', PW),
    ("token-klein-doppelpunkt", "token: " + "hunter2" + "hunter2", "hunter2" + "hunter2"),
    ("slack-webhook", "https://hooks.slack.com/services/T0" + _rnd(8, 11, "ABCDEFGHJKLMNPQRSTUVWXYZ0123456789")
     + "/B0" + _rnd(8, 12, "ABCDEFGHJKLMNPQRSTUVWXYZ0123456789") + "/" + R24, R24),
    ("url-kodiert-praefix", "https://x.example/?q=" + j("gh", "p%5F") + R32, R32),
    ("url-kodiert-name", "https://x.example/v1?api%5Fkey=" + PW + "&n=2", PW),
    ("token-ueber-umbruch", "Token " + j("gh", "p_") + R32[:10] + "\n" + R32[10:] + " Ende", R32[10:]),
]


@pytest.mark.parametrize("name,text,secret", BRUNO, ids=[x[0] for x in BRUNO])
def test_bruno_positivkontrolle(name, text, secret):
    out = s.scrub(text)
    assert secret not in out, name
    assert s.ERSATZ in out
    assert not s.server_refuses(out)


def test_bruno_fliesstext_ohne_verb_bleibt_bekannte_luecke():
    """Bewusst offen (Bruno #1236 Punkt 4): ein Passwort ohne Gestalt und ohne Kontextwort wird nicht erkannt.
    Die Bereinigung ist eine Schutzschicht, keine Garantie. Rot, sobald sich das ändert (dann Doku anpassen)."""
    assert s.scrub(f"mein altes war {PW} glaube ich") == f"mein altes war {PW} glaube ich"
