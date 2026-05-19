from __future__ import annotations

import argparse
import asyncio
import base64
import json
import shutil
import subprocess
import time
from typing import Any

import websockets

from air_engine.common.protocol import ServerEventType
from air_engine.edge.audio.alsa_io import StreamingAlsaPcmOutput


async def main() -> None:
    args = parse_args()
    if args.play_audio:
        validate_output_device(args.output_device, args.output_sample_rate)
    output = (
        StreamingAlsaPcmOutput(
            device=args.output_device,
            sample_rate=args.output_sample_rate,
        )
        if args.play_audio
        else None
    )
    audio_bytes = 0
    last_cloud_payload_at: float | None = None
    cloud_payload_started = False
    started_at = time.monotonic()

    try:
        async with websockets.connect(args.gateway_url) as websocket:
            await websocket.send(
                json.dumps(
                    {
                        "type": "session.update",
                        "context": _session_context(args),
                    }
                )
            )
            await websocket.send(
                json.dumps(
                    {
                        "type": "input_text_buffer.commit",
                        "text": args.text,
                    }
                )
            )
            print(f"[text] {args.text}")

            while True:
                now = time.monotonic()
                if now - started_at >= args.timeout_seconds:
                    print("[cloud:wait] timeout reached")
                    break
                if (
                    cloud_payload_started
                    and last_cloud_payload_at is not None
                    and now - last_cloud_payload_at >= args.idle_seconds
                    and _playback_drained(output, args.playback_drain_safety_seconds)
                ):
                    break

                try:
                    raw_message = await asyncio.wait_for(
                        websocket.recv(),
                        timeout=min(0.5, args.timeout_seconds),
                    )
                except asyncio.TimeoutError:
                    continue

                event = json.loads(raw_message)
                if event.get("type") in {
                    ServerEventType.RESPONSE_TEXT_DELTA,
                    ServerEventType.RESPONSE_AUDIO_DELTA,
                }:
                    cloud_payload_started = True
                    last_cloud_payload_at = time.monotonic()
                audio_bytes += await handle_cloud_event(event, output, args.quiet_events)
    finally:
        if output:
            await output.close()

    if audio_bytes:
        print(f"[cloud:audio] total_bytes={audio_bytes}")


async def handle_cloud_event(
    event: dict[str, Any],
    output: StreamingAlsaPcmOutput | None,
    quiet_events: bool,
) -> int:
    event_type = event.get("type")

    if event_type == ServerEventType.RESPONSE_TEXT_DELTA:
        print(f"[cloud:text] {event.get('text', '')}")
        return 0

    if event_type == ServerEventType.TOOL_CALL:
        print(f"[cloud:tool] {event.get('tool_calls', [])}")
        return 0

    if event_type == ServerEventType.TOOL_RESULT:
        print(f"[cloud:tool_result] {event.get('tool_results', [])}")
        return 0

    if event_type == ServerEventType.ERROR:
        print(f"[cloud:error] {event.get('error', event)}")
        return 0

    if event_type == ServerEventType.RESPONSE_AUDIO_DELTA:
        audio = event.get("audio")
        if not isinstance(audio, str):
            return 0
        pcm = base64.b64decode(audio)
        if output is not None:
            try:
                await output.write(pcm)
            except (BrokenPipeError, ConnectionResetError) as exc:
                print(f"[audio:error] playback pipe closed: {exc}")
        return len(pcm)

    if not quiet_events:
        print(f"[cloud:event] {event}")
    return 0


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Send direct text to AIR cloud and play the reply.")
    parser.add_argument("text", help="Text to send to the cloud model.")
    parser.add_argument("--gateway-url", default="ws://127.0.0.1:8000/ws")
    parser.add_argument("--output-device", default="default")
    parser.add_argument("--output-sample-rate", type=int, default=24000)
    parser.add_argument("--play-audio", action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument("--idle-seconds", type=float, default=1.5)
    parser.add_argument("--playback-drain-safety-seconds", type=float, default=0.25)
    parser.add_argument("--timeout-seconds", type=float, default=60.0)
    parser.add_argument("--quiet-events", action="store_true")
    parser.add_argument(
        "--system-prompt",
        default=None,
        help="Optional system prompt sent in session.update before the text commit.",
    )
    return parser.parse_args()


def _session_context(args: argparse.Namespace) -> dict[str, Any]:
    context: dict[str, Any] = {"input_mode": "direct_text"}
    if args.system_prompt:
        context["system_prompt"] = args.system_prompt
    return context


def _playback_drained(
    output: StreamingAlsaPcmOutput | None,
    safety_seconds: float,
) -> bool:
    return output is None or output.buffered_seconds <= safety_seconds


def validate_output_device(device: str, sample_rate: int) -> None:
    if shutil.which("aplay") is None:
        raise SystemExit("`aplay` is required for audio playback.")

    process = subprocess.run(
        [
            "aplay",
            "-q",
            "-D",
            device,
            "-f",
            "S16_LE",
            "-c",
            "1",
            "-r",
            str(sample_rate),
            "-t",
            "raw",
        ],
        input=b"",
        capture_output=True,
        check=False,
    )
    if process.returncode != 0:
        error = process.stderr.decode("utf-8", errors="replace").strip()
        raise SystemExit(
            f"Invalid output device `{device}`. Did you mean `default`?\n{error}"
        )


if __name__ == "__main__":
    asyncio.run(main())
