from voice_agent.application.ports.message_bus import MessageBus
from voice_agent.application.harness.permission_gate import check_revision
from voice_agent.application.use_cases.interrupt_session import cancel_task
from voice_agent.domain import Conflict
from voice_agent.domain.value_objects.tool_result import record_result

DECLINED = {"declined": True, "error": "The user declined this action, so nothing changed. Do not retry it unless "
            "they ask; continue with the rest of the request."}


def decide_action(store: MessageBus, owner, sid, action, revision, key):
    """Approve, skip or cancel the action awaiting approval at ``revision``.

    ``skip`` declines only this action: it never runs, the model sees that it was declined, and the rest of a batch
    (such as other helpers' proposed changes) continues to its own approval. ``cancel`` stops the whole request."""
    def apply(state):
        check_revision(state, revision, reconcile=action == "reconcile")
        pending = state.get("pending") or {}
        state["last_decision"] = {"action": action, "revision": revision, "call_id": pending.get("id"),
                                  "tool": pending.get("tool"), "boundary": pending.get("boundary")}
        if action == "reconcile":
            if state["status"] != "uncertain" or not pending:
                raise Conflict("Only an uncertain action can be reconciled.")
            state.pop("tool_batch", None)
            note = "Operator reviewed the uncertain outcome of " + pending["tool"] + ". No automatic retry."
            state["history"].append({"role": "assistant", "content": note})
            state.update(status="done", pending=None, revision=revision + 1, message=note)
            return state, "outcome_reconciled"
        if action == "approve" and state["status"] == "awaiting_approval":
            state.update(status="approved", message="Approved for external dispatch.")
        elif action == "skip" and state["status"] == "awaiting_approval":
            if state["pending"]["tool"] == "wiki__propose":
                state.pop("verified_this_turn", None)
            record_result(state, state["pending"], DECLINED)
            if not state.get("tool_batch", {}).get("remaining"):
                state.pop("tool_batch", None)
            complete = state.get("direct") and not state.get("tool_batch")
            state.update(status="done" if complete else "queued", pending=None,
                         message="Skipped." if complete else "Skipped. Continuing without that action.")
            state["revision"] += 1
            return state, "action_declined"
        elif action == "cancel":
            cancel_task(state)
        else:
            raise Conflict("Decision unavailable in this state.")
        return state, state["status"]
    return store.command(owner, sid, key, [action, sid, revision], apply)
