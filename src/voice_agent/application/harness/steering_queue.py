"""Replace a queued objective and fence prior worker updates by advancing the journal."""
from time import time_ns

from voice_agent.application.helper_tasks import cancel_helpers
from voice_agent.domain.entities.conversation_turn import ConversationTurn


def enqueue(state, text):
    message = ConversationTurn(text).message()
    state.pop("superseded_turn", None)
    state.pop("turn_images", None)
    state.pop("learning_result", None)
    state.pop("learning_detached", None)
    state.pop("last_decision", None)
    if state.get("turn_started_ns") and state["status"] in {"queued", "executing", "approved", "awaiting_approval"}:
        state["superseded_turn"] = state["turn_started_ns"]
    cancel_helpers(state)
    state.pop("fragment", None)
    state.pop("tool_batch", None)
    state.pop("finalize_reason", None)
    state.pop("discovered_tools", None)
    state.pop("wiki_matches", None)
    state.pop("question_pointer", None)
    state.pop("compiled_selection", None)
    state.pop("verified_this_turn", None)
    state["streamed"] = False
    state["history"].append(message)
    state.update(revision=state["revision"] + 1, status="queued", pending=None, steps=0, turn_started_ns=time_ns(),
                 direct=text.startswith("/tool "), message="Processing turn.")
    return state, "turn_submitted"
