from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol


@dataclass(frozen=True, slots=True)
class AsrResult:
    text: str
    language: str | None = None
    language_probability: float | None = None
    confidence: float | None = None
    duration_seconds: float | None = None
    source: str = "edge"


class EdgeAsr(Protocol):
    async def transcribe(self, audio_chunks: list[bytes]) -> str:
        ...


async def transcribe_result(asr: Any, audio_chunks: list[bytes]) -> AsrResult:
    transcribe_result_fn = getattr(asr, "transcribe_result", None)
    if callable(transcribe_result_fn):
        result = await transcribe_result_fn(audio_chunks)
        if isinstance(result, AsrResult):
            return result
        if isinstance(result, str):
            return AsrResult(text=result)

    text = await asr.transcribe(audio_chunks)
    return AsrResult(text=text)
