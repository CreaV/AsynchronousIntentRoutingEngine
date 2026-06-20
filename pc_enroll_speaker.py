from __future__ import annotations

import argparse
import asyncio

from air_engine.common.env import load_env_file
from air_engine.edge.audio.alsa_io import AlsaPcmInput
from air_engine.edge.speaker import SpeakerVerifier, cosine_similarity, save_profile


async def record_frames(mic: AlsaPcmInput, seconds: float) -> list[bytes]:
    needed = max(1, int(seconds * 1000 / mic.frame_duration_ms))
    frames: list[bytes] = []
    gen = mic.frames()
    try:
        async for frame in gen:
            frames.append(frame)
            if len(frames) >= needed:
                break
    finally:
        await gen.aclose()
        await mic.close()
    return frames


async def main() -> None:
    load_env_file()
    args = parse_args()

    verifier = SpeakerVerifier.from_env(sample_rate=args.sample_rate)
    if not verifier.model:
        raise SystemExit("set SHERPA_ONNX_SPEAKER_MODEL to the speaker embedding model path.")

    import numpy as np

    embeddings: list = []
    for index in range(args.rounds):
        input(f"[{index + 1}/{args.rounds}] 按回车后请说一句话（约 {args.seconds:.0f} 秒）...")
        mic = AlsaPcmInput(
            device=args.input_device,
            sample_rate=args.sample_rate,
            frame_duration_ms=args.frame_ms,
        )
        frames = await record_frames(mic, args.seconds)
        embedding = verifier.embed(frames, args.sample_rate)
        if not embedding:
            print("  未取到嵌入，跳过这一段")
            continue
        vector = np.asarray(embedding, dtype=np.float32)
        norm = float(np.linalg.norm(vector)) or 1.0
        embeddings.append(vector / norm)
        print(f"  ok（dim={len(embedding)}）")

    if not embeddings:
        raise SystemExit("没有有效录音，注册失败。")

    mean = np.mean(np.stack(embeddings), axis=0)
    mean = mean / (float(np.linalg.norm(mean)) or 1.0)

    sims = [round(cosine_similarity(mean.tolist(), e.tolist()), 3) for e in embeddings]
    print("各段与平均声纹的相似度:", sims)
    print("（相似度都较高且接近，说明录音一致；偏低的段可能有噪声或不是同一人）")

    save_profile(args.profile, mean.tolist())
    print(f"声纹 profile 已保存: {args.profile}")
    print("在 .env 设置 SHERPA_ONNX_SPEAKER_PROFILE 指向它，并用 --speaker-verify 启用验证。")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Enroll the owner's voice for speaker verification.")
    parser.add_argument("--input-device", default="plughw:CARD=USB,DEV=0")
    parser.add_argument("--sample-rate", type=int, default=16000)
    parser.add_argument("--frame-ms", type=int, default=20)
    parser.add_argument("--rounds", type=int, default=5)
    parser.add_argument("--seconds", type=float, default=3.0)
    parser.add_argument(
        "--profile",
        default="models/sherpa-onnx/owner_speaker.json",
        help="Where to write the enrolled speaker profile.",
    )
    return parser.parse_args()


if __name__ == "__main__":
    asyncio.run(main())
