from __future__ import annotations

from enum import Enum
from typing import Protocol


class VadState(str, Enum):
    SILENCE = "silence"
    SPEAKING = "speaking"
    MAYBE_END = "maybe_end"


class VadDetector(Protocol):
    def is_speech(self, pcm_frame: bytes, sample_rate: int) -> bool:
        ...


class EnergyVadDetector:
    """Dependency-free PCM16 mono VAD for tests and quiet-room fallback."""

    def __init__(self, rms_threshold: int = 500) -> None:
        self.rms_threshold = rms_threshold

    def is_speech(self, pcm_frame: bytes, sample_rate: int) -> bool:
        if not pcm_frame:
            return False

        sample_count = len(pcm_frame) // 2
        if sample_count == 0:
            return False

        total_square = 0
        for index in range(0, len(pcm_frame) - 1, 2):
            sample = int.from_bytes(pcm_frame[index : index + 2], "little", signed=True)
            total_square += sample * sample

        rms = int((total_square / sample_count) ** 0.5)
        return rms >= self.rms_threshold


class WebRtcVadDetector:
    """WebRTC VAD adapter.

    Requires installing a compatible package such as `webrtcvad-wheels`.
    Frames must be 16-bit mono PCM with 10ms, 20ms, or 30ms duration.
    """

    def __init__(self, aggressiveness: int = 2) -> None:
        try:
            import webrtcvad
        except ImportError as exc:
            raise RuntimeError(
                "WebRtcVadDetector requires `webrtcvad` or `webrtcvad-wheels`."
            ) from exc

        self._vad = webrtcvad.Vad(aggressiveness)

    def is_speech(self, pcm_frame: bytes, sample_rate: int) -> bool:
        return self._vad.is_speech(pcm_frame, sample_rate)


class VadStateMachine:
    def __init__(self) -> None:
        self.state = VadState.SILENCE

    def update(self, is_speech: bool) -> VadState:
        if is_speech:
            self.state = VadState.SPEAKING
        elif self.state == VadState.SPEAKING:
            self.state = VadState.MAYBE_END
        else:
            self.state = VadState.SILENCE
        return self.state
