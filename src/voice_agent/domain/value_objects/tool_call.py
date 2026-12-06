"""Snapshot the exact destination, arguments and policy displayed for approval."""
from uuid import uuid4


def proposal(tool, arguments):
    return {"tool": tool.name, "arguments": arguments, "identity": tool.identity,
            "id": uuid4().hex, "policy": tool.policy}
