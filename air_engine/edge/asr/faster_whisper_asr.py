from __future__ import annotations

import asyncio
import tempfile
import wave
from pathlib import Path


class FasterWhisperAsr:
    """faster-whisper adapter for short utterance transcription."""

    def __init__(
        self,
        model_size_or_path: str = "tiny",
        device: str = "cpu",
        compute_type: str = "int8",
        language: str = "zh",
        sample_rate: int = 16000,
    ) -> None:
        try:
            from faster_whisper import WhisperModel
        except ImportError as exc:
            raise RuntimeError("FasterWhisperAsr requires `faster-whisper`.") from exc

        self.language = language
        self.sample_rate = sample_rate
        self._model = WhisperModel(
            model_size_or_path,
            device=device,
            compute_type=compute_type,
        )

    async def transcribe(self, audio_chunks: list[bytes]) -> str:
        if not audio_chunks:
            return ""

        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as file:
            path = Path(file.name)

        try:
            self._write_wav(path, b"".join(audio_chunks))
            return await asyncio.to_thread(
                self._transcribe_file,
                path,
            )
        finally:
            path.unlink(missing_ok=True)

    def _transcribe_file(self, path: Path) -> str:
        segments, _ = self._model.transcribe(
            str(path),
            language=self.language,
            vad_filter=False,
            beam_size=1,
        )
        return "".join(segment.text for segment in segments).strip()

    def _write_wav(self, path: Path, pcm_audio: bytes) -> None:
        with wave.open(str(path), "wb") as wav_file:
            wav_file.setnchannels(1)
            wav_file.setsampwidth(2)
            wav_file.setframerate(self.sample_rate)
            wav_file.writeframes(pcm_audio)
