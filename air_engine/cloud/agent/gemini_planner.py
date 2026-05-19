from __future__ import annotations

import json
import os
from typing import Any

from air_engine.cloud.agent.planner import PlannerAction
from air_engine.common.logging import get_logger

logger = get_logger(__name__)


class GeminiPlanner:
    def __init__(
        self,
        api_key: str | None = None,
        model: str = "gemini-3.1-flash-lite",
        temperature: float = 0.1,
    ) -> None:
        self.api_key = api_key
        self.model = model
        self.temperature = temperature

    @classmethod
    def from_env(cls) -> "GeminiPlanner":
        return cls(
            api_key=os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY"),
            model=os.getenv("GEMINI_PLANNER_MODEL", "gemini-3.1-flash-lite"),
            temperature=float(os.getenv("GEMINI_PLANNER_TEMPERATURE", "0.1")),
        )

    async def next_action(
        self,
        user_text: str,
        observations: list[dict[str, Any]],
        available_tools: list[dict[str, Any]],
    ) -> PlannerAction:
        if not self.api_key:
            return PlannerAction.final("Planner 未配置 GEMINI_API_KEY，无法执行复杂规划。")

        try:
            from google import genai
            from google.genai import types
        except ImportError:
            return PlannerAction.final("Planner 缺少 google-genai 依赖，无法执行复杂规划。")

        client = genai.Client(api_key=self.api_key)
        response = await client.aio.models.generate_content(
            model=self.model,
            contents=_planner_prompt(user_text, observations, available_tools),
            config=types.GenerateContentConfig(
                temperature=self.temperature,
                response_mime_type="application/json",
                max_output_tokens=1024,
            ),
        )
        raw_text = getattr(response, "text", "") or ""
        logger.info("gemini_planner.raw model=%s text=%s", self.model, raw_text)
        return _parse_action(raw_text)


def _planner_prompt(
    user_text: str,
    observations: list[dict[str, Any]],
    available_tools: list[dict[str, Any]],
) -> str:
    return (
        "你是 AIR 的 Planner LLM，只负责选择下一步动作，不负责闲聊。\n"
        "你必须只输出 JSON，不要输出 Markdown。\n"
        "动作 schema 只有两种：\n"
        '{"kind":"tool","tool_name":"工具名","arguments":{...}}\n'
        '{"kind":"final","final_text":"给用户的一句话结果"}\n'
        "工具调用前必须确认参数符合工具 schema。家庭控制必须优先搜索实体，再调用服务。\n"
        "家庭设备 domain 规则：灯/light 使用 domain=light；空调/温度/制冷/制热使用 domain=climate；窗帘/卷帘使用 domain=cover；开关/插座使用 domain=switch；传感器使用 domain=sensor。\n"
        "查询设备状态时，先调用 home_assistant.search_entities 并带上可推断的 domain；拿到明确 entity_id 后再调用 home_assistant.get_state；最后用一句中文总结真实状态。\n"
        "控制设备时，先调用 home_assistant.search_entities 并带上可推断的 domain；拿到明确 entity_id 后再调用 home_assistant.call_service。\n"
        "如果已有 observation 足够回答，就输出 final。\n\n"
        f"user_text:\n{user_text}\n\n"
        f"available_tools:\n{json.dumps(available_tools, ensure_ascii=False)}\n\n"
        f"observations:\n{json.dumps(observations, ensure_ascii=False)}\n"
    )


def _parse_action(raw_text: str) -> PlannerAction:
    try:
        payload = json.loads(raw_text)
    except json.JSONDecodeError:
        return PlannerAction.final(raw_text.strip() or "Planner 没有返回有效动作。")

    if not isinstance(payload, dict):
        return PlannerAction.final("Planner 返回了无效动作。")

    kind = payload.get("kind")
    if kind == "tool":
        tool_name = payload.get("tool_name")
        arguments = payload.get("arguments") or {}
        if isinstance(tool_name, str) and isinstance(arguments, dict):
            return PlannerAction.tool(tool_name, arguments)
        return PlannerAction.final("Planner 返回的工具调用参数无效。")

    if kind == "final":
        final_text = payload.get("final_text")
        return PlannerAction.final(str(final_text or ""))

    return PlannerAction.final("Planner 返回了未知动作。")
