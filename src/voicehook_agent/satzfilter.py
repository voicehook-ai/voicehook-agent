"""Filter for the one sentence per session (agentensatz.py): nothing that identifies a person, customer or secret.

Runs as its OWN process with the python of a separate environment (Microsoft Presidio, spaCy de_core_news_lg, wordfreq;
`voicehook-agent agenten-stand filter-einrichten`), because the CLI itself stays stdlib-only. Lines of JSON on stdin,
one answer line each; texts never reach argv, disk or a log. Any error means: no sentence (fail closed).

  {"op": "start", "sperr": [...], "erlaubt": [...]}   -> {"ok": true}
  {"op": "ein", "texte": [...]}                       -> {"texte": [str | null, ...], "gruende": {...}}
  {"op": "aus", "texte": [...]}                       -> {"texte": [str | null, ...], "gruende": {...}}

"ein" cleans a session's message BEFORE the model sees it: hits become placeholders, a sentence with a secret is dropped
as a whole. "aus" checks the model's sentence before it leaves the machine: any hit discards it, no hit is repaired.

Why Presidio is not enough (measured 22.12.2026): it does not know secrets, misses names without context, German street
addresses, and every company named with everyday words. So, in this order:
  1. secrets (key prefixes, bearer, JWT, PEM, "password is ..."), 2. the owner's own block list of customers,
  3. patterns: URL, domain, mail, path, file, phone, IBAN, money, address, id, title + name, legal form,
  4. Presidio with the German model, 5. positive check: a capitalised word stays only if it is a common word and not
  tagged as a name; everything unknown goes, also when no list has it. 6. private topics (health, religion, money,
  family ...): no name needed to be sensitive, so the whole sentence becomes PRIVAT.
"""
from __future__ import annotations

import json
import re
import sys
from collections import Counter

LUECKE = "[…]"
EIN_MAX = 900            # characters of cleaned text per session for the model
AUS_MAX = 120            # characters of the final sentence
HAEUFIG = 2.0            # wordfreq zipf: below this a word counts as unknown

GEHEIM = re.compile(
    r"(?i)-----BEGIN|\bbearer\s+\S{8,}"
    r"|\b(?:sk|pk|rk|re|whsec|vhak|vhdv|vhw|gh[pousr]|github_pat|xox[abpr]|sbp|sb_secret|glpat|hf|npm|pypi)[_-][A-Za-z0-9_-]{12,}"
    r"|\bAIza[0-9A-Za-z_-]{20,}|\b(?:AKIA|ASIA)[0-9A-Z]{12,}|\beyJ[A-Za-z0-9_-]{8,}"
    r"|\b(?:passwor[dt]|kennwort|passphrase|token|secret|api[ _-]?key|schl[üu]ssel)\b\s*(?:[=:]|ist\b|is\b|lautet\b)\s*\S+"
    r"|(?<![\w/+-])(?=[\w/+-]*\d)(?=[\w/+-]*[A-Za-z])[A-Za-z0-9_/+-]{32,}")
# mode open: the one lock that stays (Oliver 22.12.: secrets out, names in). "Das Passwort ist geändert" passes, a value
# does not. The server has the same pattern (voicehook-v4 agenten_stand.GEHEIM).
GEHEIM_OPEN = re.compile(
    r"(?i)-----BEGIN|\bbearer\s+\S{8,}|://[^\s/:@]+:[^\s/@]+@"
    r"|\b(?:sk|pk|rk|re|whsec|vhak|vhdv|vhw|gh[pousr]|github_pat|xox[abpr]|sbp|sb_secret|glpat|hf|npm|pypi)[_-][A-Za-z0-9_-]{12,}"
    r"|\bAIza[0-9A-Za-z_-]{20,}|\b(?:AKIA|ASIA)[0-9A-Z]{12,}|\beyJ[A-Za-z0-9_-]{8,}"
    r"|\b(?:passwor[dt]|kennwort|passphrase|passwd|pwd)\w*\s*(?:[=:]\s*\S{4,}|(?:ist|is|lautet)?\s*(?:[„“\"'`]\S|(?=\S*[\d$%&#@*_])\S{4,}))"
    r"|\b(?:token|secret|api[ _-]?key|(?:api-?|zugangs)?schl[üu]ssel|pin)\b\s*(?:[=:]|ist\b|is\b|lautet\b)?\s*[„“\"'`]?(?=\S*\d)[^\s]{4,}"
    r"|(?<![\w/+-])(?=[\w/+-]*\d)(?=[\w/+-]*[A-Za-z])[A-Za-z0-9_/+-]{32,}")
