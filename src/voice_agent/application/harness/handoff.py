"""/reset: start the model on a fresh context that holds only a handoff note.

Compaction keeps a summary *and* excerpts of what came before, and the model still sees the recent exchanges.
On long tasks Anthropic found that is not always enough: the model loses coherence as the context fills, and a
clean context with a written handoff works better. ``/reset`` therefore writes a handoff note (the goal, the
files this session changed, the last check and its result, plus a model-written summary of progress and next
steps when a model is available) and moves the context start past everything else. Nothing is deleted: the
journal, the transcript and /rewind keep the full history, and the note is also written to the session's
memory file (``sessions/<id>.md``) so a person or another session can pick the work up."""
import json

from voice_agent.application.harness.permission_gate import check_revision
from voice_agent.domain import Conflict

COMMAND = "/reset"
EDITS = {"repo__edit", "repo__write", "worker__edit", "worker__write"}
BUSY = {"queued", "approved", "executing"}


def changed_files(history):
    """Paths this session's edit and write calls touched, in first-touched order."""
    paths = []
    for message in history:
        for call in message.get("tool_calls") or []:
            function = call.get("function") or {}
            if function.get("name") in EDITS:
                try:
                    path = json.loads(function.get("arguments") or "{}").get("path")
                except ValueError:
                    path = None
                if isinstance(path, str) and path not in paths:
                    paths.append(path)
    return paths


def facts(state):
    """The deterministic part of the handoff note."""
    lines = ["Handoff note (the context was reset; earlier messages are no longer shown)."]
    if state.get("goal"):
        lines.append(f"Goal: {state['goal']}")
    files = changed_files(state.get("history", []))
    if files:
        lines.append("Files changed in this session: " + ", ".join(files[:40]) + (" ..." if len(files) > 40 else ""))
    check = state.get("last_verification")
    if check:
        lines.append(f"Last check: {check.get('check')} {'passed' if check.get('passed') else 'failed'}.")
    requests = [m.get("content") for m in state.get("history", []) if m.get("role") == "user"
                and isinstance(m.get("content"), str) and not m["content"].startswith("/")]
    if requests:
        lines.append("Most recent request: " + requests[-1][:500])
    return "\n".join(lines)


def reset(harness, owner, sid, revision, key):
    """Write the handoff note and start the context after it; idempotent per command key."""
    note = None
    if not harness.store.received(owner, key):
        snapshot = harness.get(owner, sid)
        if snapshot["revision"] == revision and snapshot["status"] not in BUSY:
            note = harness._summarize(owner, snapshot, keep_current=False)

    def apply(state):
        check_revision(state, revision)
        if state["status"] in BUSY:
            raise Conflict("An agent step is running. Retry /reset after it finishes.")
        harness._record_summary(state, note)
        summary = facts(state) + ("\n\nProgress summary:\n" + note["summary"] if note and note.get("summary") else "")
        end = len(state["history"])
        previous = state.get("compaction") or {}
        state["compaction"] = {"through": end, "excerpts": [], "summary": summary, "summary_through": end,
                               "count": previous.get("count", 0) + 1, "reset": True}
        state["context_start"] = end
        state["message"] = "Context reset. Novex continues from the handoff note."
        harness._estimate_context(state)
        return state, "context_reset"

    state = harness.store.command(owner, sid, key, ["reset", sid, revision], apply)
    harness._write_memory(state)
    return state
