from __future__ import annotations

import argparse
import asyncio
import subprocess

from air_engine.edge.audio.alsa_io import AlsaPcmInput, AlsaPcmOutput, pcm_rms
from air_engine.edge.audio.vad import EnergyVadDetector, WebRtcVadDetector


async def play_beep(args: argparse.Namespace) -> None:
    output = AlsaPcmOutput(device=args.output_device, sample_rate=args.sample_rate)
    await output.play_test_tone(
        frequency_hz=args.frequency,
        duration_seconds=args.duration,
        volume=args.volume,
    )


async def listen(args: argparse.Namespace) -> None:
    mic = AlsaPcmInput(
        device=args.input_device,
        sample_rate=args.sample_rate,
        frame_duration_ms=args.frame_ms,
    )
    vad = build_vad(args)
    max_frames = max(1, int(args.duration * 1000 / args.frame_ms))
    max_rms = 0
    nonzero_frames = 0

    print("Listening. Speak into the microphone...")
    async for index, frame in enumerate_async(mic.frames()):
        rms = pcm_rms(frame)
        max_rms = max(max_rms, rms)
        if rms > 0:
            nonzero_frames += 1
        is_speech = vad.is_speech(frame, args.sample_rate)
        print(f"frame={index + 1:04d} rms={rms:05d} speech={is_speech}")
        if index + 1 >= max_frames:
            break

    print(f"summary max_rms={max_rms} nonzero_frames={nonzero_frames}/{max_frames}")
    if nonzero_frames == 0:
        print("warning no microphone signal captured; check PipeWire/ALSA input source or mute state")


def build_vad(args: argparse.Namespace):
    if args.vad == "energy":
        return EnergyVadDetector(rms_threshold=args.rms_threshold)

    return WebRtcVadDetector(aggressiveness=args.webrtc_aggressiveness)


async def loopback(args: argparse.Namespace) -> None:
    mic = AlsaPcmInput(
        device=args.input_device,
        sample_rate=args.sample_rate,
        frame_duration_ms=args.frame_ms,
    )
    output = AlsaPcmOutput(device=args.output_device, sample_rate=args.sample_rate)
    frames: list[bytes] = []
    max_frames = max(1, int(args.duration * 1000 / args.frame_ms))

    print("Recording...")
    async for index, frame in enumerate_async(mic.frames()):
        frames.append(frame)
        if index + 1 >= max_frames:
            break

    print("Playing recorded audio...")
    await output.play_pcm(b"".join(frames))


async def enumerate_async(iterator):
    index = 0
    async for item in iterator:
        yield index, item
        index += 1


def print_devices() -> None:
    subprocess.run(["arecord", "-l"], check=False)
    subprocess.run(["aplay", "-l"], check=False)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="PC microphone/headphone smoke tests.")
    parser.add_argument(
        "mode",
        choices=["devices", "beep", "listen", "loopback"],
        help="Test mode.",
    )
    parser.add_argument("--input-device", default="default")
    parser.add_argument("--output-device", default="default")
    parser.add_argument("--sample-rate", type=int, default=16000)
    parser.add_argument("--frame-ms", type=int, default=20)
    parser.add_argument("--duration", type=float, default=2.0)
    parser.add_argument("--vad", choices=["energy", "webrtc"], default="energy")
    parser.add_argument("--rms-threshold", type=int, default=500)
    parser.add_argument("--webrtc-aggressiveness", type=int, default=2)
    parser.add_argument("--frequency", type=float, default=880.0)
    parser.add_argument("--volume", type=float, default=0.2)
    return parser.parse_args()


async def main() -> None:
    args = parse_args()
    if args.mode == "devices":
        print_devices()
    elif args.mode == "beep":
        await play_beep(args)
    elif args.mode == "listen":
        await listen(args)
    elif args.mode == "loopback":
        await loopback(args)


if __name__ == "__main__":
    asyncio.run(main())
