from __future__ import annotations

import argparse
import asyncio
import base64
import time
from typing import Any

from air_engine.edge.asr import FasterWhisperAsr, MockAsr
from air_engine.common.protocol import ServerEventType
from air_engine.edge.audio.alsa_io import AlsaPcmInput, StreamingAlsaPcmOutput, pcm_rms
from air_engine.edge.audio.vad import EnergyVadDetector, WebRtcVadDetector
from air_engine.edge.runtime import AudioLoopConfig, EdgeAudioLoop, HomeDeviceRuntime
from air_engine.edge.wake import ManualWakeWordDetector


class DevHomeDeviceRuntime(HomeDeviceRuntime):
    def __init__(
        self,
        *args,
        max_utterances: int | None = None,
        post_utterance_wait_seconds: float = 8.0,
        cloud_idle_seconds: float = 1.5,
        cloud_reply_timeout_seconds: float = 45.0,
        audio_output: StreamingAlsaPcmOutput | None = None,
        print_events: bool = True,
        print_route: bool = True,
        barge_in_enabled: bool = False,
        **kwargs,
    ) -> None:
        super().__init__(*args, **kwargs)
        self.max_utterances = max_utterances
        self.post_utterance_wait_seconds = post_utterance_wait_seconds
        self.cloud_idle_seconds = cloud_idle_seconds
        self.cloud_reply_timeout_seconds = cloud_reply_timeout_seconds
        self.audio_output = audio_output
        self.print_events = print_events
        self.print_route = print_route
        self.barge_in_enabled = barge_in_enabled
        self.utterance_count = 0
        self.cloud_audio_bytes = 0
        self.cloud_payload_started = False
        self.last_cloud_payload_at: float | None = None
        self.done = asyncio.Event()

    async def handle_utterance(self, audio_chunks: list[bytes]) -> None:
        if self.max_utterances is not None and self.utterance_count >= self.max_utterances:
            return

        self.utterance_count += 1
        print(f"[utterance] chunks={len(audio_chunks)}")
        await super().handle_utterance(audio_chunks)
        if self.max_utterances is not None and self.utterance_count >= self.max_utterances:
            asyncio.create_task(self._finish_after_cloud_reply_window())

    async def _finish_after_cloud_reply_window(self) -> None:
        started_at = time.monotonic()
        await asyncio.sleep(self.post_utterance_wait_seconds)
        while True:
            now = time.monotonic()
            if now - started_at >= self.cloud_reply_timeout_seconds:
                print("[cloud:wait] reply timeout reached")
                break
            if self.cloud_payload_started and self.last_cloud_payload_at is not None:
                idle_seconds = now - self.last_cloud_payload_at
                if idle_seconds >= self.cloud_idle_seconds and self._playback_drained():
                    break
            await asyncio.sleep(0.1)
        self.done.set()

    def _playback_drained(self) -> bool:
        return self.audio_output is None or self.audio_output.buffered_seconds <= 0.25

    async def handle_vad_frame(self, is_speech: bool) -> None:
        if self.barge_in_enabled:
            await super().handle_vad_frame(is_speech)
            return
        self.vad.update(is_speech)

    async def handle_route_decision(self, text, intent, request) -> None:
        if not self.print_route:
            return
        print(
            "[route] "
            f"intent={intent.name} confidence={intent.confidence:.2f} "
            f"target={request.target.value} domain={request.domain.value} action={request.action}"
        )
        if request.arguments:
            print(f"[route:args] {request.arguments}")

    async def handle_server_event(self, event: dict[str, Any]) -> None:
        event_type = event.get("type")
        if event_type in {
            ServerEventType.RESPONSE_TEXT_DELTA,
            ServerEventType.RESPONSE_AUDIO_DELTA,
        }:
            self.cloud_payload_started = True
            self.last_cloud_payload_at = time.monotonic()

        if event_type == ServerEventType.RESPONSE_TEXT_DELTA:
            print(f"[cloud:text] {event.get('text', '')}")
            return

        if event_type == ServerEventType.TOOL_CALL:
            print(f"[cloud:tool] {event.get('tool_calls', [])}")
            return

        if event_type == ServerEventType.TOOL_RESULT:
            print(f"[cloud:tool_result] {event.get('tool_results', [])}")
            return

        if event_type == ServerEventType.ERROR:
            print(f"[cloud:error] {event.get('error', event)}")
            return

        if event_type == ServerEventType.RESPONSE_AUDIO_DELTA:
            audio = event.get("audio")
            if isinstance(audio, str) and self.audio_output is not None:
                pcm = base64.b64decode(audio)
                self.cloud_audio_bytes += len(pcm)
                if self.cloud_audio_bytes == len(pcm):
                    print("[cloud:audio] first chunk")
                try:
                    await self.audio_output.write(pcm)
                except (BrokenPipeError, ConnectionResetError) as exc:
                    print(f"[audio:error] playback pipe closed: {exc}")
            await super().handle_server_event(event)
            return

        if self.print_events:
            print(f"[cloud:event] {event}")
        await super().handle_server_event(event)


