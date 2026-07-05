"""Minimal asyncio client for the rosbridge v2 websocket protocol (ROS 2).

Talks to the MentorPi robot's always-on `rosbridge_websocket` (port 9090).
Implemented directly on `websockets` (already an AIR dependency) instead of
roslibpy so everything stays inside the engine's asyncio loop.

Supported ops: call_service, advertise/publish, subscribe (one-shot),
send_action_goal / cancel_action_goal (rosbridge >= 1.3, ROS 2 actions).
"""
from __future__ import annotations

import asyncio
import itertools
import json
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

import websockets

from air_engine.common.logging import get_logger

logger = get_logger(__name__)

# action_msgs/msg/GoalStatus
GOAL_STATUS_SUCCEEDED = 4
GOAL_STATUS_CANCELED = 5
GOAL_STATUS_ABORTED = 6


@dataclass(slots=True)
class ActionResult:
    status: int
    values: dict[str, Any] = field(default_factory=dict)

    @property
    def succeeded(self) -> bool:
        return self.status == GOAL_STATUS_SUCCEEDED


class RosbridgeError(RuntimeError):
    pass


class RosbridgeClient:
    def __init__(self, url: str, connect_timeout: float = 5.0) -> None:
        self.url = url
        self.connect_timeout = connect_timeout
        self._ws = None
        self._reader_task: Optional[asyncio.Task] = None
        self._id_counter = itertools.count(1)
        self._lock = asyncio.Lock()  # guards connect/advertise bookkeeping
        # Pending request futures keyed by (op, id)
        self._pending: dict[tuple[str, str], asyncio.Future] = {}
        # Feedback callbacks keyed by goal id
        self._feedback_cbs: dict[str, Callable[[dict[str, Any]], None]] = {}
        # One-shot subscription futures keyed by topic
        self._sub_futures: dict[str, asyncio.Future] = {}
        self._advertised: set[str] = set()

    # ------- connection -------

    @property
    def connected(self) -> bool:
        return self._ws is not None

    async def connect(self) -> None:
        async with self._lock:
            if self._ws is not None:
                return
            logger.info("rosbridge.connect url=%s", self.url)
            self._ws = await asyncio.wait_for(
                websockets.connect(self.url, max_size=20 * 1024 * 1024),
                timeout=self.connect_timeout,
            )
            self._advertised.clear()
            self._reader_task = asyncio.create_task(self._reader())

    async def close(self) -> None:
        async with self._lock:
            ws, self._ws = self._ws, None
            task, self._reader_task = self._reader_task, None
        if task is not None:
            task.cancel()
        if ws is not None:
            await ws.close()

    async def _send(self, payload: dict[str, Any]) -> None:
        await self.connect()
        try:
            await self._ws.send(json.dumps(payload))
        except websockets.ConnectionClosed:
            # One reconnect attempt, then let the error surface.
            await self._teardown()
            await self.connect()
            await self._ws.send(json.dumps(payload))

    async def _teardown(self) -> None:
        async with self._lock:
            ws, self._ws = self._ws, None
            task, self._reader_task = self._reader_task, None
        if task is not None and task is not asyncio.current_task():
            task.cancel()
        if ws is not None:
            try:
                await ws.close()
            except Exception:  # noqa: BLE001 - best effort
                pass
        # Fail anything in flight so callers don't hang.
        for fut in list(self._pending.values()):
            if not fut.done():
                fut.set_exception(RosbridgeError("rosbridge connection lost"))
        self._pending.clear()

    async def _reader(self) -> None:
        ws = self._ws
        try:
            async for raw in ws:
                try:
                    msg = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                self._dispatch(msg)
        except (websockets.ConnectionClosed, asyncio.CancelledError):
            pass
        finally:
            if self._ws is ws:
                await self._teardown()

    def _dispatch(self, msg: dict[str, Any]) -> None:
        op = msg.get("op")
        msg_id = msg.get("id", "")
        if op == "service_response":
            fut = self._pending.pop(("service_response", msg_id), None)
            if fut is not None and not fut.done():
                fut.set_result(msg)
        elif op == "action_result":
            self._feedback_cbs.pop(msg_id, None)
            fut = self._pending.pop(("action_result", msg_id), None)
            if fut is not None and not fut.done():
                fut.set_result(msg)
        elif op == "action_feedback":
            cb = self._feedback_cbs.get(msg_id)
            if cb is not None:
                cb(msg.get("values", {}))
        elif op == "publish":
            topic = msg.get("topic", "")
            fut = self._sub_futures.pop(topic, None)
            if fut is not None and not fut.done():
                fut.set_result(msg.get("msg", {}))

    # ------- protocol ops -------

    async def call_service(
        self,
        service: str,
        service_type: str,
        args: Optional[dict[str, Any]] = None,
        timeout: float = 5.0,
    ) -> dict[str, Any]:
        msg_id = f"srv{next(self._id_counter)}"
        fut: asyncio.Future = asyncio.get_running_loop().create_future()
        self._pending[("service_response", msg_id)] = fut
        await self._send({
            "op": "call_service",
            "id": msg_id,
            "service": service,
            "type": service_type,
            "args": args or {},
        })
        try:
            response = await asyncio.wait_for(fut, timeout=timeout)
        finally:
            self._pending.pop(("service_response", msg_id), None)
        if not response.get("result", True):
            raise RosbridgeError(
                f"service {service} failed: {response.get('values')}")
        return response.get("values", {})

    async def publish(self, topic: str, msg_type: str, msg: dict[str, Any]) -> None:
        if topic not in self._advertised:
            await self._send({"op": "advertise", "topic": topic, "type": msg_type})
            self._advertised.add(topic)
        await self._send({"op": "publish", "topic": topic, "msg": msg})

    async def subscribe_once(
        self, topic: str, msg_type: str, timeout: float = 3.0,
    ) -> dict[str, Any]:
        """Grab a single message from a topic (works with latched topics)."""
        fut: asyncio.Future = asyncio.get_running_loop().create_future()
        self._sub_futures[topic] = fut
        await self._send({"op": "subscribe", "topic": topic, "type": msg_type})
        try:
            return await asyncio.wait_for(fut, timeout=timeout)
        finally:
            self._sub_futures.pop(topic, None)
            try:
                await self._send({"op": "unsubscribe", "topic": topic})
            except Exception:  # noqa: BLE001 - connection may be gone
                pass

    async def send_action_goal(
        self,
        action: str,
        action_type: str,
        goal: dict[str, Any],
        timeout: float = 60.0,
        feedback_cb: Optional[Callable[[dict[str, Any]], None]] = None,
    ) -> ActionResult:
        msg_id = f"goal{next(self._id_counter)}"
        fut: asyncio.Future = asyncio.get_running_loop().create_future()
        self._pending[("action_result", msg_id)] = fut
        if feedback_cb is not None:
            self._feedback_cbs[msg_id] = feedback_cb
        await self._send({
            "op": "send_action_goal",
            "id": msg_id,
            "action": action,
            "action_type": action_type,
            "args": goal,
            "feedback": feedback_cb is not None,
        })
        try:
            response = await asyncio.wait_for(fut, timeout=timeout)
        except asyncio.TimeoutError:
            # Don't leave the robot running an unbounded goal.
            try:
                await self._send({
                    "op": "cancel_action_goal", "id": msg_id, "action": action,
                })
            except Exception:  # noqa: BLE001
                pass
            raise
        finally:
            self._pending.pop(("action_result", msg_id), None)
            self._feedback_cbs.pop(msg_id, None)
        # On rosbridge-side failures (e.g. message package not importable on
        # the robot) "values" is a plain error string and "result" is False —
        # normalize so callers can always treat values as a dict.
        values = response.get("values", {})
        if not isinstance(values, dict):
            values = {"success": False, "message": str(values)}
        return ActionResult(
            status=int(response.get("status", 0)),
            values=values,
        )
