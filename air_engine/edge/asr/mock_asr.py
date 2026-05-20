from __future__ import annotations

from air_engine.edge.asr.base import AsrResult


class MockAsr:
    def __init__(self, fixed_text: str = "") -> None:
        self.fixed_text = fixed_text

    async def transcribe(self, audio_chunks: list[bytes]) -> str:
        return self.fixed_text

    async def transcribe_result(self, audio_chunks: list[bytes]) -> AsrResult:
        return AsrResult(text=self.fixed_text, confidence=1.0, source="mock")