_G = r"[A-ZÄÖÜ][\wäöüß&.-]*"
MUSTER = (
    ("url", re.compile(r"(?i)\b(?:[a-z][a-z0-9+.-]*://|www\.)\S+")),
    ("handle", re.compile(r"(?<!\w)@\w[\w.-]+")),
    ("mail", re.compile(r"\S+@\S+")),
    ("domain", re.compile(r"(?i)\b(?:[a-z0-9-]+\.)+(?:de|com|ai|io|net|org|eu|at|ch|app|dev|cloud|info|shop|co|uk|fr|nl|cc|me)\b(?:/\S*)?")),
    ("pfad", re.compile(r"(?<!\w)~?/[\w.@+-]+(?:/[\w.@+-]*)*|\b[\w.-]+/[\w.-]+/[\w./-]*|\b[A-Za-z]:\\\S+")),
    ("datei", re.compile(r"(?i)\b[\w-]+\.(?:py|jsx?|tsx?|mjs|md|json|csv|html|css|sh|txt|sql|ya?ml|toml|pdf|xlsx?|docx?|log|png|jpe?g|sqlite)\b")),
    ("iban", re.compile(r"\b[A-Z]{2}\d{2}(?: ?[A-Z0-9]{4}){3,}(?: ?[A-Z0-9]{1,4})?")),
    ("geld", re.compile(r"(?i)(?:€|\$|\beur|\busd)\s?\d[\d.,]*\s?k?|\b\d[\d.,]*\s?k?\s?(?:€|\$|eur\b|euro\b|usd\b|dollar\b)")),
    ("adresse", re.compile(r"\b[A-ZÄÖÜ][\wäöüß.-]*(?:[ -][A-ZÄÖÜ][\wäöüß.-]*)*(?:stra(?:ß|ss)e|str\.|weg|platz|allee|gasse|ring|damm|ufer)\s?\d+\s?[a-z]?\b|\b\d{5}\s+" + _G)),
    ("adresse", re.compile(r"\b(?:Am|An der|An den|Auf der|Auf dem|Im|In der|Zum|Zur|Unter den)\s+" + _G + r"\s+\d+\s?[a-z]?\b")),
    ("telefon", re.compile(r"(?<!\w)\+?\d[\d ()/\-]{6,}\d")),
    ("anrede", re.compile(r"\b(?:Herrn?|Frau|Dr\.|Prof\.|Familie|Mr\.?|Mrs\.?|Ms\.?)\s+(?:(?:Dr\.|Prof\.)\s+)*" + _G + r"(?:[ -]" + _G + ")?")),
    ("firma", re.compile(r"(?:" + _G + r"\s+(?:& )?){0,4}" + _G + r"\s+(?:GmbH(?: & Co\. KG)?|AG|KG|SE|UG|OHG|GbR|e\.\s?V\.|Ltd|Inc|LLC)\b\.?")),
    ("firma", re.compile(_G + r"\s+(?:&|und)\s+(?:Söhne|Sohn|Partner|Co\.?|Töchter|Cie\.?)(?!\w)|" + _G + r"\s+&\s+" + _G)),
    ("id", re.compile(r"\b(?=[\w-]*\d)(?=[\w-]*[A-Za-z])[\w-]{8,}\b")),
)
PRIVAT = "Arbeitet an einem privaten Thema."
HEIKEL = re.compile(
    r"(?i)\b(?:krank|erkrank|gesundheit|arzt|ärzt|therap|diagnos\w*(?:krankheit|arzt)|medikament|depress|schwanger|psych|sucht(?:mittel|problem)"
    r"|relig|islam|muslim|christlich|kirche|moschee|gebet|beten|fasten|ramadan|spende"
    r"|finanzamt|steuer(?:erkl|besch|schuld|berat)|kontostand|gehalt|gehälter|schulden|kredit(?!or)|aktie|depot|trading|\w*-trade|trades?\b"
    r"|krypto|bitcoin|versicherung|miete|ehe(?:frau|mann|\b)|scheidung|familie|kinder|ex-?freund|sexu|partei\b|gewerkschaft|vorstraf"
    r"|anwalt|strafanzeige|kündigung(?:sgespräch|sschutz)|abmahnung|selbstvertrauen|gewicht\b|diät)\w*")
