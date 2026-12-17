"""0.40.0 kontoactivity.py: tool lines without a call reach the account (POST /api/cli/activity),
throttled per session, scrubbed, sent by a detached child, never with a join or bridge session."""
import json

from voicehook_agent import activity as vact
from voicehook_agent import kontoactivity as K

EV = {"session_id": "s-1", "cwd": "/tmp", "tool_name": "Bash", "tool_use_id": "t1",
      "tool_input": {"command": "pytest -q /home/x/secret.py", "description": "Tests laufen lassen"}}


def _device(tmp_path, monkeypatch, ordner=None):
    monkeypatch.setenv("VOICEHOOK_KONTO_ACTIVITY", "1")
    K.save_config(True, ordner)
    monkeypatch.delenv("VOICEHOOK_AGENT_KEY", raising=False)
    vact._private_dir(vact.state_root())
    p = vact.state_root() / "device.json"
    p.write_text(json.dumps({"device_token": "vhdv_test", "base": "https://voicehook.ai"}))
    p.chmod(0o600)


def test_off_by_default_in_tests_and_without_credential(monkeypatch):
    sent = []
    assert K.send("Tests laufen lassen", "s-1", 100.0, spawn=sent.append) is False
    monkeypatch.setenv("VOICEHOOK_KONTO_ACTIVITY", "1")
    monkeypatch.delenv("VOICEHOOK_AGENT_KEY", raising=False)
    assert K.send("Tests laufen lassen", "s-1", 100.0, spawn=sent.append) is False   # no device, no key
    assert sent == []


def test_throttled_per_session(tmp_path, monkeypatch):
    _device(tmp_path, monkeypatch)
    sent = []
    assert K.send("Tests laufen lassen", "s-1", 100.0, spawn=sent.append)
    assert not K.send("Edit: relay.py", "s-1", 130.0, spawn=sent.append)       # same minute
    assert K.send("Edit: relay.py", "s-2", 130.0, spawn=sent.append)           # other session
    assert K.send("Edit: relay.py", "s-1", 161.0, spawn=sent.append)
    assert [p["text"] for p in sent] == ["Tests laufen lassen", "Edit: relay.py", "Edit: relay.py"]


def test_hook_without_join_sends_description_only(tmp_path, monkeypatch):
    _device(tmp_path, monkeypatch)
    sent = []
    monkeypatch.setattr(K, "_spawn", sent.append)
    vact.pre_tool_use(json.dumps(EV), now=100.0)
    assert len(sent) == 1 and sent[0]["text"] == "Tests laufen lassen"
    assert "secret.py" not in json.dumps(sent) and "pytest" not in json.dumps(sent)


def test_child_posts_with_device_token(tmp_path, monkeypatch):
    _device(tmp_path, monkeypatch)
    seen = {}

    class R:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def fake(req, timeout):
        seen.update(url=req.full_url, auth=req.get_header("Authorization"), body=req.data,
                    agent=req.get_header("X-vh-agent"), timeout=timeout)
        return R()
    assert K.post({"text": "Tests laufen lassen", "agent": "ravi"}, http=fake) == 200
    assert seen["url"] == "https://voicehook.ai/api/cli/activity" and seen["auth"] == "Bearer vhdv_test"
    assert json.loads(seen["body"]) == {"text": "Tests laufen lassen"} and seen["agent"] == "ravi"


def test_default_off_without_opt_in(tmp_path, monkeypatch):
    _device(tmp_path, monkeypatch)
    K.save_config(False)
    sent = []
    assert K.send("Tests laufen lassen", "s-1", 100.0, spawn=sent.append) is False and sent == []
    assert K.config_main(["on"]) == 0 and K.load_config()["on"] is True


def test_folder_limit(tmp_path, monkeypatch):
    vh = tmp_path / "voicehook-v4"
    (vh / "web").mkdir(parents=True)
    kunde = tmp_path / "salesengine"
    kunde.mkdir()
    _device(tmp_path, monkeypatch, ordner=[str(vh)])
    sent = []
    assert not K.send("Kundenarbeit", "s-1", 100.0, spawn=sent.append, cwd=str(kunde))
    assert not K.send("ohne Ordner", "s-2", 100.0, spawn=sent.append, cwd=None)
    assert K.send("Tests laufen lassen", "s-3", 100.0, spawn=sent.append, cwd=str(vh / "web"))
    assert [p["text"] for p in sent] == ["Tests laufen lassen"]


def test_client_scrub_like_server():
    assert "megacad" not in K.scrub("Read /home/oliver/kunden/megacad/notes.md")
    assert K.scrub("Edit ~/org/x/y") == "Edit [pfad]"
    assert K.scrub("Mail an max@firma.de, ruf +49 170 1234567") == "Mail an [mail], ruf [tel]"
    assert K.scrub("https://x.de/a?token=abc") == "[url]"
    assert K.scrub("PR #1306 um 16:00") == "PR #1306 um 16:00"
