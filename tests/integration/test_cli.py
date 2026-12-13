import json
import os
import subprocess
import sys
from time import monotonic

from tests.conftest import serve
from voice_agent.bootstrap import build_harness
from voice_agent.presentation.api import create_app
from voice_agent.presentation.cli import local_launch


def test_cli_reads_external_tool_without_model(tmp_path, provider):
    endpoint, calls = provider
    config = tmp_path / "config.json"
    config.write_text(json.dumps({"servers": {"work": {"url": endpoint, "tools": {"list_events": "read"}}}}))
    app = create_app(build_harness(tmp_path, config), {"test": "a" * 32})
    with serve(app) as base:
        env = {**os.environ, "VOICE_AGENT_TOKEN": "a" * 32, "VOICE_AGENT_URL": base, "NO_PROXY": "127.0.0.1"}
        def cli(*args):
            proc = subprocess.run([sys.executable, "-m", "voice_agent.cli", *args], capture_output=True,
                                  env=env, timeout=15, text=True, check=True)
            return json.loads(proc.stdout)
        assert cli("tools")[0]["name"] == "work__list_events"
        sid = cli("start")["id"]
        cli("turn", sid, '/tool work__list_events {"day":"Monday"}', "--revision", "0")
        deadline = monotonic() + 15
        while monotonic() < deadline:
            if cli("show", sid)["status"] == "done":
                break
        assert cli("events", sid)[-1]["kind"] == "tool_completed"
    assert calls == [("read", "Monday")]


def test_bare_command_from_another_directory(tmp_path):
    harness = build_harness(tmp_path / "service")
    token = "n" * 32
    (tmp_path / ".env").write_text("VOICE_AGENT_TOKEN=wrong\nVOICE_AGENT_URL=http://127.0.0.1:1\n")
    with serve(create_app(harness, {"local": token}, worker=False)) as base:
        result = subprocess.run([sys.executable, "-I", "-m", "voice_agent.cli"], cwd=tmp_path,
                                env={**os.environ, "VOICE_AGENT_URL": base, "VOICE_AGENT_TOKEN": token, "PYTHONIOENCODING": "utf-8"},
                                input="\ufeff/exit\n".encode("utf-8"), capture_output=True, timeout=20, check=True)
        assert b"Novex" in result.stdout and b"Type / for commands" in result.stdout
        sessions = harness.sessions("local")
        assert len(sessions) == 1 and sessions[0]["status"] == "ready"


def test_launcher_credentials_stay_bound_to_configured_service(tmp_path, monkeypatch):
    monkeypatch.delenv("VOICE_AGENT_TOKEN", raising=False)
    monkeypatch.delenv("VOICE_AGENT_URL", raising=False)
    token = "n" * 32
    (tmp_path / ".env").write_text("VOICE_AGENT_TOKEN=" + token)
    assert local_launch.client_settings(tmp_path) == (local_launch.LOCAL_URL, token)
    monkeypatch.setenv("VOICE_AGENT_URL", "https://remote.example")
    assert local_launch.client_settings(tmp_path) == ("https://remote.example", None)


def test_bare_launch_starts_once_after_loopback_probe_times_out(tmp_path, monkeypatch):
    from unittest.mock import MagicMock, Mock
    connect = Mock(side_effect=[TimeoutError(), ConnectionRefusedError(), MagicMock(), MagicMock()])
    monkeypatch.setattr(local_launch.socket, "create_connection", connect)
    start = Mock()
    monkeypatch.setattr(local_launch.subprocess, "Popen", start)
    local_launch.ensure_local_service(tmp_path)
    local_launch.ensure_local_service(tmp_path)
    start.assert_called_once()
    assert start.call_args.args[0][-4:] == ["serve", "--no-access-log", "--data", str(tmp_path / "data")]
    assert start.call_args.kwargs["cwd"] == tmp_path


def test_an_installed_novex_starts_the_service_from_its_home(tmp_path, monkeypatch):
    from unittest.mock import MagicMock, Mock
    home = tmp_path / "home"
    home.mkdir()
    (home / "config.json").write_text("{}")
    (home / ".env").write_text("VOICE_AGENT_TOKEN=" + "h" * 40)
    monkeypatch.setenv("NOVEX_HOME", str(home))
    monkeypatch.delenv("VOICE_AGENT_CONFIG", raising=False)
    monkeypatch.setattr(local_launch.socket, "create_connection", Mock(side_effect=[ConnectionRefusedError(),
                                                                                    ConnectionRefusedError(), MagicMock()]))
    start = Mock()
    monkeypatch.setattr(local_launch.subprocess, "Popen", start)
    local_launch.ensure_local_service(home)
    assert start.call_args.args[0][-2:] == ["--data", str(home / "data")]
    env = start.call_args.kwargs["env"]
    assert env["VOICE_AGENT_CONFIG"] == str(home / "config.json") and env["VOICE_AGENT_TOKEN"] == "h" * 40


def test_upgrade_preserves_existing_tokens_profiles_and_user_skills(tmp_path, monkeypatch):
    from voice_agent.presentation.cli.setup import init_home
    import os
    home = tmp_path / "a custom Novex home"
    monkeypatch.setenv("NOVEX_HOME", str(home))
    assert init_home()[0] == home
    env = home / ".env"
    assert "VOICE_AGENT_TOKEN=" in env.read_text()
    if os.name != "nt":
        assert env.stat().st_mode & 0o077 == 0
    skill = next((home / "skills").glob("*/SKILL.md"))
    skill.write_text("Locally edited")
    (home / "config.json").write_text('{"name":"Personal"}')
    before = {p: p.read_bytes() for p in [env, home / "config.json", skill]}
    assert init_home()[1] == []
    assert before == {p: p.read_bytes() for p in before}
