"""Apply operator session controls in the same transaction as their command receipts."""
from voice_agent.application.harness.permission_modes import MODES
from voice_agent.application.harness.steering_queue import enqueue
from voice_agent.domain import Conflict
from voice_agent.domain.entities.voice_session import VoiceSession


ROUTING = {"quality", "balanced", "economy", "local", "off"}


def change_mode(state, value):
    """Set the standing approval mode; it applies to proposals made after this command commits."""
    if value not in MODES:
        raise ValueError("Choose manual, accept-edits, plan or auto.")
    if state.get("archived"):
        raise Conflict("Unarchive this session first.")
    if state["status"] == "ended":
        raise Conflict("Session has ended.")
    # A command during execution would fence the worker's result and strand the in-flight call.
    if state["status"] == "executing":
        raise Conflict("A tool is running. Change the mode after it finishes.")
    state["plan_mode"] = value == "plan"
    if value == "plan":
        state.setdefault("approval_mode", "manual")
    else:
        state["approval_mode"] = value
    state["revision"] += 1
    return state, "mode_changed"


def manage_session(store, owner, sid, action, value, revision, key):
    value = value.strip()
    if action in {"delete", "fork", "archive", "unarchive"} and value:
        raise ValueError(f"{action} takes no value.")
    if action == "delete":
        return store.delete_session(owner, sid, revision, key)

    def apply(state):
        if state["revision"] != revision:
            raise Conflict("Session changed. Review the current revision.")
        if action == "mode":
            return change_mode(state, value)
        if state["status"] not in {"ready", "done", "failed", "cancelled", "ended"}:
            raise Conflict("Finish or resolve the current operation before changing this session.")
        if state.get("archived") and action not in {"unarchive", "fork"}:
            raise Conflict("Unarchive this session first.")
        if action == "fork":
            branch = VoiceSession(state["timezone"]).snapshot()
            for field in ("history", "compaction", "context_start", "goal", "plan_mode", "read_only", "approval_mode",
                          "routing"):
                if field in state:
                    branch[field] = state[field]
            branch["forked_from"] = sid
            branch["inherited_messages"] = len(branch["history"])
            return branch, "session_forked"
        if action == "rename":
            if not 1 <= len(value) <= 120:
                raise ValueError("Use a session name of 1 to 120 characters.")
            state["name"] = value
        elif action in {"archive", "unarchive"}:
            state["archived"] = action == "archive"
        elif state["status"] == "ended":
            raise Conflict("Session has ended.")
        elif action == "permissions":
            if value not in {"read-only", "configured"}:
                raise ValueError("Choose read-only or configured permissions.")
            state["read_only"] = value == "read-only"
        elif action == "plan":
            state["plan_mode"] = value != "off"
            if value not in {"on", "off", ""}:
                return enqueue(state, value)
        elif action == "routing":
            # Model routing for this session. "local" is a privacy limit: only loopback models, fallbacks included.
            if value not in ROUTING:
                raise ValueError("Choose quality, balanced, economy, local or off.")
            if value == "off":
                state.pop("routing", None)
            else:
                state["routing"] = value
        elif action == "budget":
            if value != "raise":
                raise ValueError("Use /budget raise to allow another budget's worth of model use.")
            state["budget_raises"] = state.get("budget_raises", 0) + 1
            state.pop("budget_paused", None)
        elif action == "goal":
            if value == "clear":
                state.pop("goal", None)
            elif value in {"pause", "resume"}:
                if not state.get("goal"):
                    raise ValueError("Set a goal first.")
                state["goal"]["paused"] = value == "pause"
            elif value:
                state["goal"] = {"text": value, "paused": False}
            else:
                raise ValueError("Supply a goal.")
        else:
            raise ValueError("Unknown session action.")
        state["revision"] += 1
        return state, "session_updated"

    return store.command(owner, sid, key, [action, sid, value, revision], apply)
