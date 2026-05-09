from __future__ import annotations

from typing import Protocol


class EdgeAsr(Protocol):
    async def transcribe(self, audio_chunks: list[bytes]) -> str:
        ...

