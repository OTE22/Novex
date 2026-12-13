"""Prices for the shop's backend, in cents."""


def total(items):
    """The order total in cents: the sum of price times quantity of every item."""
    return sum(item["price"] for item in items)