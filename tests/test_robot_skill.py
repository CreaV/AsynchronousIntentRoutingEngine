"""Robot skill tests against a fake rosbridge websocket server.

The fake server speaks just enough of the rosbridge v2 protocol (ROS 2
flavor) to exercise RosbridgeClient + RobotToolRouter end to end: services,
latched-topic subscribe, and action goals with feedback/result.
"""
from __future__ import annotations

import asyncio
import json
import math

import pytest
import websockets

from air_engine.cloud.robot.rosbridge_client import RosbridgeClient
from air_engine.cloud.robot.tools import RobotToolRouter
from air_engine.cloud.skills.robot import create_robot_skill


class FakeRosbridge:
    """Records every inbound op; answers services, subscribes and actions."""

    def __init__(self):
        self.received: list[dict] = []
        self.server = None
        self.url = None
        # Overridable canned action result values
        self.action_status = 4  # SUCCEEDED
        self.action_values = None  # default: success True, traveled=|distance|

    async def start(self):
        self.server = await websockets.serve(self._handler, "127.0.0.1", 0)
        port = self.server.sockets[0].getsockname()[1]
        self.url = f"ws://127.0.0.1:{port}"

    async def stop(self):
        self.server.close()
        await self.server.wait_closed()

    async def _handler(self, ws):
        async for raw in ws:
            msg = json.loads(raw)
            self.received.append(msg)
            op = msg.get("op")
            if op == "call_service":
                await ws.send(json.dumps(self._service_response(msg)))
            elif op == "subscribe" and msg.get("topic") == "/mode/status":
                # Latched /mode/status delivers immediately on subscribe.
                await ws.send(json.dumps({
                    "op": "publish", "topic": "/mode/status",
                    "msg": {"data": "loc_3d"},
                }))
            elif op == "send_action_goal":
                if msg.get("feedback"):
                    await ws.send(json.dumps({
                        "op": "action_feedback", "id": msg["id"],
                        "values": {"traveled": 0.1, "progress": 0.3},
                    }))
                values = self.action_values or {
                    "success": True, "message": "done",
                    "traveled": abs(msg["args"]["distance"]),
                }
                await ws.send(json.dumps({
                    "op": "action_result", "id": msg["id"],
                    "action": msg["action"],
                    "values": values,
                    "status": self.action_status,
                    "result": True,
                }))

    def _service_response(self, msg):
        service = msg["service"]
        if service == "/mode/set":
            values = {"success": True,
                      "message": f'switched to {msg["args"]["mode"]}',
                      "current_mode": msg["args"]["mode"]}
        elif service == "/mode/list_maps":
            values = {"maps": ["/home/pi/rtabmap_maps/rtabmap.db"]}
        elif service == "/motion/stop":
            values = {"success": True, "message": "stop requested"}
        else:
            values = {}
        return {"op": "service_response", "id": msg["id"],
                "service": service, "values": values, "result": True}

    def ops(self, op):
        return [m for m in self.received if m.get("op") == op]


@pytest.fixture
async def fake_bridge():
    bridge = FakeRosbridge()
    await bridge.start()
    yield bridge
    await bridge.stop()


@pytest.fixture
async def router(fake_bridge):
    client = RosbridgeClient(fake_bridge.url)
    r = RobotToolRouter(client)
    yield r
    await client.close()


async def test_status(router, fake_bridge):
    result = await router.handle_tool_call("robot.status", {})
    assert result == {"mode": "loc_3d", "connected": True}
    # one-shot: subscribe then unsubscribe
    assert fake_bridge.ops("subscribe")[0]["topic"] == "/mode/status"
    await asyncio.sleep(0.05)
    assert fake_bridge.ops("unsubscribe")


async def test_set_mode(router, fake_bridge):
    result = await router.handle_tool_call(
        "robot.set_mode", {"mode": "loc_3d"})
    assert result["success"] and result["current_mode"] == "loc_3d"
    call = fake_bridge.ops("call_service")[0]
    assert call["service"] == "/mode/set"
    assert call["args"] == {"mode": "loc_3d", "map_file": "", "database_path": "",
                            "load_all_nodes": False}


