"""Fence native audio deltas belonging to an interrupted response."""


class InterruptionManager:
    """Tracks provider response IDs whose remaining audio the client must discard."""

    def __init__(self):
        self.active = None
        self.interrupted = set()

    def onset(self):
        if self.active:
            self.interrupted.add(self.active)

    def finish(self, response_id):
        if self.active == response_id:
            self.active = None
        interrupted = response_id in self.interrupted
        self.interrupted.discard(response_id)
        return interrupted
