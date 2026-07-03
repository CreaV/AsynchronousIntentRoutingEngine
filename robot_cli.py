#!/usr/bin/env python3
"""Manual test CLI for the robot skill — drive the MentorPi over rosbridge.

Runs the same RobotToolRouter the agent uses, so this verifies the whole
server-side path against the real robot (no LLM involved).

Usage:
    python robot_cli.py ws://<robot-ip>:9090 status
    python robot_cli.py ws://<robot-ip>:9090 move forward 0.5
    python robot_cli.py ws://<robot-ip>:9090 rotate 90
    python robot_cli.py ws://<robot-ip>:9090 stop
    python robot_cli.py ws://<robot-ip>:9090 list_maps loc_3d
    python robot_cli.py ws://<robot-ip>:9090 set_mode loc_3d
"""
from __future__ import annotations

import asyncio
import json
import sys

from air_engine.cloud.robot.rosbridge_client import RosbridgeClient
from air_engine.cloud.robot.tools import RobotToolRouter


async def main() -> int:
    if len(sys.argv) < 3:
        print(__doc__)
        return 2
    url, command, *rest = sys.argv[1:]

    if command == "status":
        name, args = "robot.status", {}
    elif command == "stop":
        name, args = "robot.stop", {}
    elif command == "move":
        name, args = "robot.move", {"direction": rest[0], "distance": float(rest[1])}
    elif command == "rotate":
        name, args = "robot.rotate", {"angle_deg": float(rest[0])}
    elif command == "list_maps":
        name, args = "robot.list_maps", {"mode": rest[0] if rest else "loc_2d"}
    elif command == "set_mode":
        name = "robot.set_mode"
        args = {"mode": rest[0]}
        if len(rest) > 1:
            key = "map_file" if rest[0] == "loc_2d" else "database_path"
            args[key] = rest[1]
    else:
        print(f"unknown command: {command}")
        print(__doc__)
        return 2

    client = RosbridgeClient(url)
    router = RobotToolRouter(client)
    try:
        result = await router.handle_tool_call(name, args)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if not result.get("error") else 1
    finally:
        await client.close()


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
