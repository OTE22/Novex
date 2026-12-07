"""A submitted instruction shared by every input channel."""
from dataclasses import dataclass


@dataclass(frozen=True)
class ConversationTurn:
    """Validates user text and converts it to the journal's model-message format."""

    text: str

    def __post_init__(self):
        if not isinstance(self.text, str) or not self.text.strip() or len(self.text) > 2000:
            raise ValueError("Enter an instruction of 1 to 2000 characters.")

    def message(self):
        return {"role": "user", "content": self.text}
