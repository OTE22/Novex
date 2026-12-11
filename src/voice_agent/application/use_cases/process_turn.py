from voice_agent.application.ports.message_bus import MessageBus
from voice_agent.application.harness.permission_gate import check_revision
from voice_agent.application.harness.steering_queue import enqueue


IDLE = {"ready", "done", "failed", "cancelled"}


def process_turn(store: MessageBus, owner, sid, text, revision, key, adopt=None, remote=False):
    """Queue a request; an idle session with no grant first adopts the operator's default folder.

    adopt is (selection, note). A session whose grant was cleared with /repo --clear keeps none.
    remote marks a turn that arrived over the internet (public web origin, messaging, phone): no standing
    approval mode runs its actions without a person approving each one."""
    def apply(state):
        check_revision(state, revision)
        state["remote_turn"] = bool(remote)
        if adopt and state["status"] in IDLE and not state.get("shared_path") and not state.get("share_cleared"):
            state["shared_path"] = adopt[0]
            state["history"].append({"role": "assistant", "content": adopt[1]})
        return enqueue(state, text)
    return store.command(owner, sid, key, ["turn", sid, text, revision], apply)
