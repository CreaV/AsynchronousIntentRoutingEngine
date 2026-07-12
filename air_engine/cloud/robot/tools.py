"""Tool router for the MentorPi robot, backed by its rosbridge websocket.

Safety model: every motion tool maps to a *bounded* MotionPrimitive action on
the robot (odometry-closed-loop, server-side timeout, watchdog-stopped) — the
agent can never open an unbounded cmd_vel stream. Distances/speeds are also
clamped here before they leave the engine.
"""
from __future__ import annotations

import math
import os
from typing import Any, Optional

from air_engine.cloud.robot.rosbridge_client import RosbridgeClient
from air_engine.common.logging import get_logger

logger = get_logger(__name__)

VALID_MODES = {"idle", "slam_2d", "slam_3d", "loc_2d", "loc_3d"}
LOCALIZATION_MODES = {"loc_2d", "loc_3d"}

MAX_DISTANCE_M = 2.0
MAX_ANGLE_DEG = 360.0
MAX_LINEAR_SPEED = 0.3
MAX_ANGULAR_SPEED = 1.0

# direction -> (primitive type, sign)
DIRECTIONS = {
    "forward": ("forward", 1.0),
    "backward": ("forward", -1.0),
    "left": ("strafe", 1.0),
    "right": ("strafe", -1.0),
}


class RobotToolRouter:
    def __init__(self, client: RosbridgeClient) -> None:
        self.client = client

    @classmethod
    def from_env(cls) -> Optional["RobotToolRouter"]:
        url = os.getenv("AIR_ROBOT_ROSBRIDGE_URL")
        if not url:
            return None
        return cls(RosbridgeClient(url))

    async def handle_tool_call(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        if name == "robot.status":
            return await self._status()
        if name == "robot.set_mode":
            return await self._set_mode(args)
        if name == "robot.list_maps":
            return await self._list_maps(args)
        if name == "robot.stop":
            return await self._stop()
        if name == "robot.move":
            return await self._move(args)
        if name == "robot.rotate":
            return await self._rotate(args)
        return {"error": "unsupported_tool", "message": f"Unsupported robot tool: {name}"}

    # ------- handlers -------

    async def _status(self) -> dict[str, Any]:
        msg = await self.client.subscribe_once(
            "/mode/status", "std_msgs/msg/String", timeout=3.0)
        return {"mode": msg.get("data", "unknown"), "connected": True}

    async def _set_mode(self, args: dict[str, Any]) -> dict[str, Any]:
        mode = str(args.get("mode", "")).strip()
        if mode not in VALID_MODES:
            return {"error": "invalid_mode",
                    "message": f"mode 必须是 {sorted(VALID_MODES)} 之一"}
        map_file = str(args.get("map_file", "") or "")
        database_path = str(args.get("database_path", "") or "")
        if mode == "loc_2d" and not map_file:
            return {"error": "missing_map",
                    "message": "loc_2d 需要 map_file，先用 robot.list_maps 查询"}
        values = await self.client.call_service(
            "/mode/set", "mentorpi_msgs/srv/SetMode",
            {"mode": mode, "map_file": map_file, "database_path": database_path,
             # slam_3d 增量续图: 旧图全载入 WM, 开局即合并 (其余模式忽略)
             "load_all_nodes": bool(args.get("load_all_nodes", False))},
            # Supervisor blocks through the OLD mode's shutdown before
            # answering, and 3D modes get a 90s SIGINT grace while rtabmap
            # flushes its DB — 30s timed out on real slam_3d/loc_3d switches.
            timeout=120.0,
        )
        return {
            "success": bool(values.get("success")),
            "message": values.get("message", ""),
            "current_mode": values.get("current_mode", ""),
        }

    async def _list_maps(self, args: dict[str, Any]) -> dict[str, Any]:
        mode = str(args.get("mode", "loc_2d")).strip()
        if mode not in LOCALIZATION_MODES and mode != "slam_3d":
            return {"error": "invalid_mode",
                    "message": "mode 必须是 loc_2d / loc_3d / slam_3d"}
        values = await self.client.call_service(
            "/mode/list_maps", "mentorpi_msgs/srv/ListMaps", {"mode": mode})
        return {"maps": values.get("maps", [])}

    async def _stop(self) -> dict[str, Any]:
        # Cancels any active motion primitive and zeroes cmd_vel on the robot.
        values = await self.client.call_service(
            "/motion/stop", "std_srvs/srv/Trigger", {})
        return {"success": bool(values.get("success")), "message": values.get("message", "")}

    async def _move(self, args: dict[str, Any]) -> dict[str, Any]:
        direction = str(args.get("direction", "")).strip().lower()
        if direction not in DIRECTIONS:
            return {"error": "invalid_direction",
                    "message": f"direction 必须是 {sorted(DIRECTIONS)} 之一"}
        try:
            distance = float(args.get("distance", 0.0))
        except (TypeError, ValueError):
            return {"error": "invalid_distance", "message": "distance 需要是数字（米）"}
        if not (0.0 < distance <= MAX_DISTANCE_M) or not math.isfinite(distance):
            return {"error": "invalid_distance",
                    "message": f"distance 需在 (0, {MAX_DISTANCE_M}] 米内"}
        speed = min(float(args.get("speed", 0.0) or 0.0), MAX_LINEAR_SPEED)

        ptype, sign = DIRECTIONS[direction]
        return await self._run_primitive(ptype, sign * distance, speed)

    async def _rotate(self, args: dict[str, Any]) -> dict[str, Any]:
        try:
            angle_deg = float(args.get("angle_deg", 0.0))
        except (TypeError, ValueError):
            return {"error": "invalid_angle", "message": "angle_deg 需要是数字（度）"}
        if angle_deg == 0.0 or not math.isfinite(angle_deg) \
                or abs(angle_deg) > MAX_ANGLE_DEG:
            return {"error": "invalid_angle",
                    "message": f"angle_deg 需在 ±{MAX_ANGLE_DEG:.0f} 度内且非零"}
        speed = min(float(args.get("speed", 0.0) or 0.0), MAX_ANGULAR_SPEED)
        return await self._run_primitive("rotate", math.radians(angle_deg), speed)

    async def _run_primitive(self, ptype: str, distance: float,
                             speed: float) -> dict[str, Any]:
        goal = {
            "type": ptype,
            "distance": distance,
            "max_speed": max(speed, 0.0),
            "timeout": 0.0,  # motion node derives it from distance/speed
        }
        logger.info("robot.primitive type=%s distance=%.3f speed=%.2f",
                    ptype, distance, speed)
        result = await self.client.send_action_goal(
            "/motion/primitive", "mentorpi_msgs/action/MotionPrimitive",
            goal, timeout=60.0)
        values = result.values
        return {
            "success": result.succeeded and bool(values.get("success")),
            "message": values.get("message", ""),
            "traveled": values.get("traveled", 0.0),
        }