AMPEL = re.compile("[\U0001F534\U0001F7E0-\U0001F7EB⚪⚫]")
_SATZ = re.compile(r"(?<=[.!?])(?<!\bDr\.)(?<!\bProf\.)(?<!\bMr\.)(?<!\bMrs\.)(?<!\bMs\.)(?<!\bCo\.)(?<!\bSt\.)\s+(?=[A-ZÄÖÜ„])|\n+")
_CODE = re.compile(r"```[\s\S]*?(?:```|\Z)")
# words of the trade: never a customer, always readable
FACH = frozenset("""agent agenten api app backend backup branch browser bug build call calls check chat ci cli code commit
container cron daemon dashboard debug deploy deploys docker dokumentation e-mail e-mails endpoint feature feedback fix
frontend git github hook import job json login log logs mail mails merge migration monitoring oauth pipeline plugin
portal pr prs pull push query refactoring release repo request review rollback route script server session sessions setup
sms sql staging status sync task test tests token tool tools trigger ui update upload url webhook widget workflow
workflows worker prod staging produktion livegang deployment issue issues freigabe auslöser schnittstelle claude haiku opus sonnet codex gemini delta kampagne kampagnen kunde kunden lead leads""".split())  # noqa: SIM905

# how the model starts its sentence; the tagger takes some of these for names
VERBEN = frozenset("""analysiert arbeitet aktualisiert baut behebt berichtet bereitet beschreibt bestätigt dokumentiert
ergänzt erstellt fasst führt hält hat holt importiert ist gibt liefert klärt korrigiert lädt liest markiert meldet migriert misst ordnet plant probiert prüft
räumt recherchiert richtet sammelt schließt schreibt setzt sichert spielt startet stellt sucht testet überarbeitet
übergibt überwacht untersucht vergleicht verbessert veröffentlicht wartet wertet zählt""".split())  # noqa: SIM905

# last part of compounds that name work, not a customer ("Kampagnenwerte", "Namensfilterung"); finished sentence only
GRUND = re.compile(r"(?i)[a-zäöüß-]{3,}(?:abgleich|abfrage|analyse|angaben?|anzeigen?|aufnahme|auswertung|bericht|daten|datei(?:en)?"
                   r"|entwurf|ergebnisse?|fälle?n?|fehler|filter|filterung|frage|fragen|funktion(?:en)?|kosten|liste|listen|lücken?"
                   r"|meldung(?:en)?|migration|problem|probleme|prüfung(?:en)?|quellen?|regeln?|schritte?|signale?|suche|tests?"
                   r"|treffer|übersicht|überwachung|vergleich|werte|widersprüche?|zeilen?)$")


