import json
import os
import subprocess
import sys
from time import monotonic

from tests.conftest import serve
from voice_agent.bootstrap import build_harness
from voice_agent.presentation.api import create_app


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
