from __future__ import annotations

from typing import Protocol


class EdgeTts(Protocol):
    async def speak(self, text: str) -> None:
        ...

