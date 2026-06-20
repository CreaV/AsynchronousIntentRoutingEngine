from __future__ import annotations

import argparse
import asyncio
import base64
import os
import time
from typing import Any

from air_engine.common.asr import AsrResult
from air_engine.common.env import load_env_file
from air_engine.common.protocol import ServerEventType
from air_engine.edge.asr import FasterWhisperAsr, MockAsr, SherpaOnnxAsr
from air_engine.edge.audio.alsa_io import AlsaPcmInput, StreamingAlsaPcmOutput, pcm_rms
from air_engine.edge.audio.silero_vad import SileroVadDetector
from air_engine.edge.audio.vad import EnergyVadDetector, WebRtcVadDetector
from air_engine.edge.runtime import AudioLoopConfig, EdgeAudioLoop, HomeDeviceRuntime
from air_engine.edge.speaker import SpeakerVerifier
from air_engine.edge.tts import ConsoleTts, SherpaOnnxTts
from air_engine.edge.wake import (
    DisabledWakeWordDetector,
    ManualWakeWordDetector,
    OpenWakeWordDetector,
    PorcupineWakeWordDetector,
)


class DevHomeDeviceRuntime(HomeDeviceRuntime):
    def __init__(
        self,
        *args,
        max_utterances: int | None = None,
        post_utterance_wait_seconds: float = 8.0,
        cloud_idle_seconds: float = 1.5,
        cloud_reply_timeout_seconds: float = 45.0,
        audio_output: StreamingAlsaPcmOutput | None = None,
        speak_cloud_text: bool = True,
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
        self.speak_cloud_text = speak_cloud_text
        self.print_events = print_events
        self.print_route = print_route
        self.barge_in_enabled = barge_in_enabled
        self.utterance_count = 0
        self.cloud_audio_bytes = 0
        self.cloud_payload_started = False
        self.last_cloud_payload_at: float | None = None
        self.local_tts_active = False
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
        if self.local_tts_active:
            return False
        return self.audio_output is None or self.audio_output.buffered_seconds <= 0.25

    async def handle_vad_frame(self, is_speech: bool) -> None:
        if self.barge_in_enabled:
            await super().handle_vad_frame(is_speech)
            return
        self.vad.update(is_speech)

    async def handle_asr_result(self, result: AsrResult) -> None:
        print(
            "[asr:meta] "
            f"source={result.source} language={result.language} "
            f"lang_prob={_format_float(result.language_probability)} "
            f"confidence={_format_float(result.confidence)} "
            f"duration={_format_float(result.duration_seconds)}"
        )
        if self._should_send_audio_to_cloud(result):
            print("[asr:fallback] low-confidence edge ASR; sending original audio to cloud")

    async def handle_wake_detected(self) -> None:
        print(f"[wake] detected mode={self.wake_session.mode.value}")

    async def handle_wake_sleep(self) -> None:
        print("[wake] idle timeout; sleeping")
        await super().handle_wake_sleep()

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
            text = str(event.get("text", "") or "")
            print(f"[cloud:text] {text}")
            if self.speak_cloud_text and text:
                await self._speak_cloud_text(text)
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

    async def _speak_cloud_text(self, text: str) -> None:
        self.local_tts_active = True
        self._is_playing_local_tts = True
        print("[edge:tts] start")
        try:
            await self.tts.speak(text)
            print("[edge:tts] done")
        except Exception as exc:
            print(f"[edge:tts:error] {exc}")
        finally:
            self.last_cloud_payload_at = time.monotonic()
            self.local_tts_active = False
            self._is_playing_local_tts = False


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
        return (await self.transcribe_result(audio_chunks)).text

    async def transcribe_result(self, audio_chunks: list[bytes]) -> AsrResult:
        transcribe_result_fn = getattr(self.asr, "transcribe_result", None)
        if callable(transcribe_result_fn):
            result = await transcribe_result_fn(audio_chunks)
        else:
            result = AsrResult(text=await self.asr.transcribe(audio_chunks))
        print(f"[asr:text] {result.text}")
        return result


class AlwaysWakeWordDetector:
    def detect(self, pcm_frame: bytes, sample_rate: int) -> bool:
        return True


async def main() -> None:
    load_env_file()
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
        tts=build_tts(args),
        vad_detector=build_vad(args),
        cloud_fallback_enabled=not args.no_cloud_fallback,
        wake_idle_timeout_seconds=args.conversation_idle_seconds,
        edge_sample_rate=args.sample_rate,
        asr_cloud_fallback_enabled=args.asr_cloud_fallback,
        asr_cloud_fallback_confidence=args.asr_cloud_fallback_confidence,
        asr_cloud_fallback_min_chars=args.asr_cloud_fallback_min_chars,
        max_utterances=args.max_utterances,
        post_utterance_wait_seconds=args.post_utterance_wait_seconds,
        cloud_idle_seconds=args.cloud_idle_seconds,
        cloud_reply_timeout_seconds=args.cloud_reply_timeout_seconds,
        audio_output=output,
        speak_cloud_text=args.speak_cloud_text,
        print_events=not args.quiet_cloud_events,
        print_route=not args.quiet_route,
        barge_in_enabled=args.barge_in,
        barge_in_min_speech_frames=args.barge_in_min_frames,
        speaker_verifier=build_speaker_verifier(args),
    )
    wake = build_wake(args)
    if args.wake_mode == "always":
        runtime.wake_session.wake(chitchat=args.conversation_mode == "continuous")
    loop = EdgeAudioLoop(
        runtime,
        wake_word_detector=wake,
        config=AudioLoopConfig(
            sample_rate=args.sample_rate,
            frame_duration_ms=args.frame_ms,
            end_silence_ms=args.end_silence_ms,
            max_utterance_ms=args.max_utterance_ms,
            min_speech_onset_frames=args.min_speech_onset_frames,
            min_utterance_ms=args.min_utterance_ms,
        ),
    )

    print(
        f"input={args.input_device} vad={args.vad} asr={args.asr} "
        f"wake={args.wake_mode} conversation={args.conversation_mode}"
    )
    if args.wake_mode == "manual" and args.manual_wake:
        print("manual wake armed; speak after this line")
    elif args.wake_mode == "always":
        print("always-awake mode; speak after this line")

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


