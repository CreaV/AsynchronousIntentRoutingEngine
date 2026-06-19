from __future__ import annotations

import asyncio
import tempfile
import wave
from pathlib import Path

from air_engine.common.asr import AsrResult


class FasterWhisperAsr:
    """faster-whisper adapter for short utterance transcription."""

    def __init__(
        self,
        model_size_or_path: str = "tiny",
        device: str = "cpu",
        compute_type: str = "int8",
        language: str = "zh",
        sample_rate: int = 16000,
        beam_size: int = 5,
        initial_prompt: str | None = "以下是普通话的句子。",
    ) -> None:
        try:
            from faster_whisper import WhisperModel
        except ImportError as exc:
            raise RuntimeError("FasterWhisperAsr requires `faster-whisper`.") from exc

        self.language = language
        self.sample_rate = sample_rate
        self.beam_size = beam_size
        # A Simplified-Chinese prompt biases Whisper toward Simplified output
        # (it otherwise often emits Traditional Chinese for zh).
        self.initial_prompt = initial_prompt
        self._model = WhisperModel(
            model_size_or_path,
            device=device,
            compute_type=compute_type,
        )

    async def transcribe(self, audio_chunks: list[bytes]) -> str:
        return (await self.transcribe_result(audio_chunks)).text

    async def transcribe_result(self, audio_chunks: list[bytes]) -> AsrResult:
        if not audio_chunks:
            return AsrResult(text="", language=self.language, confidence=0.0, source="faster-whisper")

        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as file:
            path = Path(file.name)

        try:
            pcm_audio = b"".join(audio_chunks)
            self._write_wav(path, pcm_audio)
            return await asyncio.to_thread(
                self._transcribe_file,
                path,
                len(pcm_audio) / 2 / self.sample_rate,
            )
        finally:
            path.unlink(missing_ok=True)

    def _transcribe_file(self, path: Path, duration_seconds: float) -> AsrResult:
        segments, info = self._model.transcribe(
            str(path),
            language=None if self.language == "auto" else self.language,
            vad_filter=False,
            beam_size=self.beam_size,
            initial_prompt=self.initial_prompt,
        )
        segment_list = list(segments)
        text = "".join(segment.text for segment in segment_list).strip()
        confidence = _estimate_confidence(segment_list, info)
        return AsrResult(
            text=text,
            language=getattr(info, "language", self.language),
            language_probability=getattr(info, "language_probability", None),
            confidence=confidence,
            duration_seconds=duration_seconds,
            source="faster-whisper",
        )

    def _write_wav(self, path: Path, pcm_audio: bytes) -> None:
        with wave.open(str(path), "wb") as wav_file:
            wav_file.setnchannels(1)
            wav_file.setsampwidth(2)
            wav_file.setframerate(self.sample_rate)
            wav_file.writeframes(pcm_audio)


def _estimate_confidence(segments: list, info) -> float | None:
    if not segments:
        language_probability = getattr(info, "language_probability", None)
        if language_probability is None:
            return 0.0
        return max(0.0, min(1.0, language_probability * 0.5))

    scores = []
    for segment in segments:
        avg_logprob = getattr(segment, "avg_logprob", None)
        no_speech_prob = getattr(segment, "no_speech_prob", None)
        score = 1.0
        if avg_logprob is not None:
            score *= max(0.0, min(1.0, (avg_logprob + 1.0)))
        if no_speech_prob is not None:
            score *= max(0.0, min(1.0, 1.0 - no_speech_prob))
        scores.append(score)

    if not scores:
        return None
    return sum(scores) / len(scores)
