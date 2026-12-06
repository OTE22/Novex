from typing import Protocol


class SandboxRunner(Protocol):
    """Executes one bounded program and returns its status, output and requested artifacts."""

    async def __call__(self, source: str, outputs: tuple | list = ()) -> dict: ...
