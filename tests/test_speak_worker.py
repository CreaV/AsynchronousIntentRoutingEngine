from __future__ import annotations

import asyncio

from air_engine.edge.runtime import HomeDeviceRuntime


class BlockingTts:
    """TTS stub whose playback blocks until released, like real audio output."""

    def __init__(self) -> None:
        self.started: list[str] = []
        self.finished: list[str] = []
        self.interrupted = False
        self.release = asyncio.Event()

    async def speak(self, text: str) -> None:
        self.started.append(text)
        await self.release.wait()
        self.finished.append(text)

    async def interrupt(self) -> None:
        self.interrupted = True
        self.release.set()


def _runtime(tts) -> HomeDeviceRuntime:
    return HomeDeviceRuntime(gateway_url="ws://x", home_assistant=object(), tts=tts)


async def test_speak_text_does_not_block_caller():
    tts = BlockingTts()
    runtime = _runtime(tts)

    # Returns immediately even though playback hasn't finished; a synchronous
    # speak here would deadlock this test.
    await asyncio.wait_for(runtime.speak_text("第一句"), timeout=1.0)
    assert runtime.is_local_tts_busy is True

    tts.release.set()
    await asyncio.wait_for(runtime._speak_queue.join(), timeout=1.0)
    assert tts.finished == ["第一句"]
    assert runtime.is_local_tts_busy is False


async def test_barge_in_drops_queued_texts():
    tts = BlockingTts()
    runtime = _runtime(tts)

    await runtime.speak_text("第一句")
    await runtime.speak_text("第二句")
    await runtime.speak_text("第三句")

    # Wait until the worker starts playing the first text.
    for _ in range(100):
        if tts.started:
            break
        await asyncio.sleep(0.01)
    assert tts.started == ["第一句"]

    await runtime.interrupt_local_tts()
    assert tts.interrupted is True

    await asyncio.wait_for(runtime._speak_queue.join(), timeout=1.0)
    # The queued texts were dropped; only the interrupted one ever started.
    assert tts.started == ["第一句"]


async def test_vad_barge_in_interrupts_playing_tts():
    tts = BlockingTts()
    runtime = _runtime(tts)
    runtime.barge_in_min_speech_frames = 2

    await runtime.speak_text("正在播报的长句")
    for _ in range(100):
        if runtime._is_playing_local_tts:
            break
        await asyncio.sleep(0.01)

    # Sustained speech during playback triggers barge-in via the VAD path.
    await runtime.handle_vad_frame(True)
    await runtime.handle_vad_frame(True)

    assert tts.interrupted is True
    await asyncio.wait_for(runtime._speak_queue.join(), timeout=1.0)
