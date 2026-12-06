"""Select the capture clock used by the browser audio graph for provider PCM."""
SUPPORTED_RATES = (16000, 24000, 44100, 48000)
NATIVE_RATE = 24000


def valid_rate(rate, native=False):
    return type(rate) is int and (rate == NATIVE_RATE if native else rate in SUPPORTED_RATES)
