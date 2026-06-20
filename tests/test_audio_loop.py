from __future__ import annotations

import struct
from types import SimpleNamespace

from air_engine.edge.audio.vad import EnergyVadDetector, VadStateMachine
from air_engine.edge.runtime.audio_loop import AudioLoopConfig, EdgeAudioLoop
from air_engine.edge.wake.session_mode import ConversationMode


def speech_frame(samples: int = 320) -> bytes:
    return struct.pack(f"<{samples}h", *([6000] * samples))


def silence_frame(samples: int = 320) -> bytes:
    return b"\x00\x00" * samples


class StubRuntime:
    def __init__(self) -> None:
        self.vad = VadStateMachine()
        self._detector = EnergyVadDetector(rms_threshold=500)
        self.utterances: list[list[bytes]] = []
        self.wake_session = SimpleNamespace(mode=ConversationMode.COMMAND, is_awake=True)

    async def handle_audio_frame(self, pcm_frame, sample_rate):
        return self.vad.update(self._detector.is_speech(pcm_frame, sample_rate))

    async def handle_utterance(self, frames):
        self.utterances.append(frames)

    async def handle_wake_sleep(self):
        pass

    async def handle_wake_detected(self):
        pass


def _loop(runtime, min_speech_onset_frames: int = 3, min_utterance_ms: int = 40) -> EdgeAudioLoop:
    config = AudioLoopConfig(
        end_silence_ms=40,
        min_utterance_ms=min_utterance_ms,
        min_speech_onset_frames=min_speech_onset_frames,
    )
    return EdgeAudioLoop(runtime, config=config)


async def _feed(loop, frames):
    for frame in frames:
        await loop.process_frame(frame)


async def test_brief_transient_does_not_start_utterance():
    runtime = StubRuntime()
    loop = _loop(runtime, min_speech_onset_frames=3)
    # 2 speech frames (< onset) then silence -> nothing collected.
    await _feed(loop, [speech_frame(), speech_frame()] + [silence_frame()] * 3)
    assert runtime.utterances == []


async def test_sustained_speech_produces_one_utterance():
    runtime = StubRuntime()
    loop = _loop(runtime, min_speech_onset_frames=3)
    await _feed(loop, [speech_frame()] * 5 + [silence_frame()] * 3)
    assert len(runtime.utterances) == 1
    # Pre-roll keeps the onset frames, so the utterance has the full speech.
    assert len(runtime.utterances[0]) >= 5


async def test_short_utterance_is_dropped():
    runtime = StubRuntime()
    # Require a long minimum utterance so a short capture is discarded.
    loop = _loop(runtime, min_speech_onset_frames=3, min_utterance_ms=1000)
    await _feed(loop, [speech_frame()] * 4 + [silence_frame()] * 3)
    assert runtime.utterances == []
