from voice_agent.application.ports.message_bus import MessageBus
from voice_agent.application.harness.permission_gate import check_revision
from voice_agent.application.use_cases.interrupt_session import cancel_task
from voice_agent.domain import Conflict


def decide_action(store: MessageBus, owner, sid, action, revision, key):
    def apply(state):
        check_revision(state, revision)
        if action == "approve" and state["status"] == "awaiting_approval":
            state.update(status="approved", message="Approved for external dispatch.")
        elif action == "cancel":
            cancel_task(state)
        else:
            raise Conflict("Decision unavailable in this state.")
        return state, state["status"]
    return store.command(owner, sid, key, [action, sid, revision], apply)
