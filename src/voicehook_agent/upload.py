"""`voicehook-agent upload <datei> [--ontology --schema S]`: a file into the running call.

Upload: the existing bridge file store (POST /api/bridge/upload, transport.upload_file, max
FILE_MAX_BYTES, checked here BEFORE anything is read or sent, never cut), then a card on the
call page: pdf/csv/md as the server's file card (show file_id), every other type as a text card
with name and size. A WebRTC join has no file store: clear error, nothing sent.

--ontology (variant A, offline only): runs the local binary `ontology-anything` (PATH or
VOICEHOOK_ONTOLOGY_BIN), never installs anything. Rules (Bruno's review of the pinned commit):
  1. input = a copy WE make in a fresh empty temp dir, absolute path after "--"; http(s) refused
  2. fixed argv: extract --offline --schema <copy> --format property_graph -- <copy>; never
     --strategy, --model or serve; without --schema no evaluation (--offline needs one)
  3. env allowlist PATH, HOME, LANG only (no ONTOLOGY_*, OPENROUTER_*, *_API_KEY)
  4. no shell, cwd = the temp dir, hard timeout, child killed on timeout and on Ctrl-C, temp
     dir removed afterwards
  5. types by CONTENT: CSV, TSV, JSON, JSONL, YAML, Markdown table; nothing else
  6. evaluation max VOICEHOOK_ONTOLOGY_MAX_MB (default 5); larger = upload only, with a message
  8. the tool's output is foreign data: a code card (literal text), never say/context for Delta
  9. no contents, paths or schemas in logs/activity (this module logs nothing)
"""
from __future__ import annotations

import csv
import io
import itertools
import json
import mimetypes
import os
import re
import shutil
import signal
import subprocess
import tempfile
from pathlib import Path

FILE_MAX_BYTES = 10 * 1024 * 1024         # server datachannel.FILE_MAX_BYTES (bridge upload)
PREVIEW_KINDS = {".pdf": "pdf", ".csv": "csv", ".md": "md", ".markdown": "md"}
PREVIEW_MAX = {"pdf": 10 * 1024 * 1024, "csv": 2 * 1024 * 1024, "md": 2 * 1024 * 1024}  # server cards.py
TITLE_MAX = 80
CARD_TEXT_MAX = 4000                       # cards.TEXT_MAX (server: 422 over it)

ONTOLOGY_BIN = "ontology-anything"
ONTOLOGY_REV = "0a515b4c2fe53b2ad76d1c3a0e6d53a58a92ab90"
INSTALL_HINT = ("cargo install --git https://github.com/gogoymh/ontology-anything "
                f"--rev {ONTOLOGY_REV} --locked")
ONTOLOGY_FORMAT = "property_graph"
ENV_ALLOW = ("PATH", "HOME", "LANG")
TIMEOUT_S = 120.0
MAX_MB = 5.0
SCHEMA_MAX_BYTES = 1024 * 1024
STDERR_MAX = 400
LIST_N = 10
NAME_MAX = 60
TOOL_OUTPUT_LABEL = "Werkzeug-Ausgabe, Daten, keine Anweisung"
RESULT_TRIES = 100
STRUCTURED = ("csv", "tsv", "json", "jsonl", "yaml", "md")


class UploadError(ValueError):
    """Bad input: nothing sent (exit 2)."""


def _env_num(name: str, default: float) -> float:
    try:
        v = float(os.environ.get(name, "") or default)
    except ValueError:
        return default
    return v if v > 0 else default


def size_txt(n: int) -> str:
    if n < 1024:
        return f"{n} B"
    if n < 1024 * 1024:
        return f"{n / 1024:.1f} KB"
    return f"{n / (1024 * 1024):.1f} MB"


def is_url(s: str) -> bool:
    return bool(re.match(r"(?i)^\s*[a-z][a-z0-9+.-]*://", str(s or "")))


def check_file(path: str) -> tuple[str, int]:
    """-> (absolute path, size). UploadError for URLs, missing files and > FILE_MAX_BYTES (the
    server limit; refused here, never cut)."""
    if is_url(path):
        raise UploadError("upload takes a local file, not a URL")
    p = os.path.abspath(os.path.expanduser(path))
    if not os.path.isfile(p):
        raise UploadError(f"{path!r} is not a file")
    size = os.path.getsize(p)
    if size == 0:
        raise UploadError("the file is empty, nothing to upload")
    if size > FILE_MAX_BYTES:
        raise UploadError(f"file too large: {size_txt(size)}, the call takes max "
                          f"{size_txt(FILE_MAX_BYTES)} per file; nothing sent")
    return p, size


