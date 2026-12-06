"""Apply the per-turn tool budget before creating a dispatchable proposal."""


def consume_step(state):
    if state["steps"] >= 8:
        raise ValueError("Turn budget exhausted after eight tool calls.")
    state["steps"] += 1
    state["revision"] += 1
