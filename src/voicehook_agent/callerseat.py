"""Caller seat of a create_call room, CLI side (server voicehook-v4 #1111, card J8rCaBl0).

An agent that created a call with `create_call` and joins it over the CLI WITHOUT an agent key used to
be a guest: Delta never handed it the person's requests. The server now gives the one "caller agent"
seat of such a room to a join that (a) presents the agent invite of exactly this room and (b) lets the
SERVER pick the identity. So the CLI asks once without `identity`, takes the identity from the answer
and remembers it per room. A restart joins with the remembered identity and the same invite; the
server gives the seat back only to exactly that identity, only while it is not in the room, and only
with the invite. The identity alone is worth nothing, so the file holds no secret; it is still private
(directory 0700, file 0600) like every other state file of the CLI.

File: <state root>/caller/<sha256(api_base + "\\n" + slug)[:24]>.json  ->  {"v": 1, "identity": "..."}.
Neither the invite nor a key nor the room name is ever written.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path

from . import activity as vact

DIR_NAME = "caller"
IDENT_RX = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


def path(api_base: str, slug: str) -> Path:
    key = hashlib.sha256(f"{api_base.rstrip('/')}\n{slug}".encode()).hexdigest()[:24]
    return vact.state_root() / DIR_NAME / f"{key}.json"


def load(api_base: str, slug: str) -> str | None:
    """The identity the server gave us for this room, or None (no file, unreadable, a symlink, not ours
    to trust: wrong shape). Never raises."""
    p = path(api_base, slug)
    try:
        fd = os.open(p, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    except OSError:
        return None
    try:
        with os.fdopen(fd, "r", encoding="utf-8") as f:
            d = json.loads(f.read(4096))
    except (OSError, ValueError):
        return None
    ident = d.get("identity") if isinstance(d, dict) else None
    return ident if isinstance(ident, str) and IDENT_RX.fullmatch(ident) else None


def save(api_base: str, slug: str, identity: str) -> bool:
    """Remember the server-picked identity of this room. False (and nothing written) for an identity
    that does not look like one, or when the state directory cannot be written. Never raises."""
    if not isinstance(identity, str) or not IDENT_RX.fullmatch(identity):
        return False
    p = path(api_base, slug)
    try:
        vact._private_dir(vact.state_root())
        vact._private_dir(p.parent)
        vact._write_private(p, json.dumps({"v": 1, "identity": identity}))
    except OSError:
        return False
    return True


def applies(*, explicit_identity: bool, invite: str | None, agent_key: str | None, transport: str) -> bool:
    """Ask the server for the identity? Only when nothing else decides who we are: no --identity, a real
    invite, no agent key (with a key the agent is the owner's own agent, or the server says why not), and
    not a forced bridge transport (the bridge join picks the identity server-side anyway)."""
    return not explicit_identity and bool(invite) and not agent_key and transport != "bridge"


def state_line(tok: dict | None) -> tuple[str, dict] | None:
    """The join's one-line state from the token answer: ("caller-agent: granted", {...}) or ("guest", {...}).
    None for an old server (no fields) or an owner agent (that line exists already). A guest gets no
    reason, by design: the server does not tell one either."""
    if not isinstance(tok, dict):
        return None
    if tok.get("caller_agent") is True:
        scope = tok.get("caller_scope")
        extra = {"caller_agent": True}
        if isinstance(scope, str) and scope:
            extra["caller_scope"] = scope
        return "caller-agent: granted", extra
    if tok.get("guest") is True:
        return "guest", {"guest": True}
    return None
