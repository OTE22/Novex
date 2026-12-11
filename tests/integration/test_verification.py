"""repo__verify checks a disposable copy of the shared folder in an isolated container; the user's files never change."""
import json
import os
import shutil
import subprocess

import pytest

from voice_agent.bootstrap import build_harness
from voice_agent.config import AgentConfig, VerifyConfig
from voice_agent.infrastructure.verification import (DockerVerifier, VerifyRefused, apply_changes, copy_project)


def project(tmp_path):
    root = tmp_path / "project"
    (root / "src").mkdir(parents=True)
    (root / "src" / "app.py").write_text("def add(a, b):\n    return a - b\n")
    (root / "test_app.py").write_text("from src.app import add\n\ndef test_add():\n    assert add(2, 2) == 4\n")
    (root / ".env").write_text("SECRET_TOKEN=do-not-copy\n")
    (root / ".env.example").write_text("SECRET_TOKEN=\n")
    (root / "server.pem").write_text("key")
    for folder in (".git", "node_modules", ".venv", ".voice-agent", "__pycache__"):
        (root / folder).mkdir()
        (root / folder / "big.bin").write_bytes(b"x")
    return root


def test_the_copy_leaves_out_credentials_caches_and_service_data(tmp_path):
    root = project(tmp_path)
    copy = tmp_path / "copy"
    files, _ = copy_project(root, copy, ["*.log"])
    names = {p.relative_to(copy).as_posix() for p in copy.rglob("*") if p.is_file()}
    assert names == {"src/app.py", "test_app.py", ".env.example"} and files == 3
    assert apply_changes(copy, [{"path": "src/app.py", "old_text": "a - b", "new_text": "a + b"}],
                         [{"path": "notes/new.txt", "text": "hello"}]) == 2
    assert "a + b" in (copy / "src/app.py").read_text() and (copy / "notes/new.txt").read_text() == "hello"
    assert "a - b" in (root / "src/app.py").read_text()
    for bad in ("../escape.py", "/etc/passwd", "C:/x.py", "a/../../b"):
        with pytest.raises(VerifyRefused):
            apply_changes(copy, files=[{"path": bad, "text": ""}])
    with pytest.raises(VerifyRefused):
        apply_changes(copy, [{"path": "src/app.py", "old_text": "missing", "new_text": ""}])


def test_configuration_is_strict():
    with pytest.raises(ValueError):
        AgentConfig.model_validate({"verify": {"image": "python:3.12-slim", "commands": {"test": "pytest"}}})
    for bad in ({"commands": {}}, {"commands": {"Bad Name": "x"}}, {"commands": {"t": "x"}, "setup_files": ["../uv.lock"]},
                {"commands": {"t": "x"}, "setup": ["a\nb"]}, {"commands": {"t": "x"}, "image": "Python:latest"}):
        with pytest.raises(ValueError):
            VerifyConfig.model_validate({"image": "python:3.12-slim", **bad})


def test_without_docker_nothing_runs_on_the_host(tmp_path):
    verifier = DockerVerifier(VerifyConfig(image="python:3.12-slim", commands={"test": "pytest"}), tmp_path / "v",
                              docker="novex-no-such-docker")
    with pytest.raises(VerifyRefused, match="Docker is not running"):
        verifier.run(project(tmp_path), {"check": "test"})
    with pytest.raises(VerifyRefused, match="either check or command"):
        verifier.run(tmp_path, {"check": "test", "command": "ls"})
    with pytest.raises(VerifyRefused, match="configured checks"):
        verifier.run(tmp_path, {"check": "deploy"})


