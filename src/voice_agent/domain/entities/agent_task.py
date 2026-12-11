"""Apply the per-turn tool budget before creating a dispatchable proposal."""


DEFAULT_TOOL_STEPS = 64
MAX_TOOL_BATCH = 32


def consume_step(state, limit):
    if state["steps"] >= limit:
        raise ValueError(f"This turn reached its configured limit of {limit} tool calls.")
    state["steps"] += 1
    state["revision"] += 1
