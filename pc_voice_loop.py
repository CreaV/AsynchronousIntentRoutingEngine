from __future__ import annotations

import argparse
import asyncio

from air_engine.edge.asr import FasterWhisperAsr, MockAsr
from air_engine.edge.audio.alsa_io import AlsaPcmInput
from air_engine.edge.audio.vad import EnergyVadDetector, WebRtcVadDetector
from air_engine.edge.runtime import AudioLoopConfig, EdgeAudioLoop, HomeDeviceRuntime
from air_engine.edge.wake import ManualWakeWordDetector


class DevHomeDeviceRuntime(HomeDeviceRuntime):
    def __init__(self, *args, max_utterances: int | None = None, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.max_utterances = max_utterances
        self.utterance_count = 0
        self.done = asyncio.Event()

    async def handle_utterance(self, audio_chunks: list[bytes]) -> None:
        self.utterance_count += 1
        print(f"[utterance] chunks={len(audio_chunks)}")
        await super().handle_utterance(audio_chunks)
        if self.max_utterances is not None and self.utterance_count >= self.max_utterances:
            self.done.set()


async def main() -> None:
    args = parse_args()
    mic = AlsaPcmInput(
        device=args.input_device,
        sample_rate=args.sample_rate,
        frame_duration_ms=args.frame_ms,
    )
    runtime = DevHomeDeviceRuntime(
        gateway_url=args.gateway_url,
        asr=build_asr(args),
        vad_detector=build_vad(args),
        cloud_fallback_enabled=not args.no_cloud_fallback,
        max_utterances=args.max_utterances,
    )
    wake = ManualWakeWordDetector(armed=args.manual_wake)
    loop = EdgeAudioLoop(
        runtime,
        wake_word_detector=wake,
        config=AudioLoopConfig(
            sample_rate=args.sample_rate,
            frame_duration_ms=args.frame_ms,
            end_silence_ms=args.end_silence_ms,
            max_utterance_ms=args.max_utterance_ms,
        ),
    )

    print(f"input={args.input_device} vad={args.vad} asr={args.asr}")
    if args.manual_wake:
        print("manual wake armed; speak after this line")

    loop_task = asyncio.create_task(loop.run(mic.frames()))
    done_task = asyncio.create_task(runtime.done.wait())
    wait_tasks = {loop_task, done_task}
    timeout_task = None
    if args.max_seconds is not None:
        timeout_task = asyncio.create_task(asyncio.sleep(args.max_seconds))
        wait_tasks.add(timeout_task)

    try:
        await asyncio.wait(
            wait_tasks,
            return_when=asyncio.FIRST_COMPLETED,
        )
    finally:
        loop_task.cancel()
        done_task.cancel()
        if timeout_task:
            timeout_task.cancel()
        await mic.close()


def build_vad(args: argparse.Namespace):
    if args.vad == "energy":
        return EnergyVadDetector(rms_threshold=args.rms_threshold)
    return WebRtcVadDetector(aggressiveness=args.webrtc_aggressiveness)


def build_asr(args: argparse.Namespace):
    if args.asr == "mock":
        return MockAsr(fixed_text=args.mock_text)

    return FasterWhisperAsr(
        model_size_or_path=args.whisper_model,
        device=args.whisper_device,
        compute_type=args.whisper_compute_type,
        language=args.language,
        sample_rate=args.sample_rate,
    )


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run the edge voice loop on this PC.")
    parser.add_argument("--input-device", default="plughw:CARD=USB,DEV=0")
    parser.add_argument("--sample-rate", type=int, default=16000)
    parser.add_argument("--frame-ms", type=int, default=20)
    parser.add_argument("--end-silence-ms", type=int, default=700)
    parser.add_argument("--max-utterance-ms", type=int, default=12_000)
    parser.add_argument("--manual-wake", action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument("--max-utterances", type=int, default=1)
    parser.add_argument("--max-seconds", type=float, default=20.0)
    parser.add_argument("--gateway-url", default="ws://127.0.0.1:8000/ws")
    parser.add_argument("--no-cloud-fallback", action="store_true")

    parser.add_argument("--vad", choices=["energy", "webrtc"], default="webrtc")
    parser.add_argument("--rms-threshold", type=int, default=500)
    parser.add_argument("--webrtc-aggressiveness", type=int, default=2)

    parser.add_argument("--asr", choices=["mock", "faster-whisper"], default="mock")
    parser.add_argument("--mock-text", default="打开客厅灯")
    parser.add_argument("--whisper-model", default="tiny")
    parser.add_argument("--whisper-device", default="cpu")
    parser.add_argument("--whisper-compute-type", default="int8")
    parser.add_argument("--language", default="zh")
    return parser.parse_args()


if __name__ == "__main__":
    asyncio.run(main())
