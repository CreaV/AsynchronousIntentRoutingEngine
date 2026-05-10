from __future__ import annotations

from typing import Protocol


class WakeWordDetector(Protocol):
    def detect(self, pcm_frame: bytes, sample_rate: int) -> bool:
        ...


class DisabledWakeWordDetector:
    def detect(self, pcm_frame: bytes, sample_rate: int) -> bool:
        return False


class ManualWakeWordDetector:
    """Test helper that wakes once when armed."""

    def __init__(self, armed: bool = False) -> None:
        self.armed = armed

    def arm(self) -> None:
        self.armed = True

    def detect(self, pcm_frame: bytes, sample_rate: int) -> bool:
        if not self.armed:
            return False
        self.armed = False
        return True


class OpenWakeWordDetector:
    """openWakeWord adapter.

    Requires `openwakeword` and an ONNX/TFLite wake word model. The incoming
    audio should be 16-bit mono PCM; openWakeWord is designed around 16 kHz.
    """

    def __init__(
        self,
        wakeword_models: list[str],
        threshold: float = 0.5,
        inference_framework: str = "onnx",
    ) -> None:
        try:
            import numpy as np
            from openwakeword.model import Model
        except ImportError as exc:
            raise RuntimeError("OpenWakeWordDetector requires `openwakeword` and `numpy`.") from exc

        self._np = np
        self._threshold = threshold
        self._model = Model(
            wakeword_models=wakeword_models,
            inference_framework=inference_framework,
        )

    def detect(self, pcm_frame: bytes, sample_rate: int) -> bool:
        if sample_rate != 16000:
            raise ValueError("OpenWakeWordDetector expects 16 kHz PCM input.")

        frame = self._np.frombuffer(pcm_frame, dtype=self._np.int16)
        predictions = self._model.predict(frame)
        return any(score >= self._threshold for score in predictions.values())


class PorcupineWakeWordDetector:
    """Picovoice Porcupine adapter.

    Requires `pvporcupine`. Frames must match Porcupine's configured
    `sample_rate` and `frame_length`.
    """

    def __init__(
        self,
        access_key: str,
        keyword_paths: list[str] | None = None,
        keywords: list[str] | None = None,
        sensitivities: list[float] | None = None,
    ) -> None:
        try:
            import pvporcupine
        except ImportError as exc:
            raise RuntimeError("PorcupineWakeWordDetector requires `pvporcupine`.") from exc

        self._porcupine = pvporcupine.create(
            access_key=access_key,
            keyword_paths=keyword_paths,
            keywords=keywords,
            sensitivities=sensitivities,
        )

    @property
    def sample_rate(self) -> int:
        return self._porcupine.sample_rate

    @property
    def frame_length(self) -> int:
        return self._porcupine.frame_length

    def detect(self, pcm_frame: bytes, sample_rate: int) -> bool:
        if sample_rate != self.sample_rate:
            raise ValueError(f"Porcupine expects {self.sample_rate} Hz PCM input.")

        samples = [
            int.from_bytes(pcm_frame[index : index + 2], "little", signed=True)
            for index in range(0, len(pcm_frame) - 1, 2)
        ]
        return self._porcupine.process(samples) >= 0

    def close(self) -> None:
        self._porcupine.delete()