def test_the_image_is_rebuilt_only_when_its_inputs_change(tmp_path):
    root = project(tmp_path)
    (root / "requirements.txt").write_text("pytest==8.3.0\n")
    config = VerifyConfig(image="python:3.12-slim", setup=["pip install -r requirements.txt"],
                          setup_files=["requirements.txt"], commands={"test": "pytest"})
    verifier = DockerVerifier(config, tmp_path / "v")
    first = verifier.image_tag(root)[0]
    assert first.startswith("novex-verify:") and verifier.image_tag(root)[0] == first
    (root / "src/app.py").write_text("changed")
    assert verifier.image_tag(root)[0] == first
    (root / "requirements.txt").write_text("pytest==8.4.0\n")
    assert verifier.image_tag(root)[0] != first
    plain = DockerVerifier(VerifyConfig(image="python:3.12-slim", commands={"t": "x"}), tmp_path / "v")
    assert plain.image_tag(root)[0] == "python:3.12-slim"


def test_the_tool_is_offered_only_for_shared_folders_and_is_read_only(tmp_path):
    root = project(tmp_path)
    config = tmp_path / "profile.json"
    config.write_text(json.dumps({"chat_file_browsing": True, "chat_file_editing": True,
                                  "verify": {"image": "python:3.12-slim", "commands": {"test": "pytest -q"}}}))
    h = build_harness(tmp_path / "data", config)
    sid = h.start("local", "UTC", "s")["id"]
    h.share_repository("local", sid, str(root), 0, "share")
    tools = {t["name"]: t for t in h.tools("local", sid)}
    assert tools["repo__verify"]["policy"] == "read"
    assert tools["repo__verify"]["schema"]["properties"]["check"]["enum"] == ["test"]
    single = h.start("local", "UTC", "s2")["id"]
    h.share_repository("local", single, str(root / "test_app.py"), 0, "share2")
    assert "repo__verify" not in {t["name"] for t in h.tools("local", single)}


def docker_ready():
    if os.environ.get("HARNESS_TEST_DOCKER") != "1" or not shutil.which("docker"):
        return False
    return subprocess.run(["docker", "image", "inspect", "python:3.12-slim"], capture_output=True).returncode == 0


@pytest.mark.skipif(not docker_ready(), reason="requires Docker and a local python:3.12-slim image (HARNESS_TEST_DOCKER=1)")
def test_checks_run_isolated_in_a_real_container(tmp_path):
    root = project(tmp_path)
    config = VerifyConfig(image="python:3.12-slim", timeout_seconds=20, memory_mb=256, cpus=1, commands={
        "test": "python -c \"from src.app import add; assert add(2, 2) == 4, 'add is wrong'\"",
        "probe": "ls -a; test ! -e .env && test ! -e server.pem && test -e .env.example && echo CLEAN"})
    verifier = DockerVerifier(config, tmp_path / "scratch")
    failing = verifier.run(root, {"check": "test"})
    assert failing["passed"] is False and "add is wrong" in failing["output"] and failing["sandbox"]["network"] == "off"
    fixed = verifier.run(root, {"check": "test", "edits": [{"path": "src/app.py", "old_text": "a - b", "new_text": "a + b"}]})
    assert fixed["passed"] is True and fixed["sandbox"]["candidate_changes"] == 1
    assert "a - b" in (root / "src/app.py").read_text()
    assert "CLEAN" in verifier.run(root, {"check": "probe"})["output"]
    # The network is off, the mounted copy is read-only, and writes stay inside the container.
    offline = verifier.run(root, {"command": "python -c \"import socket; socket.create_connection(('1.1.1.1', 53), 3)\""})
    assert offline["passed"] is False
    assert verifier.run(root, {"command": "touch /src/x"})["passed"] is False
    assert verifier.run(root, {"command": "rm -rf /work/src && echo gone"})["passed"] is True
    assert (root / "src/app.py").exists() and not list((tmp_path / "scratch").glob("run-*"))
    slow = verifier.run(root, {"command": "sleep 120"})
    assert slow["timed_out"] is True and slow["passed"] is False
    names = subprocess.run(["docker", "ps", "-a", "--filter", "label=novex.verify=1", "--format", "{{.Names}}"],
                           capture_output=True, text=True).stdout
    assert "novex-verify-" not in names
