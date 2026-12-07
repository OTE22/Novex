"""Set Web Audio graph rates so the browser resamples input from the microphone clock."""


def capture_rates():
    return {"native": 24000, "pipeline": 16000}
