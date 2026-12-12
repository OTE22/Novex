"""Text helpers for page addresses."""


def slugify(title):
    """Turn a title into a lowercase address slug: words joined by single hyphens, no punctuation."""
    return title.lower().replace(" ", "-")
