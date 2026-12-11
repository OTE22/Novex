from voice_agent.domain import Conflict
from voice_agent.domain.states import CANCELLABLE


def cancel_task(state):
    if state["status"] not in CANCELLABLE:
        raise Conflict("Decision unavailable in this state.")
    state.pop("tool_batch", None)
    state.update(status="cancelled", pending=None, message="Cancelled.")
