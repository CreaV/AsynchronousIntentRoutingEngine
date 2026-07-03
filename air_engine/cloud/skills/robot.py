from __future__ import annotations

from air_engine.cloud.robot.tools import RobotToolRouter
from air_engine.cloud.skills.registry import SkillRegistry
from air_engine.cloud.skills.types import ToolSpec


def create_robot_skill(router: RobotToolRouter) -> SkillRegistry:
    registry = SkillRegistry()
    register_robot_tools(registry, router)
    return registry


def register_robot_tools(registry: SkillRegistry, router: RobotToolRouter) -> None:
    registry.register_tool(
        ToolSpec(
            name="robot.status",
            skill="robot",
            description="查询 MentorPi 小车当前工作模式（idle/建图/定位）。",
            parameters={"type": "object", "properties": {}},
            read_only=True,
        ),
        lambda args: router.handle_tool_call("robot.status", args),
    )
    registry.register_tool(
        ToolSpec(
            name="robot.set_mode",
            skill="robot",
            description=(
                "切换小车工作模式。idle=纯遥控, slam_2d/slam_3d=建图, "
                "loc_2d/loc_3d=在已有地图中定位。loc_2d 必须带 map_file "
                "(先用 robot.list_maps 查询)。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "mode": {"type": "string",
                             "enum": ["idle", "slam_2d", "slam_3d", "loc_2d", "loc_3d"]},
                    "map_file": {"type": "string"},
                    "database_path": {"type": "string"},
                },
                "required": ["mode"],
            },
            destructive=True,
        ),
        lambda args: router.handle_tool_call("robot.set_mode", args),
    )
    registry.register_tool(
        ToolSpec(
            name="robot.list_maps",
            skill="robot",
            description="列出小车上可用的地图（loc_2d 的 2D 地图或 loc_3d/slam_3d 的 .db）。",
            parameters={
                "type": "object",
                "properties": {
                    "mode": {"type": "string",
                             "enum": ["loc_2d", "loc_3d", "slam_3d"]},
                },
            },
            read_only=True,
        ),
        lambda args: router.handle_tool_call("robot.list_maps", args),
    )
    registry.register_tool(
        ToolSpec(
            name="robot.stop",
            skill="robot",
            description="立即停止小车运动（取消当前动作并清零速度）。用户说\"停\"时优先调用。",
            parameters={"type": "object", "properties": {}},
        ),
        lambda args: router.handle_tool_call("robot.stop", args),
    )
    registry.register_tool(
        ToolSpec(
            name="robot.move",
            skill="robot",
            description=(
                "让小车平移一段有限距离（米），到位自动停止。"
                "direction: forward/backward/left/right。distance 上限 2 米。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "direction": {"type": "string",
                                  "enum": ["forward", "backward", "left", "right"]},
                    "distance": {"type": "number", "description": "米, (0, 2]"},
                    "speed": {"type": "number", "description": "米/秒, 可选, 上限 0.3"},
                },
                "required": ["direction", "distance"],
            },
            destructive=True,
        ),
        lambda args: router.handle_tool_call("robot.move", args),
    )
    registry.register_tool(
        ToolSpec(
            name="robot.rotate",
            skill="robot",
            description=(
                "让小车原地旋转指定角度（度），正数为左转/逆时针，负数为右转。"
                "上限 ±360 度，到位自动停止。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "angle_deg": {"type": "number", "description": "度, ±360 内非零"},
                    "speed": {"type": "number", "description": "弧度/秒, 可选, 上限 1.0"},
                },
                "required": ["angle_deg"],
            },
            destructive=True,
        ),
        lambda args: router.handle_tool_call("robot.rotate", args),
    )
