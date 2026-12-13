"""Check revision and external effect state within the command transaction."""
from voice_agent.domain import Conflict


def check_revision(state, revision, *, reconcile=False):
    if state.get("archived"):
        raise Conflict("Unarchive this session first.")
    if state["revision"] != revision:
        raise Conflict("Session changed. Review the current revision.")
    if state["status"] == "uncertain" and not reconcile:
        raise Conflict("Verify the external outcome and use /reconcile before continuing.")
    if state["status"] == "ended":
        raise Conflict("Session has ended.")
    if state["status"] == "executing" and state["pending"]["policy"] == "confirm":
        raise Conflict("External action in flight. Wait for its outcome.")
