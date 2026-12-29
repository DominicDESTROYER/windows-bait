"""Stage 1 has no model instance. A future adapter may only propose a plan."""

from typing import Protocol


class LocalModel(Protocol):
    def propose(self, text: str, candidates: tuple[tuple[str, str], ...]) -> str:
        """Return untrusted JSON. Candidates contain short IDs and display names only."""
        ...
