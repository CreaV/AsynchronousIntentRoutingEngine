from __future__ import annotations

from collections.abc import AsyncIterable
from dataclasses import dataclass, field

from air_engine.edge.audio.vad import VadState
from air_engine.edge.runtime.home_device import HomeDeviceRuntime
from air_engine.edge.wake.detector import DisabledWakeWordDetector, WakeWordDetector
from air_engine.edge.wake.session_mode import ConversationMode


@dataclass(slots=True)
class AudioLoopConfig:
    sample_rate: int = 16000
    frame_duration_ms: int = 20
    end_silence_ms: int = 600
    max_utterance_ms: int = 12_000
    # Require sustained speech before starting to collect, and drop utterances
    # shorter than this, so brief non-speech transients don't become an utterance.
    min_speech_onset_frames: int = 3
    min_utterance_ms: int = 200

    @property
    def end_silence_frames(self) -> int:
        return max(1, self.end_silence_ms // self.frame_duration_ms)

    @property
    def max_utterance_frames(self) -> int:
        return max(1, self.max_utterance_ms // self.frame_duration_ms)

    @property
    def min_utterance_frames(self) -> int:
        return max(1, self.min_utterance_ms // self.frame_duration_ms)


@dataclass(slots=True)
class UtteranceBuffer:
    frames: list[bytes] = field(default_factory=list)
    trailing_silence_frames: int = 0

    @property
    def is_collecting(self) -> bool:
        return bool(self.frames)

    def append_speech(self, frame: bytes) -> None:
        self.frames.append(frame)
        self.trailing_silence_frames = 0

    def append_silence(self, frame: bytes) -> None:
        if not self.is_collecting:
            return
        self.frames.append(frame)
        self.trailing_silence_frames += 1

    def reset(self) -> list[bytes]:
        frames = self.frames
        self.frames = []
        self.trailing_silence_frames = 0
        return frames


class EdgeAudioLoop:
    def __init__(
        self,
        runtime: HomeDeviceRuntime,
        wake_word_detector: WakeWordDetector | None = None,
        config: AudioLoopConfig | None = None,
    ) -> None:
        self.runtime = runtime
        self.wake_word_detector = wake_word_detector or DisabledWakeWordDetector()
        self.config = config or AudioLoopConfig()
        self.utterance = UtteranceBuffer()
        self._onset_frames = 0
        self._preroll: list[bytes] = []

    async def run(self, frames: AsyncIterable[bytes]) -> None:
        async for frame in frames:
            await self.process_frame(frame)

    async def process_frame(self, pcm_frame: bytes) -> None:
        was_awake = self.runtime.wake_session.mode != ConversationMode.SLEEPING
        is_awake = self.runtime.wake_session.is_awake
        if was_awake and not is_awake:
            await self.runtime.handle_wake_sleep()

        if not is_awake:
            if self.wake_word_detector.detect(pcm_frame, self.config.sample_rate):
                self.runtime.wake_session.wake()
                await self.runtime.handle_wake_detected()
            return

        state = await self.runtime.handle_audio_frame(pcm_frame, self.config.sample_rate)
        is_speech = state == VadState.SPEAKING

        if self.utterance.is_collecting:
            if is_speech:
                self.utterance.append_speech(pcm_frame)
            else:
                self.utterance.append_silence(pcm_frame)
        elif is_speech:
            # Onset gate: only start collecting after sustained speech, keeping a
            # short pre-roll so the start of the utterance isn't clipped.
            self._preroll.append(pcm_frame)
            self._onset_frames += 1
            if self._onset_frames >= self.config.min_speech_onset_frames:
                for frame in self._preroll:
                    self.utterance.append_speech(frame)
                self._preroll.clear()
                self._onset_frames = 0
        else:
            self._preroll.clear()
            self._onset_frames = 0

        if self._should_commit_utterance():
            frames = self.utterance.reset()
            if len(frames) >= self.config.min_utterance_frames:
                await self.runtime.handle_utterance(frames)

    def _should_commit_utterance(self) -> bool:
        if not self.utterance.is_collecting:
            return False
        if self.utterance.trailing_silence_frames >= self.config.end_silence_frames:
            return True
        return len(self.utterance.frames) >= self.config.max_utterance_frames