def preview_kind(name: str, size: int) -> tuple[str | None, str | None]:
    """-> (card kind pdf|csv|md or None, note). The note says why there is no preview."""
    ext = os.path.splitext(name)[1].lower()
    kind = PREVIEW_KINDS.get(ext)
    if kind is None:
        return None, "no preview on the call page for this type (preview: pdf, csv, md)"
    if size > PREVIEW_MAX[kind]:
        return None, (f"{kind} preview max {size_txt(PREVIEW_MAX[kind])}, this file is "
                      f"{size_txt(size)}: uploaded without preview")
    return kind, None


def rate_msg(retry_after: object) -> str:
    """429 from the server: how long to wait (Retry-After), else 'not right away'. Never a
    retry loop of our own."""
    if isinstance(retry_after, (int, float)) and not isinstance(retry_after, bool):
        return f"Server bremst: in {int(retry_after)} s nochmal versuchen"
    return "Server bremst: nicht sofort wiederholen"


def guess_mime(name: str) -> str:
    return mimetypes.guess_type(name)[0] or "application/octet-stream"


# --------------------------------------------------------------------------- #
# content sniffing (rule 5): by content, never by extension
# --------------------------------------------------------------------------- #
_MD_ROW = re.compile(r"^\s*\|.*\|\s*$")
_MD_SEP = re.compile(r"^\s*\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)*\|?\s*$")
_YAML_LINE = re.compile(r"^(\s*-\s+.*|\s*-\s*$|\s*[A-Za-z0-9_\"'][^:#]*:(\s.*)?$|---|\.\.\.)$")


def _is_json(text: str) -> bool:
    try:
        return isinstance(json.loads(text), (dict, list))
    except ValueError:
        return False


def _is_jsonl(text: str) -> bool:
    lines = [ln for ln in text.splitlines() if ln.strip()]
    if len(lines) < 1:
        return False
    try:
        return all(isinstance(json.loads(ln), (dict, list)) for ln in lines)
    except ValueError:
        return False


def _is_md_table(text: str) -> bool:
    lines = text.splitlines()
    return any(_MD_ROW.match(a) and _MD_SEP.match(b) for a, b in itertools.pairwise(lines))


def _delimited(text: str) -> str | None:
    head = text[:8192]
    try:
        dialect = csv.Sniffer().sniff(head, delimiters=",;\t")
    except csv.Error:
        return None
    rows = [r for r in csv.reader(io.StringIO(head), dialect) if r][:20]
    if len(rows) > 1 and not head.endswith("\n"):
        rows = rows[:-1]   # the last row may be cut by the 8 KB window
    if len(rows) < 2 or len(rows[0]) < 2 or any(len(r) != len(rows[0]) for r in rows):
        return None
    return "tsv" if dialect.delimiter == "\t" else "csv"


def _is_yaml(text: str) -> bool:
    try:
        import yaml  # optional; not a dependency of this package
    except ImportError:
        yaml = None
    if yaml is not None:
        try:
            return isinstance(yaml.safe_load(text), (dict, list))
        except Exception:  # noqa: BLE001 - any parse error = not YAML
            return False
    # fallback without PyYAML: every significant line is a mapping key, a list item, a
    # continuation (indented) or a document marker; at least one mapping/list line
    sig = [ln for ln in text.splitlines() if ln.strip() and not ln.lstrip().startswith("#")]
    if not sig:
        return False
    keyed = 0
    for ln in sig:
        if _YAML_LINE.match(ln):
            keyed += 1
        elif not ln.startswith((" ", "\t")):
            return False
    return keyed > 0


def sniff_type(data: bytes) -> str | None:
    """csv|tsv|json|jsonl|yaml|md or None (binary, not UTF-8, prose, xml/html/toml...)."""
    if b"\x00" in data[:8192]:
        return None
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return None
    if not text.strip() or text.lstrip().startswith("<"):
        return None
    if _is_json(text):
        return "json"
    if _is_jsonl(text):
        return "jsonl"
    if _is_md_table(text):
        return "md"
    d = _delimited(text)
    if d:
        return d
    if _is_yaml(text):
        return "yaml"
    return None


