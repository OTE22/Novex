"""Bounds for little-endian signed 16-bit mono PCM accepted by speech providers."""


def pcm_frame(data):
    if not isinstance(data, bytes) or not data or len(data) > 32000 or len(data) % 2:
        raise ValueError("Invalid PCM frame.")
    return data
