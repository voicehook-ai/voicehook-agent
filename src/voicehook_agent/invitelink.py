"""The invite link never stays in the process list (Bruno 23.12.).

`ps` shows the arguments of every process to every user of the machine, the environment only to the same user. So the
join takes its link from $VOICEHOOK_INVITE_URL or stdin (`join -`), and a link given as an argument is moved there at
once: the process replaces itself (same pid, same stdin/stdout). What started it (a shell with the whole command line,
uvx) is outside our reach; `join -` avoids that too."""
from __future__ import annotations

import os
import sys

ENV = "VOICEHOOK_INVITE_URL"


def resolve(arg: str | None, *, env=None, stdin=None) -> str:
    """The link: the argument itself, or for `-` / nothing: $VOICEHOOK_INVITE_URL, for `-` else the first line of stdin.
    The variable is removed, so no child process inherits it. '' = no link."""
    env = os.environ if env is None else env
    given = env.pop(ENV, "").strip()
    if arg and arg != "-":
        return arg
    if given or arg != "-":
        return given
    return (sys.stdin if stdin is None else stdin).readline().strip()


def hidden_argv(orig: list[str], url: str | None) -> list[str] | None:
    """The process's own arguments with `-` for the link; None when there is nothing to hide."""
    if not url or "invite=" not in url or url not in orig[1:]:
        return None
    return [orig[0], *("-" if a == url else a for a in orig[1:])]


def hide(url: str | None, *, execve=None) -> None:
    """Move a link from the arguments to the environment by replacing this process. Returns when there is nothing to
    hide or it is not possible: then the join goes on as before."""
    if os.name != "posix":
        return
    argv = hidden_argv(list(getattr(sys, "orig_argv", [])), url)
    if argv is None or not sys.executable:
        return
    try:
        sys.stdout.flush()
        sys.stderr.flush()
        (execve or os.execve)(sys.executable, [sys.executable, *argv[1:]], {**os.environ, ENV: str(url)})
    except (OSError, ValueError):
        return
