"""Traverse an immutable prefix of a session journal without dispatching any work."""


def journal(harness, owner, sid):
    last = harness.get(owner, sid)["sequence"]
    cursor = 0
    while cursor < last:
        rows = harness.events(owner, sid, cursor)
        if not rows:
            raise ValueError("Incomplete session journal.")
        for event in rows:
            if event["sequence"] > last:
                return
            if event["sequence"] != cursor + 1:
                raise ValueError("Non-contiguous session journal.")
            cursor = event["sequence"]
            yield event
