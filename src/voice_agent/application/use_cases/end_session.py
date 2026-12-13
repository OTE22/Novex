"""Close a session while preserving its audit trail and outstanding outcome evidence."""
from voice_agent.application.helper_tasks import cancel_helpers
from voice_agent.application.ports.message_bus import MessageBus
from voice_agent.application.harness.permission_gate import check_revision
from voice_agent.domain import Conflict


def end_session(store: MessageBus, owner, sid, revision, key):
    def apply(state):
        check_revision(state, revision)
        if state["status"] == "uncertain":
            raise Conflict("Reconcile the external outcome before closing this session.")
        cancel_helpers(state)
        state.pop("fragment", None)
        state.pop("tool_batch", None)
        state.update(status="ended", revision=revision + 1, pending=None, streamed=False, message="Session ended.")
        return state, "session_ended"
    return store.command(owner, sid, key, ["end", sid, revision], apply)
