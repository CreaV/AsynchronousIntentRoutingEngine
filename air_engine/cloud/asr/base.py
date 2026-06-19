from __future__ import annotations

from typing import Protocol

from air_engine.common.asr import AsrResult
from air_engine.common.protocol import SessionContext


class CloudAsrBackend(Protocol):
    async def transcribe(
        self,
        audio_chunks: list[bytes],
        sample_rate: int,
        context: SessionContext,
    ) -> AsrResult:
        ...
