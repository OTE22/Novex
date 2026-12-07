"""Creation and serialization of durable session state."""
from dataclasses import asdict, dataclass, field
from uuid import uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


@dataclass
class VoiceSession:
    """Creates the initial persisted state of an owner-scoped conversation."""

    timezone: str
    id: str = field(default_factory=lambda: uuid4().hex)
    status: str = "ready"
    sequence: int = 0
    revision: int = 0
    history: list = field(default_factory=list)
    pending: dict | None = None
    message: str = "Ready."
    steps: int = 0

    def __post_init__(self):
        try:
            ZoneInfo(self.timezone)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError("Use a valid IANA timezone.") from exc

    def snapshot(self):
        return asdict(self)
