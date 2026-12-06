"""Session states in which a queued action can still be cancelled."""
CANCELLABLE = frozenset({"queued", "approved", "awaiting_approval", "executing"})
