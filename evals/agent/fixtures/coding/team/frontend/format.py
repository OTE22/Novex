"""How the shop's frontend shows money."""


def money(cents):
    """Show an amount in cents as dollars with two decimals, for example 1250 as $12.50."""
    return f"${cents / 10:.2f}"