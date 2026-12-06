"""Replace a queued objective and fence prior worker updates by advancing the journal."""
from voice_agent.domain.entities.conversation_turn import user_message


def enqueue(state, text):
    message = user_message(text)
    state.pop("fragment", None)
    state["streamed"] = False
    state["history"].append(message)
    state.update(revision=state["revision"] + 1, status="queued", pending=None, steps=0,
                 direct=text.startswith("/tool "), message="Processing turn.")
    return state, "turn_submitted"
