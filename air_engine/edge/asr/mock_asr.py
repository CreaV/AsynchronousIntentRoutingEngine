from __future__ import annotations


class MockAsr:
    def __init__(self, fixed_text: str = "") -> None:
        self.fixed_text = fixed_text

    async def transcribe(self, audio_chunks: list[bytes]) -> str:
        return self.fixed_text