def sperr_rx(namen: list[str]) -> re.Pattern | None:
    """Block list as one pattern: any case, spaces / hyphens / underscores alike, with a German ending."""
    teile = sorted({" ".join(n.split()) for n in namen if len(n.strip()) >= 3}, key=len, reverse=True)
    if not teile:
        return None
    return re.compile(r"(?i)(?<!\w)(?:" + "|".join(r"[\s_-]*".join(re.escape(w) for w in re.split(r"[\s_-]+", t) if w)
                                                   for t in teile) + r")\w{0,3}(?!\w)")


def ohne_format(z: str) -> str:
    z = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", z)
    z = re.sub(r"`[^`]*`", " ", z)
    return " ".join(re.sub(r"^[\s#>*\-)|]+|\*\*|__|\|", " ", z).split())


class Filter:
    def __init__(self, nlp, analyse, haeufigkeit, sperr: list[str], erlaubt: list[str]) -> None:
        self.nlp, self.analyse, self.haeufigkeit = nlp, analyse, haeufigkeit
        self.sperr = sperr_rx(sperr)
        self.ok = FACH | {w.casefold() for w in erlaubt}
        self.gruende: Counter = Counter()

    def _treffer(self, z: str, fertig: bool = False) -> tuple[str, int]:
        """(text with placeholders, number of hits); secrets are handled by the callers."""
        n = 0
        if self.sperr:
            z, k = self.sperr.subn(LUECKE, z)
            n += k
            self.gruende["sperrliste"] += k
        for art, rx in MUSTER:
            z, k = rx.subn(LUECKE, z)
            n += k
            self.gruende[art] += k
        spans = [(r.start, r.end, r.entity_type) for r in self.analyse(z)]
        doc = self.nlp(z)
        weg = set()
        for t in doc:
            w = t.text
            if not w[:1].isalpha() or w.casefold() in self.ok or (t.i == 0 and w.casefold() in VERBEN):
                continue
            arten = {a for s, e, a in spans if s < t.idx + len(w) and t.idx < e}
            if fertig and (GRUND.match(w) or (w.islower() and "PERSON" not in arten)):
                continue
            # the finished sentence was made from cleaned text only: common words and their compounds are fine there
            if fertig and "PERSON" not in arten and t.pos_ != "PROPN" and self._bekannt(w) and not arten:
                continue
            if fertig and "-" in w and self._bekannt(w):      # "Voice-Klon-Aufnahme"
                continue
            name = t.pos_ == "PROPN" or t.ent_type_ in ("PER", "ORG", "LOC") or "PERSON" in arten
            gross = any(c.isupper() for c in w)
            if arten - {"PERSON"} or (gross and name) or ("PERSON" in arten and self.haeufigkeit(w) < 4.5) \
                    or self.haeufigkeit(w) < HAEUFIG:
                weg.add(t.i)
        # German puts no two capitalised nouns side by side: such a pair is a name ("Blaulicht Medien")
        def nomen(i: int) -> bool:
            w = doc[i].text
            if fertig and (GRUND.match(w) or ("-" in w and self._bekannt(w))):
                return False
            return w[:1].isupper() and len(w) > 2 and w.casefold() not in self.ok and doc[i].pos_ in ("NOUN", "PROPN", "ADJ", "X", "VERB") \
                and not (i == 0 and w.casefold() in VERBEN)
        for i in range(len(doc) - 1):
            if nomen(i) and nomen(i + 1) and (i > 0 or doc[i].pos_ in ("NOUN", "PROPN", "X")):
                weg |= {i, i + 1}
        # the rest of a compound name next to a hit ("[…] Logistik", "Weber Maschinenbau") goes with it
        for i in sorted(weg):
            if i + 2 < len(doc) and doc[i + 1].text == "&":
                weg |= {i + 1, i + 2}
            for j in (i - 1, i + 1):
                if 0 <= j < len(doc) and doc[j].text[:1].isupper() and doc[j].pos_ in ("NOUN", "PROPN", "X") \
                        and doc[j].text.casefold() not in self.ok:
                    weg.add(j)
        self.gruende["name"] += len(weg)
        out = "".join((LUECKE + t.whitespace_) if t.i in weg else t.text_with_ws for t in doc)
        out = re.sub(r"(?:\[…\][\s,&-]*){2,}", LUECKE + " ", out)
        return " ".join(out.split()), n + len(weg)

    def _bekannt(self, w: str) -> bool:
        """Common word, or a German compound of common words ("Abgleichsmigration")."""
        w = w.casefold()
        if self.haeufigkeit(w) >= HAEUFIG:
            return True
        for teil in w.split("-") if "-" in w else (w,):
            if self.haeufigkeit(teil) >= HAEUFIG or teil in self.ok:
                continue
            if not any(self.haeufigkeit(b) >= 3.0 and any(self.haeufigkeit(a) >= 3.0 for a in (v, v.removesuffix("s"), v.removesuffix("n"), v + "e"))
                       for v, b in ((teil[:i], teil[i:]) for i in range(4, len(teil) - 3))):
                return False
        return True

    def ein(self, text: str) -> str | None:
        """A session's message -> cleaned material for the model, or None."""
        out, laenge = [], 0
        for z in _SATZ.split(_CODE.sub(" ", text)):
            if AMPEL.search(z) or z.lstrip().startswith("|"):
                continue
            if GEHEIM.search(z):
                self.gruende["geheim"] += 1
                continue
            z = ohne_format(z)
            if len(z.split()) < 4:
                continue
            z, _n = self._treffer(z)
            if len([w for w in z.split() if LUECKE not in w]) < 4:
                continue
            out.append(z)
            laenge += len(z)
            if laenge > EIN_MAX:
                break
        return " ".join(out)[:EIN_MAX] or None

    def aus(self, satz: str) -> str | None:
        """The model's sentence when clean, PRIVAT for a private topic, else None."""
        satz = " ".join(str(satz or "").split()).strip("\"'`„“”")
        satz = re.sub(r"^(?:Der|Ein) (?:Agent|Helfer) (\w)", lambda m: m.group(1).upper(), satz)
        if HEIKEL.search(satz):
            self.gruende["privat"] += 1
            return PRIVAT
        if len(satz.split()) < 2 or len(satz) > AUS_MAX or LUECKE in satz or "[" in satz:
            self.gruende["form"] += 1
            return None
        if GEHEIM.search(satz) or self._treffer(satz, fertig=True)[1]:
            self.gruende["verworfen"] += 1
            return None
        return satz


