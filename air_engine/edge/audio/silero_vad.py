from __future__ import annotations

import os


class SileroVadDetector:
    """Silero VAD adapter via sherpa-onnx.

    A neural speech/non-speech detector. Unlike WebRTC VAD (which only measures
    voiced-spectrum energy and fires on keyboards, fans, music, TV), Silero
    discriminates human speech from other sounds far better, which is the main
    fix for false VAD triggers. Implements the ``VadDetector`` protocol
    (``is_speech(pcm_frame, sample_rate) -> bool``).
    """

    def __init__(
        self,
        model: str | None = None,
        threshold: float = 0.5,
        min_silence_duration: float = 0.25,
        min_speech_duration: float = 0.25,
        sample_rate: int = 16000,
        num_threads: int = 1,
        provider: str = "cpu",
    ) -> None:
        self.model = model
        self.threshold = threshold
        self.min_silence_duration = min_silence_duration
        self.min_speech_duration = min_speech_duration
        self.sample_rate = sample_rate
        self.num_threads = num_threads
        self.provider = provider
        self._vad = None

    @classmethod
    def from_env(cls, sample_rate: int = 16000) -> "SileroVadDetector":
        return cls(
            model=os.getenv("SHERPA_ONNX_VAD_MODEL"),
            threshold=float(os.getenv("SHERPA_ONNX_VAD_THRESHOLD", "0.5")),
            min_silence_duration=float(os.getenv("SHERPA_ONNX_VAD_MIN_SILENCE", "0.25")),
            min_speech_duration=float(os.getenv("SHERPA_ONNX_VAD_MIN_SPEECH", "0.25")),
            sample_rate=sample_rate,
            num_threads=int(os.getenv("SHERPA_ONNX_VAD_NUM_THREADS", "1")),
            provider=os.getenv("SHERPA_ONNX_VAD_PROVIDER", "cpu"),
        )

    def is_speech(self, pcm_frame: bytes, sample_rate: int) -> bool:
        if not pcm_frame:
            return False

        import numpy as np

        vad = self._get_vad()
        samples = np.frombuffer(pcm_frame, dtype=np.int16).astype(np.float32) / 32768.0
        vad.accept_waveform(samples)
        return vad.is_speech_detected()

    def _get_vad(self):
        if self._vad is not None:
            return self._vad
        if not self.model:
            raise RuntimeError("SHERPA_ONNX_VAD_MODEL is required for SileroVadDetector.")

        import sherpa_onnx

        config = sherpa_onnx.VadModelConfig()
        config.silero_vad.model = self.model
        config.silero_vad.threshold = self.threshold
        config.silero_vad.min_silence_duration = self.min_silence_duration
        config.silero_vad.min_speech_duration = self.min_speech_duration
        config.sample_rate = self.sample_rate
        config.num_threads = self.num_threads
        config.provider = self.provider

        self._vad = sherpa_onnx.VoiceActivityDetector(config, 30)
        return self._vad
