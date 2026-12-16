"""Drive the real Novex harness by hand, one principle at a time (see the README's guided build).

Run it from a checkout:  uv run --frozen python examples/first_principles.py

No API key, service or network is needed: a scripted model stands in for the language model, and everything
lives in throwaway folders, so your own ~/.novex is never touched.
"""
import json
import os
import tempfile
from pathlib import Path
from uuid import uuid4

# Use a throwaway Novex home before anything reads settings from it.
os.environ["NOVEX_HOME"] = tempfile.mkdtemp(prefix="novex-home-")

from voice_agent.bootstrap import build_harness  # noqa: E402
from voice_agent.domain import Conflict  # noqa: E402


class ScriptedModel:
    """Step 1. A model is anything with respond(messages, tools): it returns text, or tool calls to make.

    This one proposes the given calls in order, then answers. Novex's real providers have the same shape."""

    def __init__(self, *calls):
        self.calls = list(calls)

    def respond(self, messages, tools, on_text=None):
        if not self.calls:
            return {"content": "Finished."}
        name, arguments = self.calls.pop(0)
        return {"tool_calls": [{"id": uuid4().hex, "type": "function",
                                "function": {"name": name, "arguments": json.dumps(arguments)}}]}


def title(text):
    print(f"\n== {text} " + "=" * max(0, 60 - len(text)))


def show_journal(harness, sid, after=0):
    for event in harness.events("local", sid, after):
        state = event["state"]
        print(f"  seq {event['sequence']:>2}  {event['kind']:<20} status={state['status']:<18} "
              f"revision={state['revision']}")


def main():
    work = Path(tempfile.mkdtemp(prefix="novex-walk-"))
    project = work / "project"
    project.mkdir()
    (project / "app.py").write_text("value = 'old'\n")
    profile = work / "profile.json"
    profile.write_text(json.dumps({
        "chat_file_browsing": True,     # repo__ls and repo__read on the shared folder
        "chat_file_editing": True,      # repo__edit, repo__write and repo__shell, each approved by a person
        "permissions": {"deny": ["repo__shell(git push*)"]},
    }))

    title("Step 2: build the harness and share a folder")
    harness = build_harness(work / "data", profile)
    harness.model = ScriptedModel(("repo__read", {"path": "app.py"}))
    sid = harness.start("local", "UTC", uuid4().hex)["id"]
    state = harness.share_repository("local", sid, str(project), 0, uuid4().hex)
    print("  session", sid[:8], "| status", state["status"], "| revision", state["revision"])
    for tool in sorted(harness.tools("local", sid), key=lambda t: t["name"]):
        print(f"  tool {tool['name']:<20} policy={tool['policy']:<8} boundary={tool['boundary']}")

    title("Step 3: one turn, one step at a time")
    key = uuid4().hex
    harness.turn("local", sid, "What is in app.py?", harness.get("local", sid)["revision"], key)
    while harness.dispatch_one():
        state = harness.get("local", sid)
        print(f"  step -> {state['status']:<10} sequence {state['sequence']}  revision {state['revision']}")
    print("  answer:", harness.get("local", sid)["history"][-1]["content"])

    title("Step 4: the journal holds every snapshot")
    show_journal(harness, sid)

    title("Step 5: a retried command is answered from its receipt")
    before = len(harness.events("local", sid, 0))
    again = harness.turn("local", sid, "What is in app.py?", 1, key)
    print("  same command_id, same request -> saved answer, status", again["status"],
          "| new journal rows:", len(harness.events("local", sid, 0)) - before)
    try:
        harness.turn("local", sid, "Something else", 1, key)
    except Conflict as exc:
        print("  same command_id, different request ->", exc)

    title("Step 6: an edit waits for a person, at a revision")
    harness.model = ScriptedModel(("repo__edit", {"path": "app.py", "old_text": "old", "new_text": "new"}))
    harness.turn("local", sid, "Change the value to new", harness.get("local", sid)["revision"], uuid4().hex)
    harness.dispatch_one()
    state = harness.get("local", sid)
    print("  status", state["status"], "| tool", state["pending"]["tool"], "| revision", state["revision"])
    try:
        harness.decide("local", sid, "approve", state["revision"] - 1, uuid4().hex)
    except Conflict as exc:
        print("  approve an older revision ->", exc)
    mark = state["sequence"]
    harness.decide("local", sid, "approve", state["revision"], uuid4().hex)
    while harness.dispatch_one():
        pass
    show_journal(harness, sid, mark - 1)
    print("  app.py now holds:", (project / "app.py").read_text().strip())

    title("Step 7: a deny rule refuses a call in every mode")
    harness.model = ScriptedModel(("repo__shell", {"command": "git push origin main"}))
    harness.turn("local", sid, "Push it", harness.get("local", sid)["revision"], uuid4().hex)
    harness.dispatch_one()
    result = json.loads(harness.get("local", sid)["history"][-1]["content"])
    print("  blocked_by:", result.get("blocked_by"))
    while harness.dispatch_one():
        pass
    print("  final status:", harness.get("local", sid)["status"])


if __name__ == "__main__":
    main()
