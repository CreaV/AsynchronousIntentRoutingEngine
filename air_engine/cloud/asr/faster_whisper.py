from __future__ import annotations

import os

from air_engine.common.asr import AsrResult
from air_engine.common.protocol import SessionContext
from air_engine.edge.asr.faster_whisper_asr import FasterWhisperAsr


class FasterWhisperCloudAsr:
    def __init__(self, asr: FasterWhisperAsr) -> None:
        self.asr = asr

    @classmethod
    def from_env(cls) -> "FasterWhisperCloudAsr":
        return cls(
            FasterWhisperAsr(
                model_size_or_path=os.getenv("AIR_CLOUD_ASR_WHISPER_MODEL", "base"),
                device=os.getenv("AIR_CLOUD_ASR_WHISPER_DEVICE", "cpu"),
                compute_type=os.getenv("AIR_CLOUD_ASR_WHISPER_COMPUTE_TYPE", "int8"),
                language=os.getenv("AIR_CLOUD_ASR_LANGUAGE", "zh"),
                sample_rate=int(os.getenv("AIR_CLOUD_ASR_SAMPLE_RATE", "16000")),
            )
        )

    async def transcribe(
        self,
        audio_chunks: list[bytes],
        sample_rate: int,
        context: SessionContext,
    ) -> AsrResult:
        result = await self.asr.transcribe_result(audio_chunks)
        return AsrResult(
            text=result.text,
            language=result.language,
            language_probability=result.language_probability,
            confidence=result.confidence,
            duration_seconds=result.duration_seconds,
            source="cloud-faster-whisper",
        )
