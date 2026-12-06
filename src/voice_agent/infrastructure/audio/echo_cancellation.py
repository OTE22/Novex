"""Media capture constraints consumed by the browser acoustic echo canceller."""


def microphone_constraints():
    return {"echoCancellation": True, "noiseSuppression": True}
