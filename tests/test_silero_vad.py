from __future__ import annotations

from air_engine.edge.audio.silero_vad import SileroVadDetector


class FakeVad:
    def __init__(self, result: bool) -> None:
        self.result = result
        self.received = None

    def accept_waveform(self, samples) -> None:
        self.received = samples

    def is_speech_detected(self) -> bool:
        return self.result


def test_silero_maps_speech(monkeypatch):
    detector = SileroVadDetector(model="m")
    fake = FakeVad(True)
    monkeypatch.setattr(detector, "_get_vad", lambda: fake)
    assert detector.is_speech(b"\x10\x00" * 320, 16000) is True
    assert fake.received is not None  # PCM was forwarded to the VAD


def test_silero_maps_non_speech(monkeypatch):
    detector = SileroVadDetector(model="m")
    monkeypatch.setattr(detector, "_get_vad", lambda: FakeVad(False))
    assert detector.is_speech(b"\x10\x00" * 320, 16000) is False


def test_silero_empty_frame_is_silence():
    detector = SileroVadDetector(model="m")
    assert detector.is_speech(b"", 16000) is False
