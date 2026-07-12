#!/usr/bin/env python3
"""VLA stage-1 CLI — text task in, VLM-driven motion primitives out.

Each step: grab a camera frame over rosbridge -> Gemini picks one tool
(move / rotate / done) -> bounded MotionPrimitive executes on the robot.

Usage:
    export GEMINI_API_KEY=...
    python robot_vla_cli.py ws://<robot-ip>:9090 "找到门并停在它面前"
    python robot_vla_cli.py ws://<robot-ip>:9090 "..." --max-steps 15 \
        --model gemini-3.1-flash --save-frames /tmp/vla_run

--save-frames dumps step_NN.jpg per step — the single most useful debugging
artifact when the model does something silly.
"""
from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

from air_engine.cloud.robot.rosbridge_client import RosbridgeClient
from air_engine.cloud.robot.tools import RobotToolRouter
from air_engine.cloud.robot.vlm_agent import DEFAULT_MODEL, RobotVlmAgent


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("url", help="rosbridge websocket, e.g. ws://192.168.8.117:9090")
    parser.add_argument("task", help="自然语言任务")
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--max-steps", type=int, default=20)
    parser.add_argument("--image-topic", default="/viewer/color_compressed")
    parser.add_argument("--save-frames", metavar="DIR", default=None)
    args = parser.parse_args()

    save_dir = None
    if args.save_frames:
        save_dir = Path(args.save_frames)
        save_dir.mkdir(parents=True, exist_ok=True)

    def on_step(record, frame_jpeg):
        print(f"  {record.as_history_line()}", flush=True)
        if save_dir is not None and frame_jpeg:
            (save_dir / f"step_{record.index:02d}.jpg").write_bytes(frame_jpeg)

    client = RosbridgeClient(args.url)
    router = RobotToolRouter(client)
    agent = RobotVlmAgent(
        router, client,
        model=args.model,
        image_topic=args.image_topic,
        max_steps=args.max_steps,
    )

    print(f"任务: {args.task}  (model={args.model}, max_steps={args.max_steps})")
    try:
        outcome = await agent.run(args.task, on_step=on_step)
    finally:
        # Belt and braces: never leave the robot moving when the CLI exits.
        try:
            await router.handle_tool_call("robot.stop", {})
        except Exception:  # noqa: BLE001
            pass
        await client.close()

    status = "✅ 完成" if outcome["success"] else "❌ 未完成"
    print(f"{status} ({outcome['steps']} 步): {outcome['summary']}")
    return 0 if outcome["success"] else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
