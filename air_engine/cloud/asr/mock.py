from __future__ import annotations

import os

from air_engine.common.asr import AsrResult
from air_engine.common.protocol import SessionContext


class MockCloudAsr:
    def __init__(self, text: str = "云端 ASR 模拟文本") -> None:
        self.text = text

    @classmethod
    def from_env(cls) -> "MockCloudAsr":
        return cls(text=os.getenv("AIR_CLOUD_ASR_MOCK_TEXT", "云端 ASR 模拟文本"))

    async def transcribe(
        self,
        audio_chunks: list[bytes],
        sample_rate: int,
        context: SessionContext,
    ) -> AsrResult:
        duration_seconds = sum(len(chunk) for chunk in audio_chunks) / 2 / sample_rate
        return AsrResult(
            text=self.text,
            language=context.locale,
            confidence=1.0,
            duration_seconds=duration_seconds,
            source="cloud-mock",
        )
