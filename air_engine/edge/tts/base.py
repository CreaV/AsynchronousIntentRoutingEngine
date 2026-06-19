from __future__ import annotations

from typing import Protocol


class EdgeTts(Protocol):
    async def speak(self, text: str) -> None:
        ...

    async def interrupt(self) -> None:
        """Stop any in-progress playback (barge-in). No-op if not playing."""
        ...

