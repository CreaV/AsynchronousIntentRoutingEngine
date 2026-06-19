from __future__ import annotations

import asyncio
import os

from air_engine.common.asr import AsrResult


class SherpaOnnxAsr:
    """Sherpa-ONNX offline ASR adapter (SenseVoice).

    SenseVoice is a Chinese-native multilingual model that outputs Simplified
    Chinese, is more accurate than whisper-tiny and faster on CPU. Used as the
    primary edge ASR; the cloud ASR remains the high-accuracy fallback.
    """

    def __init__(
        self,
        model: str | None = None,
        tokens: str | None = None,
        language: str = "auto",
        use_itn: bool = True,
        num_threads: int = 2,
        provider: str = "cpu",
        sample_rate: int = 16000,
        debug: bool = False,
    ) -> None:
        self.model = model
        self.tokens = tokens
        self.language = language
        self.use_itn = use_itn
        self.num_threads = num_threads
        self.provider = provider
        self.sample_rate = sample_rate
        self.debug = debug
        self._recognizer = None

    @classmethod
    def from_env(cls, sample_rate: int = 16000) -> "SherpaOnnxAsr":
        return cls(
            model=os.getenv("SHERPA_ONNX_ASR_MODEL"),
            tokens=os.getenv("SHERPA_ONNX_ASR_TOKENS"),
            language=os.getenv("SHERPA_ONNX_ASR_LANGUAGE", "auto"),
            use_itn=os.getenv("SHERPA_ONNX_ASR_USE_ITN", "1").lower()
            not in {"0", "false", "no", "off"},
            num_threads=int(os.getenv("SHERPA_ONNX_ASR_NUM_THREADS", "2")),
            provider=os.getenv("SHERPA_ONNX_ASR_PROVIDER", "cpu"),
            sample_rate=sample_rate,
        )

    async def transcribe(self, audio_chunks: list[bytes]) -> str:
        return (await self.transcribe_result(audio_chunks)).text

    async def transcribe_result(self, audio_chunks: list[bytes]) -> AsrResult:
        if not audio_chunks:
            return AsrResult(text="", language=self.language, confidence=0.0, source="sherpa-onnx")

        pcm_audio = b"".join(audio_chunks)
        duration_seconds = len(pcm_audio) / 2 / self.sample_rate
        text = await asyncio.to_thread(self._transcribe, pcm_audio)
        # SenseVoice does not expose token-level probabilities, so confidence is
        # coarse: empty output means the capture was unusable and should be
        # re-heard by the cloud; non-empty output is trusted.
        confidence = 0.9 if text.strip() else 0.0
        return AsrResult(
            text=text,
            language=self.language,
            confidence=confidence,
            duration_seconds=duration_seconds,
            source="sherpa-onnx",
        )

    def _transcribe(self, pcm_audio: bytes) -> str:
        import numpy as np

        recognizer = self._get_recognizer()
        samples = np.frombuffer(pcm_audio, dtype=np.int16).astype(np.float32) / 32768.0
        stream = recognizer.create_stream()
        stream.accept_waveform(self.sample_rate, samples)
        recognizer.decode_stream(stream)
        return (stream.result.text or "").strip()

    def _get_recognizer(self):
        if self._recognizer is not None:
            return self._recognizer
        if not self.model or not self.tokens:
            raise RuntimeError("SHERPA_ONNX_ASR_MODEL and SHERPA_ONNX_ASR_TOKENS are required.")

        import sherpa_onnx

        self._recognizer = sherpa_onnx.OfflineRecognizer.from_sense_voice(
            model=self.model,
            tokens=self.tokens,
            num_threads=self.num_threads,
            language=self.language,
            use_itn=self.use_itn,
            provider=self.provider,
            debug=self.debug,
        )
        return self._recognizer
