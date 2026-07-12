"""VLM agent loop tests: scripted decisions against the fake rosbridge.

The Gemini call (_plan) is replaced with a scripted planner, so these tests
cover everything *around* the model: frame grabbing over rosbridge, tool
routing/execution, history bookkeeping, termination conditions, and the
on_step callback contract.
"""
from __future__ import annotations

import base64
import json

import pytest

from air_engine.cloud.robot.rosbridge_client import RosbridgeClient
from air_engine.cloud.robot.tools import RobotToolRouter
from air_engine.cloud.robot.vlm_agent import Decision, RobotVlmAgent
from tests.test_robot_skill import FakeRosbridge

FAKE_JPEG = b"\xff\xd8\xff\xe0FAKEJPEG\xff\xd9"


class FakeRosbridgeWithCamera(FakeRosbridge):
    """Adds the throttled viewer image topic to the fake server."""

    async def _handler(self, ws):
        async for raw in ws:
            msg = json.loads(raw)
            self.received.append(msg)
            op = msg.get("op")
            if op == "subscribe" and msg.get("topic") == "/viewer/color_compressed":
                await ws.send(json.dumps({
                    "op": "publish", "topic": "/viewer/color_compressed",
                    "msg": {"format": "jpeg",
                            "data": base64.b64encode(FAKE_JPEG).decode()},
                }))
            elif op == "subscribe" and msg.get("topic") == "/mode/status":
                await ws.send(json.dumps({
                    "op": "publish", "topic": "/mode/status",
                    "msg": {"data": "loc_3d"},
                }))
            elif op == "call_service":
                await ws.send(json.dumps(self._service_response(msg)))
            elif op == "send_action_goal":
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


class ScriptedAgent(RobotVlmAgent):
    """_plan pops decisions from a script; records what it was shown."""

    def __init__(self, *args, script=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.script = list(script or [])
        self.seen = []  # (task, history_lines, frame_bytes) per planning call

    async def _plan(self, task, history, frame_jpeg):
        self.seen.append(
            (task, [r.as_history_line() for r in history], frame_jpeg))
        return self.script.pop(0)


@pytest.fixture
async def bridge():
    b = FakeRosbridgeWithCamera()
    await b.start()
    yield b
    await b.stop()


def make_agent(bridge, script, **kwargs):
    client = RosbridgeClient(bridge.url)
    router = RobotToolRouter(client)
    return ScriptedAgent(router, client, script=script, **kwargs), client


async def test_scripted_task_completes(bridge):
    agent, client = make_agent(bridge, [
        Decision("rotate", {"angle_deg": 30}),
        Decision("move", {"direction": "forward", "distance": 0.5}),
        Decision("done", {"success": True, "summary": "到达目标"}),
    ])
    steps = []
    outcome = await agent.run("去门口", on_step=lambda r, f: steps.append(r))
    await client.close()

    assert outcome == {"success": True, "steps": 2, "summary": "到达目标"}
    goals = bridge.ops("send_action_goal")
    assert goals[0]["args"]["type"] == "rotate"
    assert goals[1]["args"]["type"] == "forward"
    assert goals[1]["args"]["distance"] == 0.5
    # Every planning call saw the fake frame; history grew between steps.
    assert all(frame == FAKE_JPEG for _, _, frame in agent.seen)
    assert agent.seen[0][1] == []
    assert len(agent.seen[2][1]) == 2
    assert "rotate" in agent.seen[2][1][0]
    # on_step fired for 2 motion steps + the final done.
    assert len(steps) == 3


async def test_tool_error_recorded_in_history(bridge):
    # Model asks an invalid distance first; loop must surface the router
    # error into history so the model can correct itself next step.
    agent, client = make_agent(bridge, [
        Decision("move", {"direction": "forward", "distance": 99}),
        Decision("done", {"success": False, "summary": "放弃"}),
    ])
    outcome = await agent.run("test")
    await client.close()

    assert outcome["success"] is False
    hist = agent.seen[1][1]
    assert len(hist) == 1 and "失败" in hist[0]
    # Invalid distance was rejected client-side: no action goal ever sent.
    assert bridge.ops("send_action_goal") == []


async def test_consecutive_failures_abort(bridge):
    bridge.action_status = 6  # ABORTED
    bridge.action_values = {"success": False, "message": "odometry stale", "traveled": 0.0}
    agent, client = make_agent(bridge, [
        Decision("move", {"direction": "forward", "distance": 0.3})
        for _ in range(5)
    ])
    outcome = await agent.run("test")
    await client.close()

    assert outcome["success"] is False
    assert outcome["steps"] == 3  # aborted after 3 consecutive failures
    assert "连续" in outcome["summary"]


async def test_max_steps_terminates(bridge):
    agent, client = make_agent(bridge, [
        Decision("rotate", {"angle_deg": 30}) for _ in range(4)
    ], max_steps=3)
    outcome = await agent.run("test")
    await client.close()

    assert outcome["success"] is False
    assert outcome["steps"] == 3
    assert "上限" in outcome["summary"]


async def test_unknown_tool_from_model_is_absorbed(bridge):
    agent, client = make_agent(bridge, [
        Decision("teleport", {"x": 1}),
        Decision("done", {"success": True, "summary": "ok"}),
    ])
    outcome = await agent.run("test")
    await client.close()

    assert outcome["success"] is True
    assert "teleport" in agent.seen[1][1][0]
    assert "失败" in agent.seen[1][1][0]
