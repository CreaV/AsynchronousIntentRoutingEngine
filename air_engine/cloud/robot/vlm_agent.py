"""Agentic VLM loop for the MentorPi robot (VLA stage 1).

Text task in, bounded motion primitives out: each step grabs one camera
frame over rosbridge, shows it to a multimodal LLM together with the task
and the action history, and executes exactly one tool call (move / rotate /
done). All motion goes through RobotToolRouter, so the same clamps and the
bounded MotionPrimitive action guard every command — the model can never
open an unbounded velocity stream.

Deliberately stateless per step (no chat session): the prompt is rebuilt
from task + textual history + the *current* frame, which keeps context
small, makes steps retryable, and avoids stale-image confusion.
"""
from __future__ import annotations

import asyncio
import base64
import os
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

from air_engine.cloud.robot.rosbridge_client import RosbridgeClient
from air_engine.cloud.robot.tools import RobotToolRouter
from air_engine.common.logging import get_logger

logger = get_logger(__name__)

# 稳定多模态默认; 想试更强的空间推理用 --model gemini-3-flash-preview
DEFAULT_MODEL = os.getenv("ROBOT_VLA_MODEL", "gemini-2.5-flash")
DEFAULT_IMAGE_TOPIC = "/viewer/color_compressed"

SYSTEM_PROMPT = (
    "你是一台室内轮式机器人(麦克纳姆轮,可前后/横移/原地旋转)的驾驶智能。"
    "每一步你会看到机器人前置相机的当前画面(640x480,水平视场约 65°)、"
    "用户任务和你已执行的动作历史。你一次只能调用一个工具。\n"
    "驾驶要领:\n"
    "- 画面里看不到目标时,先用 rotate 原地扫视(每次 30~45°)。\n"
    "- 【探索纪律】在同一位置累计旋转约 360° 后仍未确认目标,说明目标不在"
    "此处视野内——必须 move 前进 0.8~1.5m 到新位置(优先朝开阔处/门口/"
    "未看过的区域)再扫,严禁无限原地打转。数一数动作历史里连续 rotate "
    "的角度和。\n"
    "- 【查证候选】看到疑似目标但无法确认细节(逆光剪影、标志朝背面、太远"
    "看不清)时,先开过去凑近看甚至绕到另一面,不要因不确定而继续扫视。\n"
    "- 接近目标用小步(0.3~0.6m),防止越过;目标占画面很大时说明已经很近。\n"
    "- 前方 0.5m 内有障碍物(墙、家具、杂物)禁止前进,先旋转或横移绕开。\n"
    "- 机器人有激光避障兜底,但它看不见低于 18cm 的矮障碍(平放的箱子、"
    "鞋、门槛、地上的线缆)——这些必须靠你从画面里识别并主动绕开。\n"
    "- rotate 正角度=向左(逆时针),负=向右。move 的 left/right 是横移。\n"
    "- 动作历史里的失败信息(超时、里程计异常)要认真对待,不要重复同样的"
    "失败动作。\n"
    "- 任务完成、或确认无法完成(找遍了不存在/被困住)时调用 done,"
    "如实填写 success 和一句话 summary。\n"
    "先在心里对比画面和任务,再决定动作。宁可多转头观察,不要盲走。"
)

# Tool schemas in google-genai function-declaration form (plain dicts so the
# module imports without the SDK; converted lazily in _plan_gemini).
TOOL_DECLARATIONS = [
    {
        "name": "move",
        "description": "平移机器人(有界闭环原语,自动停车)。",
        "parameters": {
            "type": "object",
            "properties": {
                "direction": {
                    "type": "string",
                    "enum": ["forward", "backward", "left", "right"],
                    "description": "forward/backward=前后, left/right=横移",
                },
                "distance": {
                    "type": "number",
                    "description": "米, (0, 2.0]",
                },
            },
            "required": ["direction", "distance"],
        },
    },
    {
        "name": "rotate",
        "description": "原地旋转机器人(陀螺仪闭环)。",
        "parameters": {
            "type": "object",
            "properties": {
                "angle_deg": {
                    "type": "number",
                    "description": "度, 正=左转(逆时针), 负=右转, ±360 内",
                },
            },
            "required": ["angle_deg"],
        },
    },
    {
        "name": "done",
        "description": "结束任务(完成或确认无法完成)。",
        "parameters": {
            "type": "object",
            "properties": {
                "success": {"type": "boolean"},
                "summary": {"type": "string",
                            "description": "一句话结果说明"},
            },
            "required": ["success", "summary"],
        },
    },
]

# tool name -> router tool name
ROUTER_TOOLS = {"move": "robot.move", "rotate": "robot.rotate"}

_MAX_HISTORY_LINES = 30
_MAX_CONSECUTIVE_ERRORS = 3


@dataclass(slots=True)
class Decision:
    """One planned step: a tool call chosen by the VLM."""
    name: str
    args: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class StepRecord:
    index: int
    decision: Decision
    result: dict[str, Any]

    def as_history_line(self) -> str:
        args = ", ".join(f"{k}={v}" for k, v in self.decision.args.items())
        ok = self.result.get("success")
        detail = self.result.get("message") or self.result.get("error") or ""
        status = "成功" if ok else f"失败({detail})" if detail else "失败"
        return f"步骤{self.index}: {self.decision.name}({args}) → {status}"