async def test_set_mode_validation(router):
    assert (await router.handle_tool_call(
        "robot.set_mode", {"mode": "fly"}))["error"] == "invalid_mode"
    assert (await router.handle_tool_call(
        "robot.set_mode", {"mode": "loc_2d"}))["error"] == "missing_map"


async def test_list_maps(router, fake_bridge):
    result = await router.handle_tool_call("robot.list_maps", {"mode": "loc_3d"})
    assert result["maps"] == ["/home/pi/rtabmap_maps/rtabmap.db"]


async def test_stop(router, fake_bridge):
    result = await router.handle_tool_call("robot.stop", {})
    assert result["success"]
    assert fake_bridge.ops("call_service")[0]["service"] == "/motion/stop"


async def test_move_forward(router, fake_bridge):
    result = await router.handle_tool_call(
        "robot.move", {"direction": "forward", "distance": 0.5})
    assert result["success"] and abs(result["traveled"] - 0.5) < 1e-6
    goal = fake_bridge.ops("send_action_goal")[0]
    assert goal["action"] == "/motion/primitive"
    assert goal["action_type"] == "mentorpi_msgs/action/MotionPrimitive"
    assert goal["args"]["type"] == "forward"
    assert goal["args"]["distance"] == 0.5


async def test_move_backward_and_right_signs(router, fake_bridge):
    await router.handle_tool_call(
        "robot.move", {"direction": "backward", "distance": 0.4})
    await router.handle_tool_call(
        "robot.move", {"direction": "right", "distance": 0.3})
    goals = fake_bridge.ops("send_action_goal")
    assert goals[0]["args"]["type"] == "forward"
    assert goals[0]["args"]["distance"] == -0.4
    assert goals[1]["args"]["type"] == "strafe"
    assert goals[1]["args"]["distance"] == -0.3


async def test_move_validation(router):
    assert (await router.handle_tool_call(
        "robot.move", {"direction": "up", "distance": 0.5}))["error"] == "invalid_direction"
    assert (await router.handle_tool_call(
        "robot.move", {"direction": "forward", "distance": 5.0}))["error"] == "invalid_distance"
    assert (await router.handle_tool_call(
        "robot.move", {"direction": "forward", "distance": -0.5}))["error"] == "invalid_distance"


async def test_move_speed_clamped(router, fake_bridge):
    await router.handle_tool_call(
        "robot.move", {"direction": "forward", "distance": 0.5, "speed": 9.0})
    goal = fake_bridge.ops("send_action_goal")[0]
    assert goal["args"]["max_speed"] == pytest.approx(0.3)


async def test_rotate(router, fake_bridge):
    result = await router.handle_tool_call("robot.rotate", {"angle_deg": 90})
    assert result["success"]
    goal = fake_bridge.ops("send_action_goal")[0]
    assert goal["args"]["type"] == "rotate"
    assert goal["args"]["distance"] == pytest.approx(math.pi / 2)


async def test_rotate_validation(router):
    assert (await router.handle_tool_call(
        "robot.rotate", {"angle_deg": 0}))["error"] == "invalid_angle"
    assert (await router.handle_tool_call(
        "robot.rotate", {"angle_deg": 720}))["error"] == "invalid_angle"


async def test_aborted_action_reports_failure(router, fake_bridge):
    fake_bridge.action_status = 6  # ABORTED
    fake_bridge.action_values = {"success": False,
                                 "message": "odometry stale > 0.5s",
                                 "traveled": 0.12}
    result = await router.handle_tool_call(
        "robot.move", {"direction": "forward", "distance": 1.0})
    assert not result["success"]
    assert "stale" in result["message"]
    assert result["traveled"] == pytest.approx(0.12)


async def test_skill_registry_lists_all_tools(router):
    registry = create_robot_skill(router)
    names = {spec.name for spec in registry.list_tools()}
    assert names == {"robot.status", "robot.set_mode", "robot.list_maps",
                     "robot.stop", "robot.move", "robot.rotate"}
    # Handlers actually route (destructive move via registry handler)
    handler = registry.get_tool("robot.move").handler
    result = await handler({"direction": "forward", "distance": 0.2})
    assert result["success"]