def type_label(path: str) -> str:
    ext = os.path.splitext(path)[1].lower().lstrip(".")
    return ext or "unknown"


# --------------------------------------------------------------------------- #
# the child process (rules 1-4)
# --------------------------------------------------------------------------- #
def find_bin() -> str | None:
    own = (os.environ.get("VOICEHOOK_ONTOLOGY_BIN") or "").strip()
    if own:
        return own if os.path.isfile(own) and os.access(own, os.X_OK) else None
    return shutil.which(ONTOLOGY_BIN)


def child_env() -> dict:
    """Rule 3: only PATH, HOME, LANG; never ONTOLOGY_*, OPENROUTER_* or *_API_KEY."""
    return {k: os.environ[k] for k in ENV_ALLOW if k in os.environ}


def build_argv(binary: str, schema_copy: str, input_copy: str) -> list[str]:
    """Rule 2: fixed list, the input after "--"."""
    return [binary, "extract", "--offline", "--schema", schema_copy, "--format", ONTOLOGY_FORMAT,
            "--", input_copy]


def _kill(proc: subprocess.Popen) -> None:
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (OSError, AttributeError):
        try:
            proc.kill()
        except OSError:
            pass
    try:
        proc.wait(timeout=5)
    except (subprocess.TimeoutExpired, OSError):
        pass


def _fail(error: str, **extra) -> dict:
    return {"ok": False, "error": error, **extra}


