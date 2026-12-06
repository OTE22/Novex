"""Domain errors shared by the harness and its entry points."""


class Conflict(ValueError):
    """The command conflicts with the current revision or an operation in flight."""


class Missing(LookupError):
    """The authenticated caller cannot access the requested session."""
