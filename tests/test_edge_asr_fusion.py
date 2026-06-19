from __future__ import annotations

from air_engine.common.asr import AsrResult
from air_engine.edge.asr import SherpaOnnxAsr
from air_engine.edge.runtime import HomeDeviceRuntime


def _runtime(**kwargs) -> HomeDeviceRuntime:
    return HomeDeviceRuntime(gateway_url="ws://x", home_assistant=object(), **kwargs)


# --- SenseVoice adapter result shape (no model needed) ---

async def test_sherpa_asr_empty_audio_is_unreliable():
    asr = SherpaOnnxAsr(model="m", tokens="t")
    result = await asr.transcribe_result([])
    assert result.text == ""
    assert result.confidence == 0.0
    assert result.source == "sherpa-onnx"


async def test_sherpa_asr_nonempty_is_trusted(monkeypatch):
    asr = SherpaOnnxAsr(model="m", tokens="t")
    monkeypatch.setattr(asr, "_transcribe", lambda pcm: "打开客厅灯")
    result = await asr.transcribe_result([b"\x01\x00" * 1600])
    assert result.text == "打开客厅灯"
    assert result.confidence == 0.9


# --- edge-cloud fusion decision ---

def test_fusion_empty_text_goes_to_cloud_audio():
    runtime = _runtime()
    assert runtime._should_send_audio_to_cloud(AsrResult(text="", confidence=0.9)) is True


def test_fusion_low_confidence_goes_to_cloud_audio():
    runtime = _runtime(asr_cloud_fallback_confidence=0.6)
    assert runtime._should_send_audio_to_cloud(AsrResult(text="开灯", confidence=0.3)) is True


def test_fusion_high_confidence_text_is_trusted():
    runtime = _runtime(asr_cloud_fallback_confidence=0.6)
    assert runtime._should_send_audio_to_cloud(AsrResult(text="开灯", confidence=0.9)) is False


def test_fusion_can_be_disabled():
    runtime = _runtime(asr_cloud_fallback_enabled=False)
    assert runtime._should_send_audio_to_cloud(AsrResult(text="", confidence=0.0)) is False


# --- barge-in debounce ---

async def test_barge_in_requires_sustained_speech():
    runtime = _runtime(barge_in_min_speech_frames=3)
    runtime._is_playing_local_tts = True

    await runtime.handle_vad_frame(True)
    await runtime.handle_vad_frame(True)
    # Not enough consecutive speech frames yet -> still playing.
    assert runtime._is_playing_local_tts is True

    await runtime.handle_vad_frame(True)
    # Third consecutive speech frame -> barge-in fires.
    assert runtime._is_playing_local_tts is False


async def test_barge_in_counter_resets_on_silence():
    runtime = _runtime(barge_in_min_speech_frames=3)
    runtime._is_playing_local_tts = True

    await runtime.handle_vad_frame(True)
    await runtime.handle_vad_frame(True)
    await runtime.handle_vad_frame(False)  # silence resets the counter
    await runtime.handle_vad_frame(True)
    await runtime.handle_vad_frame(True)
    # Only 2 consecutive after reset -> no barge-in.
    assert runtime._is_playing_local_tts is True
