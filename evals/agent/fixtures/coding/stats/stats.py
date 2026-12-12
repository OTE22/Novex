"""Small statistics helpers."""


def mean(values):
    """The arithmetic mean of a nonempty list of numbers."""
    if not values:
        raise ValueError("mean() needs at least one value")
    return sum(values) / len(values)
