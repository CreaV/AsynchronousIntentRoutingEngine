from __future__ import annotations

from types import SimpleNamespace

from air_engine.edge.tts.chunker import split_speech_chunks
from air_engine.edge.tts.sherpa_onnx_tts import SherpaOnnxTts, _resample


def test_chunker_splits_on_sentence_punctuation():
    chunks = split_speech_chunks("第一句。第二句！第三句？")
    assert chunks == ["第一句。", "第二句！", "第三句？"]


def test_chunker_caps_long_runons():
    text = "啊" * 100
    chunks = split_speech_chunks(text, max_chars=40)
    assert len(chunks) == 3
    assert all(len(chunk) <= 40 for chunk in chunks)


def test_chunker_empty():
    assert split_speech_chunks("   ") == []


def test_resample_changes_length_by_rate_ratio():
    # 16000 -> 48000 should triple the sample count (so playback isn't 3x fast).
    samples = [0.0] * 1600
    out = _resample(samples, 16000, 48000)
    assert len(out) == 4800


def test_resample_noop_when_rates_match():
    samples = [0.1, 0.2, 0.3]
    out = _resample(samples, 16000, 16000)
    assert len(out) == 3


def test_resample_preserves_tone_frequency():
    # A 440 Hz tone upsampled 16k -> 48k must still be a 440 Hz tone: the
    # band-limited resampler should not shift or alias the fundamental.
    import numpy as np

    src_rate, dst_rate, tone_hz = 16000, 48000, 440.0
    t = np.arange(src_rate) / src_rate  # 1 second
    samples = np.sin(2 * np.pi * tone_hz * t).astype(np.float32)

    out = np.asarray(_resample(samples, src_rate, dst_rate))

    spectrum = np.abs(np.fft.rfft(out * np.hanning(out.size)))
    peak_hz = np.argmax(spectrum) * dst_rate / out.size
    assert abs(peak_hz - tone_hz) < 2.0


class FakeStream:
    def __init__(self) -> None:
        self.writes: list[bytes] = []
        self.aborted = False
        self.drained = False
        self.on_write = None

    async def write(self, pcm: bytes) -> None:
        self.writes.append(pcm)
        if self.on_write is not None:
            await self.on_write()

    async def abort(self) -> None:
        self.aborted = True

    async def wait_until_drained(self, *args, **kwargs) -> None:
        self.drained = True


def _tts_with_fake_stream(monkeypatch, fake):
    tts = SherpaOnnxTts(output=SimpleNamespace(device="default"))

    async def fake_synth(text):
        return (b"\x00\x00", 16000)

    def ensure_stream(sample_rate):
        tts._stream = fake  # mirror the real method so interrupt()/drain see it
        return fake

    monkeypatch.setattr(tts, "synthesize_pcm", fake_synth)
    monkeypatch.setattr(tts, "_ensure_stream", ensure_stream)
    return tts


async def test_speak_streams_each_chunk(monkeypatch):
    fake = FakeStream()
    tts = _tts_with_fake_stream(monkeypatch, fake)

    await tts.speak("第一句。第二句。第三句。")

    assert len(fake.writes) == 3
    assert fake.drained is True
    assert fake.aborted is False


async def test_interrupt_mid_stream_stops_playback(monkeypatch):
    fake = FakeStream()
    tts = _tts_with_fake_stream(monkeypatch, fake)

    async def barge_in():
        await tts.interrupt()

    fake.on_write = barge_in  # first chunk playback triggers a barge-in

    await tts.speak("第一句。第二句。第三句。")

    # Only the first chunk was written; the rest were skipped after interrupt.
    assert len(fake.writes) == 1
    assert fake.aborted is True
    assert fake.drained is False