def laden(sperr: list[str], erlaubt: list[str]) -> Filter:
    from presidio_analyzer import AnalyzerEngine
    from presidio_analyzer.nlp_engine import NlpEngineProvider
    from wordfreq import zipf_frequency
    engine = NlpEngineProvider(nlp_configuration={
        "nlp_engine_name": "spacy", "models": [{"lang_code": "de", "model_name": "de_core_news_lg"}]}).create_engine()
    a = AnalyzerEngine(nlp_engine=engine, supported_languages=["de"])

    def haeufigkeit(w: str) -> float:
        return max(zipf_frequency(w, "de"), zipf_frequency(w, "en"))
    return Filter(engine.nlp["de"], lambda z: a.analyze(text=z, language="de", score_threshold=0.4), haeufigkeit,
                  sperr, erlaubt)


def main() -> int:
    f = None
    for line in sys.stdin:
        try:
            d = json.loads(line)
            if d["op"] == "start":
                f = laden(d["sperr"], d["erlaubt"])
                r = {"ok": True}
            else:
                f.gruende.clear()
                r = {"texte": [getattr(f, {"ein": "ein", "aus": "aus"}[d["op"]])(t) for t in d["texte"]],
                     "gruende": {k: v for k, v in f.gruende.items() if v}}
        except Exception as e:  # noqa: BLE001  class name only: a message could carry text
            r = {"fehler": type(e).__name__}
        print(json.dumps(r, ensure_ascii=False), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
