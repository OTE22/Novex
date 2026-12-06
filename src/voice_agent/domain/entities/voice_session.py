"""Create a session snapshot compatible with existing event journals."""
from uuid import uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


def new_session(timezone_name):
    try:
        ZoneInfo(timezone_name)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ValueError("Use a valid IANA timezone.") from exc
    return {"id": uuid4().hex, "timezone": timezone_name, "status": "ready",
            "sequence": 0, "revision": 0, "history": [], "pending": None,
            "message": "Ready.", "steps": 0}
