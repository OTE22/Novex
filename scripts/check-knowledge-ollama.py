"""Opt-in, loopback-only smoke test. Compiles only synthetic sources in a temporary home."""
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from voice_agent.bootstrap import build_agent
from voice_agent.config import AgentConfig


def main():
    with TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        home = root / "home"
        os.environ["NOVEX_HOME"] = str(home)
        project = root / "example"
        project.mkdir()
        for name, line in (("orchid", "Orchid gateway listens on port 4321."),
                           ("blue", "Blue gateway listens on port 7733.")):
            (project / (name + ".md")).write_text(line)
        cfg = AgentConfig(chat_file_browsing=True, workspace_folder="example", model="ollama/qwen2.5:1.5b",
                          knowledge={"workers": 1, "timeout": 240, "retries": 1})
        h = build_agent(cfg, database=root / "sessions.db", config_dir=root, knowledge_home=home)
        try:
            state = h.start("local", "UTC", uuid4().hex)
            sid = state["id"]
            h.submit("local", sid, "/knowledge ingest .", state["revision"], uuid4().hex)
            h.dispatch_one()
            state = h.get("local", sid)
            review = state["pending"]["knowledge_review"]
            assert review["provider"]["endpoint"] == "http://127.0.0.1:11434/v1/chat/completions"
            assert sorted(s["origin"] for s in review["sources"]) == ["blue.md", "orchid.md"]
            h.decide("local", sid, "approve", state["revision"], uuid4().hex)
            h.dispatch_one()
            h.knowledge.run_one()
            workspace, repo = h.knowledge.storage(state["shared_path"])
            jobs = h.knowledge.jobs.inspect(workspace)["jobs"]
            print(json.dumps(jobs))
            assert jobs[0]["status"] == "complete"
            result = h.knowledge.search(state, "Which port serves Orchid?")
            assert "4321" in result["context"]
            print("Orchid evidence returned", result["metrics"])
        finally:
            h.store.close()


if __name__ == "__main__":
    main()