class RobotVlmAgent:
    def __init__(
        self,
        router: RobotToolRouter,
        client: RosbridgeClient,
        model: str = DEFAULT_MODEL,
        api_key: Optional[str] = None,
        image_topic: str = DEFAULT_IMAGE_TOPIC,
        max_steps: int = 20,
        frame_timeout: float = 10.0,
        temperature: float = 0.2,
    ) -> None:
        self.router = router
        self.client = client
        self.model = model
        self.api_key = api_key or os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")
        self.image_topic = image_topic
        self.max_steps = max_steps
        self.frame_timeout = frame_timeout
        self.temperature = temperature
        self._genai_client = None

    # ------- public entry -------

    async def run(
        self,
        task: str,
        on_step: Optional[Callable[[StepRecord, Optional[bytes]], None]] = None,
    ) -> dict[str, Any]:
        """Run the agentic loop until done / max_steps / repeated failure.

        on_step(record, frame_jpeg) is called after each executed step —
        the CLI uses it for progress printing and frame dumping.
        """
        history: list[StepRecord] = []
        consecutive_errors = 0

        for index in range(1, self.max_steps + 1):
            try:
                frame = await self._grab_frame()
            except (asyncio.TimeoutError, Exception) as exc:  # noqa: BLE001
                logger.warning("vla.frame_grab_failed step=%d err=%s", index, exc)
                return {"success": False, "steps": len(history),
                        "summary": f"相机帧获取失败: {exc}"}

            decision = await self._plan(task, history, frame)
            logger.info("vla.step %d: %s %s", index, decision.name, decision.args)

            if decision.name == "done":
                if on_step is not None:
                    on_step(StepRecord(index, decision, {"success": True}), frame)
                return {
                    "success": bool(decision.args.get("success")),
                    "steps": len(history),
                    "summary": str(decision.args.get("summary", "")),
                }

            router_tool = ROUTER_TOOLS.get(decision.name)
            if router_tool is None:
                result = {"error": "unsupported_tool",
                          "message": f"模型请求了未知工具 {decision.name}"}
            else:
                result = await self.router.handle_tool_call(router_tool, decision.args)

            record = StepRecord(index, decision, result)
            history.append(record)
            if on_step is not None:
                on_step(record, frame)

            if result.get("success"):
                consecutive_errors = 0
            else:
                consecutive_errors += 1
                if consecutive_errors >= _MAX_CONSECUTIVE_ERRORS:
                    return {"success": False, "steps": len(history),
                            "summary": f"连续 {consecutive_errors} 步失败,中止。"
                                       f"最后错误: {result.get('message') or result.get('error')}"}

        return {"success": False, "steps": len(history),
                "summary": f"达到步数上限 {self.max_steps} 仍未完成"}

    # ------- robot I/O -------

    async def _grab_frame(self) -> bytes:
        """One fresh JPEG from the robot's throttled viewer stream (2Hz)."""
        msg = await self.client.subscribe_once(
            self.image_topic, "sensor_msgs/msg/CompressedImage",
            timeout=self.frame_timeout)
        data = msg.get("data", "")
        if isinstance(data, str):
            return base64.b64decode(data)
        return bytes(data)

    # ------- planning (Gemini; override/monkeypatch in tests) -------

    async def _plan(self, task: str, history: list[StepRecord],
                    frame_jpeg: bytes) -> Decision:
        return await asyncio.to_thread(
            self._plan_gemini_sync, task, history, frame_jpeg)

    def _plan_gemini_sync(self, task: str, history: list[StepRecord],
                          frame_jpeg: bytes) -> Decision:
        from google import genai
        from google.genai import types

        if not self.api_key:
            raise RuntimeError("缺少 GEMINI_API_KEY / GOOGLE_API_KEY")
        if self._genai_client is None:
            self._genai_client = genai.Client(api_key=self.api_key)

        lines = [r.as_history_line() for r in history[-_MAX_HISTORY_LINES:]]
        history_text = "\n".join(lines) if lines else "(尚无动作)"
        remaining = self.max_steps - len(history)
        prompt = (
            f"任务: {task}\n剩余步数: {remaining}(用完仍未 done 即判失败,"
            "抓紧探索)\n\n动作历史:\n{h}\n\n"
            "下面是当前相机画面。请调用一个工具。"
        ).replace("{h}", history_text)

        response = self._genai_client.models.generate_content(
            model=self.model,
            contents=[types.Content(role="user", parts=[
                types.Part.from_text(text=prompt),
                types.Part.from_bytes(data=frame_jpeg, mime_type="image/jpeg"),
            ])],
            config=types.GenerateContentConfig(
                system_instruction=SYSTEM_PROMPT,
                temperature=self.temperature,
                tools=[types.Tool(function_declarations=TOOL_DECLARATIONS)],
                # ANY: 每步必须出一个工具调用(done 也是工具),杜绝闲聊输出。
                tool_config=types.ToolConfig(
                    function_calling_config=types.FunctionCallingConfig(mode="ANY")),
            ),
        )

        for candidate in response.candidates or []:
            for part in (candidate.content.parts or []) if candidate.content else []:
                fc = getattr(part, "function_call", None)
                if fc is not None and fc.name:
                    return Decision(name=fc.name, args=dict(fc.args or {}))
        # Shouldn't happen with mode=ANY; treat as a failed step the loop can absorb.
        logger.warning("vla.no_function_call model=%s", self.model)
        return Decision(name="done",
                        args={"success": False, "summary": "模型未返回工具调用"})
