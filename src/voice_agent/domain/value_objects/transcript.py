"""Transport-neutral output from endpoint detection and transcription."""
from dataclasses import asdict, dataclass


@dataclass(frozen=True)
class Transcript:
    """Represents a bounded partial or final utterance for a single conversation turn."""

    kind: str
    text: str

    def message(self):
        return asdict(self)
