"""One runtime home, safe legacy copies and project separation."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3

import pytest

from voice_agent.bootstrap import build_harness
from voice_agent.home import novex_home, project_home, service_environment
from voice_agent.infrastructure.home_migration import migrate_home
from voice_agent.infrastructure.workers.lease import dispatcher_lease
from voice_agent.presentation.cli.local_launch import client_settings, launch_root
from voice_agent.presentation.cli.preferences import settings
from voice_agent.presentation.cli.setup import init_home


def legacy(root):
    root.mkdir()
    (root / "config").mkdir()
    (root / "config/local.json").write_text(json.dumps({
        "workspace_folder": "..", "chat_file_browsing": True, "skills_dir": "../skills"}))
    (root / ".env").write_text("VOICE_AGENT_CONFIG=config/local.json\nVOICE_AGENT_TOKEN=" + "x" * 36 + "\n")
    data = root / ".voice-agent"
    for name in ("sessions", "provider-keys", "sandbox", "evaluations"):
        (data / name).mkdir(parents=True)
    (data / "provider-keys/fixture.key").write_bytes(b"encrypted")
    (data / "evaluations/report.json").write_text("{}")
    (data / "service.log").write_text("log")
    (data / "sessions/s.md").write_text("session markdown")
    (root / ".novex/wiki").mkdir(parents=True)
    (root / ".novex/wiki/guide.md").write_text("# Guide")
    with closing(sqlite3.connect(data / "sandbox/jobs.sqlite3")) as worker:
        worker.execute("CREATE TABLE jobs (id TEXT, result TEXT)")
    h = build_harness(data)
    sid = h.start("local", "UTC", "one")["id"]
    h.store.close()
    return sid


def test_migration_preserves_data_and_never_overwrites(tmp_path, monkeypatch):
    root = tmp_path / "old checkout"
    home = novex_home()
    sid = legacy(root)
    skill = home / "skills/mine/SKILL.md"
    skill.parent.mkdir(parents=True, exist_ok=True)
    skill.write_text("My custom skill")
    preview = migrate_home(root)
    assert not preview["applied"] and preview["conflicts"] == []
    assert not (home / "data").exists()
    with dispatcher_lease(root / ".voice-agent/harness.sqlite3"):
        with pytest.raises(RuntimeError, match="lease"):
            migrate_home(root, apply=True)
    assert not (home / ".env").exists()
    with closing(sqlite3.connect(root / ".voice-agent/harness.sqlite3")) as db:
        db.execute("PRAGMA journal_mode=wal")
        db.execute("CREATE TABLE wal_only (value TEXT)")
        db.execute("INSERT INTO wal_only VALUES ('committed')")
        db.commit()
        report = migrate_home(root, apply=True)
    assert report["applied"] and report["counts"]["data/harness.sqlite3"]["wal_only"] == 1
    assert (root / ".voice-agent/harness.sqlite3").exists()
    assert (home / "credentials/fixture.key").read_bytes() == b"encrypted"
    assert (home / "logs/service.log").is_file() and (home / "evaluations/report.json").is_file()
    assert (home / "sessions/s.md").is_file() and (home / "data/sandbox/jobs.sqlite3").is_file()
    assert (project_home(root) / "wiki/guide.md").read_text() == "# Guide"
    assert (root / ".novex/wiki/guide.md").exists()
    monkeypatch.chdir(root)
    monkeypatch.delenv("VOICE_AGENT_TOKEN", raising=False)
    monkeypatch.delenv("VOICE_AGENT_CONFIG", raising=False)
    assert launch_root() == home and client_settings(home)[1] == "x" * 36
    assert Path(service_environment(home)["VOICE_AGENT_CONFIG"]) == home / "config.json"
    profile = json.loads((home / "config.json").read_text())
    assert Path(profile["workspace_folder"]) == root and Path(profile["skills_dir"]) == root / "skills"
    restored = build_harness(home / "data", home / "config.json")
    try:
        assert restored.get("local", sid)["id"] == sid
        assert restored.start("local", "UTC", "one")["id"] == sid
        assert restored.session_dir == home / "sessions" and restored.report_dir == home / "evaluations"
    finally:
        restored.store.close()
    with pytest.raises(ValueError, match="already exist"):
        migrate_home(root, apply=True)
    assert skill.read_text() == "My custom skill"


def test_conflicting_token_and_busy_session_stop_before_install(tmp_path):
    root = tmp_path / "checkout"
    legacy(root)
    home = novex_home()
    home.mkdir(exist_ok=True)
    (home / ".env").write_text("keep me")
    assert migrate_home(root)["conflicts"] == [".env"]
    with pytest.raises(ValueError, match="already exist"):
        migrate_home(root, apply=True)
    assert (home / ".env").read_text() == "keep me" and not (home / "config.json").exists()


def test_pending_session_refuses_migration(tmp_path):
    root = tmp_path / "checkout"
    legacy(root)
    with closing(sqlite3.connect(root / ".voice-agent/harness.sqlite3")) as db:
        db.execute("UPDATE sessions SET status='awaiting_approval'")
        db.commit()
    with pytest.raises(ValueError, match="outstanding"):
        migrate_home(root, apply=True)
    assert not (novex_home() / "data/harness.sqlite3").exists()


def test_installed_and_source_clients_share_one_home(tmp_path, monkeypatch):
    monkeypatch.delenv("VOICE_AGENT_CLIENT_DATA", raising=False)
    monkeypatch.delenv("VOICE_AGENT_DATA", raising=False)
    home, _ = init_home()
    for folder in (tmp_path / "one", tmp_path / "two"):
        folder.mkdir()
        monkeypatch.chdir(folder)
        assert launch_root() == home
        assert service_environment(home)["VOICE_AGENT_DATA"] == str(home / "data")
        assert not (folder / ".novex").exists()
        settings("display", "theme", "dark")
    assert (home / "memory/terminal.sqlite3").exists()
    assert settings("display")["theme"] == "dark"
