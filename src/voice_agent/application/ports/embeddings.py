"""An embedding model for queries and knowledge documents."""
from typing import Protocol


class EmbeddingProvider(Protocol):
    """Identify a model revision and encode ordered batches with their actual input token count."""

    model: str

    def fingerprint(self) -> str:
        """Include the model weights and encoding convention in the cache namespace."""
        ...

    def embed(self, texts: list[str], *, query: bool, timeout: float) -> tuple[list[list[float]], int]:
        """Return one finite, nonzero vector per input or raise on an incomplete response."""
        ...
