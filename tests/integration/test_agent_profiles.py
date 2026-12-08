"""Exercise two agent configurations and run the same profile through evaluation."""
from contextlib import ExitStack
import json
import sys

from fastapi import FastAPI, HTTPException

from tests.conftest import serve
from voice_agent.bootstrap import build_harness
from voice_agent.evaluation import main as evaluate


def test_profiles_share_execution_and_keep_separate_state(tmp_path, provider, monkeypatch):
    endpoint, _ = provider
    model = FastAPI()
    requests = []

    @model.post("/complete")
    def complete(body: dict):
        requests.append(body)
        if body["model"] == "unavailable":
            raise HTTPException(503)
        return {"choices": [{"message": {"content": body["model"]}}]}

    with ExitStack() as stack:
        url = stack.enter_context(serve(model)) + "/complete"
        for name in ("scheduler", "writer"):
            root = tmp_path / name
            skill = root / "skills" / name / "SKILL.md"
            skill.parent.mkdir(parents=True)
            skill.write_text(f"Follow the {name} workflow.", encoding="utf-8")
            config = {"model": {"url": url, "model": name}, "skills_dir": "skills"}
            if name == "scheduler":
                config.update(name="Desk Agent", model={"url": url, "model": "unavailable"}, fallbacks=[config["model"]],
                              delegation=True, servers={"work": {"url": endpoint, "tools": {"list_events": "read"}}})
            path = root / "agent.json"
            path.write_text(json.dumps(config), encoding="utf-8-sig")
            harness = build_harness(root, path)
            stack.callback(harness.store.close)
            session = harness.start("local", "UTC", "start")
            harness.turn("local", session["id"], "Introduce yourself.", 0, "turn")
            assert harness.dispatch_one()
            assert harness.get("local", session["id"])["message"] == name
            assert harness.list_skills() == [name]
            if name == "scheduler":
                scheduler = harness
                scheduler_session = session["id"]

        assert [row["id"] for row in scheduler.sessions("local")] == [scheduler_session]
        assert scheduler_session != session["id"]
        assert [row["id"] for row in harness.sessions("local")] == [session["id"]]

        dataset = tmp_path / "cases.json"
        dataset.write_text(json.dumps([{"id": "profile", "prompt": "Introduce yourself.", "tools": [],
                                        "contains": ["scheduler"]}]), encoding="utf-8")
        # A service process may already have its database URL in the environment.
        monkeypatch.setenv("VOICE_AGENT_DATABASE_URL", str(scheduler.store.path))
        monkeypatch.setattr(sys, "argv", ["evaluation", str(dataset), "--config",
                                           str(tmp_path / "scheduler" / "agent.json")])
        assert evaluate() == 0
        assert scheduler.sessions("evaluation") == []

    assert [body["model"] for body in requests] == ["unavailable", "scheduler", "writer", "unavailable", "scheduler"]
    for body in requests:
        writer = body["model"] == "writer"
        prompt = body["messages"][0]["content"]
        assert prompt.startswith("Your name is Novex." if writer else "Your name is Desk Agent.")
        assert ("Follow the writer workflow." in prompt) == writer
        assert ("Follow the scheduler workflow." in prompt) == (not writer)
        names = {item["function"]["name"] for item in body.get("tools", [])}
        assert names == (set() if writer else {"delegate_research", "work__list_events"})