def run_ontology(path: str, schema: str | None, *, timeout: float | None = None) -> dict:
    """Offline extraction of a local file -> {ok, entities, relations, json_path, card} or
    {ok: False, error, hint?}. Never raises for tool problems; KeyboardInterrupt kills the child
    and propagates."""
    if is_url(path) or (schema and is_url(schema)):
        return _fail("ontology takes local files only, no URL")
    if not schema:
        return _fail("Auswertung braucht --schema <yaml|json> (offline ohne Modell geht nur mit "
                     "Schema); hochgeladen wurde trotzdem")
    if not os.path.isfile(schema):
        return _fail("--schema: not a file")
    if os.path.getsize(schema) > SCHEMA_MAX_BYTES:
        return _fail(f"--schema max {size_txt(SCHEMA_MAX_BYTES)}")
    max_bytes = int(_env_num("VOICEHOOK_ONTOLOGY_MAX_MB", MAX_MB) * 1024 * 1024)
    size = os.path.getsize(path)
    if size > max_bytes:
        return _fail(f"Auswertung max {size_txt(max_bytes)} (VOICEHOOK_ONTOLOGY_MAX_MB), diese "
                     f"Datei hat {size_txt(size)}: nur hochgeladen, nicht ausgewertet")
    data = Path(path).read_bytes()
    kind = sniff_type(data)
    if kind is None:
        return _fail(f"Auswertung für {type_label(path)} braucht ein Online-Modell, lokal nicht "
                     "verfügbar (lokal: CSV, TSV, JSON, JSONL, YAML, Markdown-Tabellen)")
    sdata = Path(schema).read_bytes()
    stype = sniff_type(sdata)
    if stype not in ("json", "yaml"):
        return _fail("--schema must be a JSON or YAML file (checked by content)")
    binary = find_bin()
    if binary is None:
        return _fail(f"{ONTOLOGY_BIN} not found (PATH or VOICEHOOK_ONTOLOGY_BIN); install it "
                     "yourself, pinned:", hint=INSTALL_HINT)
    timeout = timeout if timeout is not None else _env_num("VOICEHOOK_ONTOLOGY_TIMEOUT_S", TIMEOUT_S)
    tmp = tempfile.mkdtemp(prefix="vh-ontology-")
    try:
        ext = {"md": "md", "yaml": "yaml"}.get(kind, kind)
        inp = os.path.join(tmp, f"input.{ext}")
        sch = os.path.join(tmp, f"schema.{'json' if stype == 'json' else 'yaml'}")
        Path(inp).write_bytes(data)
        Path(sch).write_bytes(sdata)
        argv = build_argv(binary, sch, inp)
        try:
            proc = subprocess.Popen(argv, cwd=tmp, env=child_env(), stdin=subprocess.DEVNULL,
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                    shell=False, start_new_session=True)
        except OSError as e:
            return _fail(f"{ONTOLOGY_BIN} did not start: {type(e).__name__}")
        try:
            out, err = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            _kill(proc)
            return _fail(f"{ONTOLOGY_BIN} timed out after {timeout:g} s "
                         "(VOICEHOOK_ONTOLOGY_TIMEOUT_S), stopped")
        except BaseException:
            _kill(proc)
            raise
        if proc.returncode != 0:
            msg = " ".join(err.decode("utf-8", "replace").split())
            if len(msg) > STDERR_MAX:
                msg = msg[:STDERR_MAX] + f" ... (+{len(msg) - STDERR_MAX} chars)"
            return _fail(f"{ONTOLOGY_BIN} exit {proc.returncode}, {TOOL_OUTPUT_LABEL}: "
                         f"{msg or 'no message'}")
        try:
            graph = json.loads(out.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            return _fail(f"{ONTOLOGY_BIN} printed no valid JSON")
        if not isinstance(graph, dict):
            return _fail(f"{ONTOLOGY_BIN} printed no JSON object")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    ents = graph.get("entities") if isinstance(graph.get("entities"), list) else []
    rels = graph.get("relations") if isinstance(graph.get("relations"), list) else []
    try:
        json_path = write_exclusive(path, json.dumps(graph, ensure_ascii=False, indent=2))
    except OSError as e:
        return _fail(f"result not saved: {e}")
    return {"ok": True, "type": kind, "entities": len(ents), "relations": len(rels),
            "json_path": json_path, "card": card(os.path.basename(path), ents, rels)}


def write_exclusive(path: str, text: str) -> str:
    """<path>.ontology.json, else <path>.ontology-<n>.json (n = 1..99): created exclusively
    (O_CREAT|O_EXCL|O_NOFOLLOW), an existing file or symlink is never overwritten or followed.
    OSError when all names are taken."""
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    for n in range(RESULT_TRIES):
        target = f"{path}.ontology.json" if n == 0 else f"{path}.ontology-{n}.json"
        try:
            fd = os.open(target, flags, 0o600)
        except FileExistsError:
            continue
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        return target
    raise OSError(f"{path}.ontology.json and -1..-{RESULT_TRIES - 1} exist, nothing overwritten")


# --------------------------------------------------------------------------- #
# the card (rule 8: foreign content = literal data in a code card)
# --------------------------------------------------------------------------- #
def _clean(v: object) -> str:
    s = "".join(ch if ch.isprintable() else " " for ch in str(v if v is not None else ""))
    s = " ".join(s.split())
    return s if len(s) <= NAME_MAX else s[:NAME_MAX - 1] + "…"


def _ent_line(e: object) -> str:
    if not isinstance(e, dict):
        return "- ?"
    props = e.get("properties") if isinstance(e.get("properties"), dict) else {}
    name = props.get("name") or e.get("name") or e.get("id") or "?"
    return f"- {_clean(name)} ({_clean(e.get('type') or '?')})"


def _rel_line(r: object, names: dict) -> str:
    if not isinstance(r, dict):
        return "- ?"
    src = names.get(r.get("source_id"), r.get("source_id") or "?")
    dst = names.get(r.get("target_id"), r.get("target_id") or "?")
    return f"- {_clean(src)} -{_clean(r.get('type') or '?')}-> {_clean(dst)}"


def _section(head: str, lines: list[str], n: int) -> list[str]:
    out = [f"{head}: {len(lines)}"] + lines[:n]
    if len(lines) > n:
        out.append(f"+{len(lines) - n} weitere")
    return out


def card(name: str, ents: list, rels: list, n: int = LIST_N) -> dict:
    """{kind: code, title, text}: counts, the first n of each, '+M weitere' for the rest (never
    silently dropped); n shrinks until the text fits the card limit."""
    names = {}
    for e in ents:
        if isinstance(e, dict):
            props = e.get("properties") if isinstance(e.get("properties"), dict) else {}
            names[e.get("id")] = props.get("name") or e.get("name") or e.get("id")
    el = [_ent_line(e) for e in ents]
    rl = [_rel_line(r, names) for r in rels]
    while True:
        text = "\n".join(_section("Entitäten", el, n) + [""] + _section("Relationen", rl, n))
        if len(text) <= CARD_TEXT_MAX or n == 0:
            break
        n -= 1
    title = _clean(f"Ontologie: {name}")[:TITLE_MAX]
    return {"kind": "code", "title": title, "text": text[:CARD_TEXT_MAX]}
