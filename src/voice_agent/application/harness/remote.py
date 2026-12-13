"""Mark turns started by an adapter that is serving an internet request."""


class RemoteHarness:
    """Present an AgentHarness to one internet-facing connection so every turn it starts is marked remote.

    Speech adapters receive this view instead of the harness, so they need no knowledge of where the
    connection came from. Remote turns never run actions under a standing approval mode.
    """

    def __init__(self, harness):
        self._harness = harness

    def __getattr__(self, name):
        return getattr(self._harness, name)

    def start(self, owner, timezone_name, key):
        return self._harness.start(owner, timezone_name, key, remote=True)

    def turn(self, owner, sid, text, revision, key, remote=True):
        return self._harness.turn(owner, sid, text, revision, key, remote=True)

    def submit(self, owner, sid, text, revision, key, remote=True):
        return self._harness.submit(owner, sid, text, revision, key, remote=True)
