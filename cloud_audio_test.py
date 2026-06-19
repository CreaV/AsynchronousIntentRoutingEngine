from __future__ import annotations

import argparse
import asyncio
import base64
import json
import wave
from pathlib import Path
from typing import Any

import websockets

from air_engine.common.protocol import ServerEventType


async def main() -> None:
    args = parse_args()
    pcm_audio, sample_rate = read_audio(args.audio_file)

    async with websockets.connect(args.gateway_url) as websocket:
        await websocket.send(
            json.dumps(
                {
                    "type": "session.update",
                    "context": {
                        "input_mode": "cloud_audio_asr_test",
                        "sample_rate": sample_rate,
                    },
                }
            )
        )
        for chunk in chunk_bytes(pcm_audio, args.chunk_bytes):
            await websocket.send(
                json.dumps(
                    {
                        "type": "input_audio_buffer.append",
                        "audio": base64.b64encode(chunk).decode("utf-8"),
                    }
                )
            )
        await websocket.send(json.dumps({"type": "input_audio_buffer.commit"}))
        print(f"[audio] file={args.audio_file} sample_rate={sample_rate} bytes={len(pcm_audio)}")

        while True:
            try:
                raw_message = await asyncio.wait_for(websocket.recv(), timeout=args.timeout_seconds)
            except asyncio.TimeoutError:
                print("[cloud:wait] timeout reached")
                break

            event = json.loads(raw_message)
            if await handle_event(event, args.quiet_audio):
                break


async def handle_event(event: dict[str, Any], quiet_audio: bool) -> bool:
    event_type = event.get("type")
    if event_type == ServerEventType.RESPONSE_TEXT_DELTA:
        print(f"[cloud:text] {event.get('text', '')}")
        return False
    if event_type == ServerEventType.RESPONSE_AUDIO_DELTA:
        if not quiet_audio:
            audio = event.get("audio")
            size = len(base64.b64decode(audio)) if isinstance(audio, str) else 0
            print(f"[cloud:audio] bytes={size}")
        return False
    if event_type == ServerEventType.TOOL_CALL:
        print(f"[cloud:tool] {event.get('tool_calls', [])}")
        return False
    if event_type == ServerEventType.TOOL_RESULT:
        print(f"[cloud:tool_result] {event.get('tool_results', [])}")
        return False
    if event_type == ServerEventType.ERROR:
        print(f"[cloud:error] {event.get('error', event)}")
        return True

    print(f"[cloud:event] {event}")
    return False


def read_audio(path: str) -> tuple[bytes, int]:
    audio_path = Path(path)
    if audio_path.suffix.lower() == ".wav":
        with wave.open(str(audio_path), "rb") as wav_file:
            if wav_file.getnchannels() != 1 or wav_file.getsampwidth() != 2:
                raise SystemExit("Only PCM16 mono wav files are supported.")
            return wav_file.readframes(wav_file.getnframes()), wav_file.getframerate()
    return audio_path.read_bytes(), 16000


def chunk_bytes(data: bytes, chunk_size: int):
    for offset in range(0, len(data), chunk_size):
        yield data[offset : offset + chunk_size]


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Send an audio utterance to AIR cloud ASR path.")
    parser.add_argument("audio_file", help="PCM16 mono wav or raw 16 kHz PCM file.")
    parser.add_argument("--gateway-url", default="ws://127.0.0.1:8000/ws")
    parser.add_argument("--chunk-bytes", type=int, default=3200)
    parser.add_argument("--timeout-seconds", type=float, default=30.0)
    parser.add_argument("--quiet-audio", action="store_true")
    return parser.parse_args()


if __name__ == "__main__":
    asyncio.run(main())
