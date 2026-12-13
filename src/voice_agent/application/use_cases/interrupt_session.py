from voice_agent.application.helper_tasks import cancel_helpers
from voice_agent.domain import Conflict
from voice_agent.domain.states import CANCELLABLE


def cancel_task(state):
    if state["status"] not in CANCELLABLE:
        raise Conflict("Decision unavailable in this state.")
    state.pop("tool_batch", None)
    # Running helpers notice the cancel at their next save and stop; their rows say so at once.
    cancel_helpers(state)
    state.update(status="cancelled", pending=None, message="Cancelled.")
