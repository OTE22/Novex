"""Bounds for little-endian signed 16-bit mono PCM accepted by speech providers."""


def pcm_frame(data):
    if not isinstance(data, bytes) or not data or len(data) > 32000 or len(data) % 2:
        raise ValueError("Invalid PCM frame.")
    return data


SUPPORTED_RATES = (16000, 24000, 44100, 48000)


def valid_rate(rate, native=False):
    return type(rate) is int and (rate == 24000 if native else rate in SUPPORTED_RATES)