def build_speaker_verifier(args: argparse.Namespace):
    if not args.speaker_verify and not args.speaker_primary_lock:
        return None
    verifier = SpeakerVerifier.from_env(sample_rate=args.sample_rate)
    if args.speaker_threshold is not None:
        verifier.threshold = args.speaker_threshold
    if args.speaker_primary_lock:
        # Lock the first speaker of each session as primary; ignore the static
        # enrolled profile so no enrollment is needed.
        verifier.dynamic = True
        verifier.profile_path = None
    return verifier


def build_vad(args: argparse.Namespace):
    if args.vad == "energy":
        detector = EnergyVadDetector(rms_threshold=args.rms_threshold)
    elif args.vad == "silero":
        detector = SileroVadDetector.from_env(sample_rate=args.sample_rate)
    else:
        detector = WebRtcVadDetector(aggressiveness=args.webrtc_aggressiveness)

    if args.vad_debug:
        return DebugVadDetector(detector, log_every_frames=args.vad_debug_every)
    return detector


def build_asr(args: argparse.Namespace):
    if args.asr == "mock":
        asr = MockAsr(fixed_text=args.mock_text)
    elif args.asr == "sherpa-onnx":
        asr = SherpaOnnxAsr.from_env(sample_rate=args.sample_rate)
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


def build_wake(args: argparse.Namespace):
    if args.wake_mode == "disabled":
        return DisabledWakeWordDetector()
    if args.wake_mode == "always":
        return AlwaysWakeWordDetector()
    if args.wake_mode == "manual":
        return ManualWakeWordDetector(armed=args.manual_wake)
    if args.wake_mode == "openwakeword":
        if not args.openwakeword_model:
            raise SystemExit("--openwakeword-model is required when --wake-mode openwakeword")
        return OpenWakeWordDetector(
            wakeword_models=args.openwakeword_model,
            threshold=args.openwakeword_threshold,
            inference_framework=args.openwakeword_framework,
        )
    if args.wake_mode == "porcupine":
        access_key = args.porcupine_access_key or os.getenv("PORCUPINE_ACCESS_KEY")
        if not access_key:
            raise SystemExit("--porcupine-access-key or PORCUPINE_ACCESS_KEY is required")
        return PorcupineWakeWordDetector(
            access_key=access_key,
            keyword_paths=args.porcupine_keyword_path or None,
            keywords=args.porcupine_keyword or None,
        )
    raise SystemExit(f"Unsupported wake mode: {args.wake_mode}")


