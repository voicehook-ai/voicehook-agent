"""Keep every test away from the real ~/.voicehook (join pointers, bridge session) and from
the Claude Code session that runs the tests (CLAUDE_CODE_SESSION_ID marks join owners)."""
import pytest


@pytest.fixture(autouse=True)
def _private_state_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("VOICEHOOK_STATE_DIR", str(tmp_path / "vh-state"))
    monkeypatch.setenv("VOICEHOOK_MACHINE_DIR", str(tmp_path / "vh-machine"))
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    # 0.21.0: `hook install` writes the absolute hook path; tests see the bare name unless
    # they set their own (tests/test_hook_abs_path.py)
    monkeypatch.setenv("VOICEHOOK_HOOK_BIN", "voicehook-agent-hook")
    monkeypatch.delenv("CODEX_THREAD_ID", raising=False)  # 0.20.0: Codex session id too
    # 0.21.4 notify.unattended(): the runner's own Claude Code / CI env must not decide it
    for k in ("VOICEHOOK_ATTENDED", "CLAUDE_CODE_SESSION_ATTENDED", "CLAUDE_CODE_ENTRYPOINT"):
        monkeypatch.delenv(k, raising=False)
    # 0.21.4 board.py: never a detached state watcher from a test; CLAUDE_PID of the runner
    from voicehook_agent import board
    monkeypatch.setattr(board, "_ensure_watcher", lambda: None)
    monkeypatch.delenv("CLAUDE_PID", raising=False)
    # 0.21.4 join: no `ps` scan of the test runner's machine (tests/test_local_sessions.py)
    monkeypatch.setenv("VOICEHOOK_SESSIONS_HINT", "0")
    # 0.21.8: the onboarding is also the first next/listen event of a join; tests about the
    # event flow start without it (tests/test_onboarding.py turns it on)
    monkeypatch.setenv("VOICEHOOK_ONBOARDING_HINT", "0")
    # 0.32.0 watch.py: never a detached watcher (join / helper-import) from a test
    monkeypatch.setenv("VOICEHOOK_WATCH", "0")
    # 0.37.0 wissen.py: no automatic Wissen sync from a caretaker / watcher test (tests/test_wissen.py
    # turns it on with its own fake server)
    monkeypatch.setenv("VOICEHOOK_WISSEN_SYNC_MIN", "0")
    # 0.35.9: the join never installs hooks into the runner's ~/.claude from a test
    monkeypatch.setenv("VOICEHOOK_AUTO_HOOKS", "0")
    monkeypatch.delenv("VOICEHOOK_WATCH_CHILD", raising=False)
    monkeypatch.delenv("VOICEHOOK_SESSION_LABEL", raising=False)
    # 0.40.0 kontoactivity.py: no line to the real account from a test (tests/test_konto_activity.py turns it on)
    monkeypatch.setenv("VOICEHOOK_KONTO_ACTIVITY", "0")
    # device.connect opens the verify URL by itself on a Mac: a test must never open https://vh.test/device
    # in the browser of the person at the machine (Oliver 22.12.)
    import webbrowser
    monkeypatch.setattr(webbrowser, "open", lambda *a, **k: False)


@pytest.fixture(autouse=True)
def _no_runner_agent_pid(monkeypatch):
    """0.25.0 ownership (session.owned_by/split_owned) compares board.agent_pid(): the agent
    process above the caller. Under a local Claude Code the test runner has one, in CI not;
    every test starts like CI (no agent process) and sets its own (`lambda *a, **k: pid`).
    Explicit calls with a `proc` (the walk itself) still run the real function."""
    from voicehook_agent import board
    real = board.agent_pid
    monkeypatch.setattr(board, "agent_pid",
                        lambda start=None, proc=None: 0 if proc is None else real(start, proc))
