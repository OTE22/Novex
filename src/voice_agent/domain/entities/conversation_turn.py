"""A submitted instruction shared by every input channel."""
from dataclasses import dataclass

# Typed text: long enough for pasted code and logs (about 8,000 tokens); speech and phone channels keep 2000.
MAX_TURN_CHARACTERS = 32000


@dataclass(frozen=True)
class ConversationTurn:
    """Validates user text and converts it to the journal's model-message format."""

    text: str

    def __post_init__(self):
        if not isinstance(self.text, str) or not self.text.strip() or len(self.text) > MAX_TURN_CHARACTERS:
            raise ValueError(f"Enter an instruction of 1 to {MAX_TURN_CHARACTERS} characters.")

    def message(self):
        return {"role": "user", "content": self.text}