def build_tts(args: argparse.Namespace):
    if args.edge_tts == "console":
        return ConsoleTts()
    if args.edge_tts == "sherpa-onnx":
        return SherpaOnnxTts.from_env(
            output_device=args.output_device,
            output_sample_rate=args.edge_output_rate,
        )
    raise SystemExit(f"Unsupported edge TTS backend: {args.edge_tts}")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run the edge voice loop on this PC.")
    parser.add_argument("--input-device", default="plughw:CARD=USB,DEV=0")
    parser.add_argument("--output-device", default="default")
    parser.add_argument("--output-sample-rate", type=int, default=24000)
    parser.add_argument("--sample-rate", type=int, default=16000)
    parser.add_argument("--frame-ms", type=int, default=20)
    parser.add_argument("--end-silence-ms", type=int, default=700)
    parser.add_argument("--max-utterance-ms", type=int, default=12_000)
    parser.add_argument("--min-speech-onset-frames", type=int, default=3)
    parser.add_argument("--min-utterance-ms", type=int, default=200)
    parser.add_argument("--conversation-mode", choices=["single", "continuous"], default="single")
    parser.add_argument("--conversation-idle-seconds", type=float, default=45.0)
    parser.add_argument(
        "--wake-mode",
        choices=["manual", "always", "disabled", "openwakeword", "porcupine"],
        default="manual",
    )
    parser.add_argument("--manual-wake", action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument("--max-utterances", type=int, default=None)
    parser.add_argument("--post-utterance-wait-seconds", type=float, default=0.5)
    parser.add_argument("--cloud-idle-seconds", type=float, default=1.5)
    parser.add_argument("--cloud-reply-timeout-seconds", type=float, default=45.0)
    parser.add_argument("--max-seconds", type=float, default=None)
    parser.add_argument("--gateway-url", default="ws://127.0.0.1:8000/ws")
    parser.add_argument("--no-cloud-fallback", action="store_true")
    parser.add_argument("--play-cloud-audio", action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument("--edge-tts", choices=["console", "sherpa-onnx"], default="console")
    parser.add_argument(
        "--edge-output-rate",
        type=int,
        default=None,
        help="Resample edge TTS to this rate (e.g. 48000 for Jabra USB).",
    )
    parser.add_argument("--speak-cloud-text", action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument("--quiet-cloud-events", action="store_true")
    parser.add_argument("--quiet-route", action="store_true")
    parser.add_argument("--barge-in", action=argparse.BooleanOptionalAction, default=False)
    parser.add_argument("--barge-in-min-frames", type=int, default=5)
    parser.add_argument("--speaker-verify", action=argparse.BooleanOptionalAction, default=False)
    parser.add_argument("--speaker-primary-lock", action=argparse.BooleanOptionalAction, default=False)
    parser.add_argument("--speaker-threshold", type=float, default=None)

    parser.add_argument("--vad", choices=["energy", "webrtc", "silero"], default="energy")
    parser.add_argument("--rms-threshold", type=int, default=800)
    parser.add_argument("--webrtc-aggressiveness", type=int, default=2)
    parser.add_argument("--vad-debug", action="store_true")
    parser.add_argument("--vad-debug-every", type=int, default=25)

    parser.add_argument("--asr", choices=["mock", "faster-whisper", "sherpa-onnx"], default="mock")
    parser.add_argument("--asr-cloud-fallback", action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument("--asr-cloud-fallback-confidence", type=float, default=0.6)
    parser.add_argument("--asr-cloud-fallback-min-chars", type=int, default=1)
    parser.add_argument("--print-asr", action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument("--mock-text", default="打开客厅灯")
    parser.add_argument("--whisper-model", default="tiny")
    parser.add_argument("--whisper-device", default="cpu")
    parser.add_argument("--whisper-compute-type", default="int8")
    parser.add_argument("--language", default="zh")
    parser.add_argument("--openwakeword-model", action="append", default=[])
    parser.add_argument("--openwakeword-threshold", type=float, default=0.5)
    parser.add_argument("--openwakeword-framework", default="onnx")
    parser.add_argument("--porcupine-access-key", default=None)
    parser.add_argument("--porcupine-keyword-path", action="append", default=[])
    parser.add_argument("--porcupine-keyword", action="append", default=[])
    args = parser.parse_args()

    if not args.manual_wake and args.wake_mode == "manual":
        args.wake_mode = "disabled"
    if args.conversation_mode == "single" and args.max_utterances is None:
        args.max_utterances = 1
    return args


def _format_float(value: float | None) -> str:
    if value is None:
        return "n/a"
    return f"{value:.2f}"


if __name__ == "__main__":
    asyncio.run(main())