class DebugVadDetector:
    def __init__(self, detector, log_every_frames: int = 25) -> None:
        self.detector = detector
        self.log_every_frames = max(1, log_every_frames)
        self.frame_count = 0
        self.last_is_speech: bool | None = None

    def is_speech(self, pcm_frame: bytes, sample_rate: int) -> bool:
        self.frame_count += 1
        is_speech = self.detector.is_speech(pcm_frame, sample_rate)
        changed = self.last_is_speech is None or is_speech != self.last_is_speech
        if changed or self.frame_count % self.log_every_frames == 0:
            print(
                f"[vad] frame={self.frame_count} rms={pcm_rms(pcm_frame):05d} "
                f"speech={is_speech}"
            )
        self.last_is_speech = is_speech
        return is_speech


class PrintingAsr:
    def __init__(self, asr) -> None:
        self.asr = asr

    async def transcribe(self, audio_chunks: list[bytes]) -> str:
        text = await self.asr.transcribe(audio_chunks)
        print(f"[asr:text] {text}")
        return text


async def main() -> None:
    args = parse_args()
    mic = AlsaPcmInput(
        device=args.input_device,
        sample_rate=args.sample_rate,
        frame_duration_ms=args.frame_ms,
    )
    output = (
        StreamingAlsaPcmOutput(
            device=args.output_device,
            sample_rate=args.output_sample_rate,
        )
        if args.play_cloud_audio
        else None
    )
    runtime = DevHomeDeviceRuntime(
        gateway_url=args.gateway_url,
        asr=build_asr(args),
        vad_detector=build_vad(args),
        cloud_fallback_enabled=not args.no_cloud_fallback,
        max_utterances=args.max_utterances,
        post_utterance_wait_seconds=args.post_utterance_wait_seconds,
        cloud_idle_seconds=args.cloud_idle_seconds,
        cloud_reply_timeout_seconds=args.cloud_reply_timeout_seconds,
        audio_output=output,
        print_events=not args.quiet_cloud_events,
        print_route=not args.quiet_route,
        barge_in_enabled=args.barge_in,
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

    await runtime.gateway.start_receiving(runtime.handle_server_event)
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
        await runtime.gateway.close()
        await mic.close()
        if output:
            await output.close()
        if runtime.cloud_audio_bytes:
            print(f"[cloud:audio] total_bytes={runtime.cloud_audio_bytes}")


def build_vad(args: argparse.Namespace):
    if args.vad == "energy":
        detector = EnergyVadDetector(rms_threshold=args.rms_threshold)
    else:
        detector = WebRtcVadDetector(aggressiveness=args.webrtc_aggressiveness)

    if args.vad_debug:
        return DebugVadDetector(detector, log_every_frames=args.vad_debug_every)
    return detector


def build_asr(args: argparse.Namespace):
    if args.asr == "mock":
        asr = MockAsr(fixed_text=args.mock_text)
    else:
        asr = FasterWhisperAsr(
            model_size_or_path=args.whisper_model,
            device=args.whisper_device,
            compute_type=args.whisper_compute_type,
            language=args.language,
            sample_rate=args.sample_rate,
        )

    if args.print_asr:
        return PrintingAsr(asr)
    return asr


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run the edge voice loop on this PC.")
    parser.add_argument("--input-device", default="plughw:CARD=USB,DEV=0")
    parser.add_argument("--output-device", default="default")
    parser.add_argument("--output-sample-rate", type=int, default=24000)
    parser.add_argument("--sample-rate", type=int, default=16000)
    parser.add_argument("--frame-ms", type=int, default=20)
    parser.add_argument("--end-silence-ms", type=int, default=700)
    parser.add_argument("--max-utterance-ms", type=int, default=12_000)
    parser.add_argument("--manual-wake", action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument("--max-utterances", type=int, default=1)
    parser.add_argument("--post-utterance-wait-seconds", type=float, default=0.5)
    parser.add_argument("--cloud-idle-seconds", type=float, default=1.5)
    parser.add_argument("--cloud-reply-timeout-seconds", type=float, default=45.0)
    parser.add_argument("--max-seconds", type=float, default=60.0)
    parser.add_argument("--gateway-url", default="ws://127.0.0.1:8000/ws")
    parser.add_argument("--no-cloud-fallback", action="store_true")
    parser.add_argument("--play-cloud-audio", action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument("--quiet-cloud-events", action="store_true")
    parser.add_argument("--quiet-route", action="store_true")
    parser.add_argument("--barge-in", action=argparse.BooleanOptionalAction, default=False)

    parser.add_argument("--vad", choices=["energy", "webrtc"], default="energy")
    parser.add_argument("--rms-threshold", type=int, default=800)
    parser.add_argument("--webrtc-aggressiveness", type=int, default=2)
    parser.add_argument("--vad-debug", action="store_true")
    parser.add_argument("--vad-debug-every", type=int, default=25)

    parser.add_argument("--asr", choices=["mock", "faster-whisper"], default="mock")
    parser.add_argument("--print-asr", action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument("--mock-text", default="打开客厅灯")
    parser.add_argument("--whisper-model", default="tiny")
    parser.add_argument("--whisper-device", default="cpu")
    parser.add_argument("--whisper-compute-type", default="int8")
    parser.add_argument("--language", default="zh")
    return parser.parse_args()


if __name__ == "__main__":
    asyncio.run(main())
