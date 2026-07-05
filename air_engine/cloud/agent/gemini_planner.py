from __future__ import annotations

import asyncio
import json
import os
from collections.abc import AsyncIterator
from typing import Any

from air_engine.cloud.agent.planner import PlannerAction
from air_engine.common.logging import get_logger
from air_engine.common.protocol import SessionContext
from air_engine.common.text_stream import SentenceStreamSplitter

logger = get_logger(__name__)

PLANNER_SYSTEM = (
    "你是 AIR 家庭语音助手，直接面向用户。需要操作或查询家庭设备时调用工具；"
    "其余问题（闲聊、常识、解释）直接用自然、简洁的口语中文回答，适合语音播报，"
    "一般不超过三句，不要使用 Markdown、列表或表情符号。\n"
    "工具规则：\n"
    "- 需要调用工具时直接调用，不要先输出文字说明。\n"
    "- 不要凭空编造设备状态；设备的真实状态必须来自工具结果。\n"
    "- 家庭控制先调用 home_assistant_search_entities，并带上可推断的 domain："
    "灯=light；空调/温度/制冷/制热=climate；窗帘/卷帘=cover；开关/插座=switch；传感器=sensor。\n"
    "- 拿到明确 entity_id 后再调用 home_assistant_call_service（控制）或"
    " home_assistant_get_state（查状态）。\n"
    "- 工具结果足够回答时，用一句自然口语中文总结真实结果；"
    "结果包含 error 或执行失败时要如实说明没有成功。"
)

NO_API_KEY_TEXT = "Planner 未配置 GEMINI_API_KEY，无法执行复杂规划。"
MISSING_DEPENDENCY_TEXT = "Planner 缺少 google-genai 依赖，无法执行复杂规划。"
BACKEND_ERROR_TEXT = "抱歉，我这边好像出了点问题，请稍后再试一次。"

# Cap tool results fed back into the model so one huge observation (e.g. full
# entity states) cannot blow up the prompt.
_MAX_RESULT_CHARS = 4000
_MAX_HISTORY_MESSAGES = 12


class GeminiPlanner:
    """Planner and chat merged into one native function-calling call.

    The model either calls a tool (the agent loop continues) or answers the
    user directly — that text IS the chat reply, streamed sentence by
    sentence. Chitchat therefore costs one LLM round trip, not
    planner-then-chat.
    """

    chat_capable = True

    def __init__(
        self,
        api_key: str | None = None,
        model: str = "gemini-3.1-flash-lite",
        temperature: float = 0.4,
        timeout_seconds: float = 20.0,
    ) -> None:
        self.api_key = api_key
        self.model = model
        self.temperature = temperature
        self.timeout_seconds = timeout_seconds
        self._client = None

    @classmethod
    def from_env(cls) -> "GeminiPlanner":
        return cls(
            api_key=os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY"),
            model=os.getenv("GEMINI_PLANNER_MODEL", "gemini-3.1-flash-lite"),
            temperature=float(os.getenv("GEMINI_PLANNER_TEMPERATURE", "0.4")),
            timeout_seconds=float(os.getenv("GEMINI_PLANNER_TIMEOUT", "20")),
        )

    async def next_action(
        self,
        user_text: str,
        observations: list[dict[str, Any]],
        available_tools: list[dict[str, Any]],
        context: SessionContext | None = None,
    ) -> PlannerAction:
        if not self.api_key:
            return PlannerAction.final(NO_API_KEY_TEXT)

        try:
            from google.genai import types
        except ImportError:
            return PlannerAction.final(MISSING_DEPENDENCY_TEXT)

        name_map = {_sanitize_tool_name(tool["name"]): tool["name"] for tool in available_tools}
        config = types.GenerateContentConfig(
            temperature=self.temperature,
            system_instruction=_system_instruction(context),
            max_output_tokens=1024,
            tools=_tools_config(available_tools, types),
        )
        contents = _build_contents(user_text, observations, context, types)

        try:
            stream = await asyncio.wait_for(
                self._get_client().aio.models.generate_content_stream(
                    model=self.model,
                    contents=contents,
                    config=config,
                ),
                timeout=self.timeout_seconds,
            )
        except asyncio.TimeoutError:
            logger.warning(
                "gemini_planner.timeout model=%s seconds=%s", self.model, self.timeout_seconds
            )
            return PlannerAction.final(BACKEND_ERROR_TEXT)
        except Exception as exc:  # noqa: BLE001 - degrade gracefully on backend error
            logger.warning("gemini_planner.error model=%s error=%s", self.model, exc)
            return PlannerAction.final(BACKEND_ERROR_TEXT)

        # Inspect the stream until the model commits to either a tool call or
        # a direct text answer.
        iterator = stream.__aiter__()
        text_buffer = ""
        while True:
            try:
                chunk = await asyncio.wait_for(iterator.__anext__(), timeout=self.timeout_seconds)
            except StopAsyncIteration:
                break
            except asyncio.TimeoutError:
                logger.warning("gemini_planner.stream_timeout model=%s", self.model)
                break
            except Exception as exc:  # noqa: BLE001
                logger.warning("gemini_planner.stream_error model=%s error=%s", self.model, exc)
                break

            part = _first_function_call_part(chunk)
            if part is not None:
                call = part.function_call
                tool_name = name_map.get(call.name, call.name)
                arguments = dict(call.args or {})
                logger.info(
                    "gemini_planner.tool model=%s name=%s args=%s",
                    self.model,
                    tool_name,
                    arguments,
                )
                # Preserve the model's thought signature so it can be replayed
                # on the function-call part when the tool result comes back.
                return PlannerAction.tool(
                    tool_name,
                    arguments,
                    thought_signature=getattr(part, "thought_signature", None),
                )

            text_buffer += _chunk_text(chunk)
            if text_buffer.strip():
                # The model started answering in text: commit to a streamed
                # final answer so the edge can speak while it generates.
                return PlannerAction.streaming_final(
                    self._stream_final(text_buffer, iterator)
                )

        final_text = text_buffer.strip()
        if final_text:
            return PlannerAction.final(final_text)
        logger.warning("gemini_planner.empty_response model=%s", self.model)
        return PlannerAction.final(BACKEND_ERROR_TEXT)

    async def _stream_final(self, initial_text: str, iterator) -> AsyncIterator[str]:
        splitter = SentenceStreamSplitter()
        for sentence in splitter.push(initial_text):
            yield sentence
        while True:
            try:
                chunk = await asyncio.wait_for(iterator.__anext__(), timeout=self.timeout_seconds)
            except StopAsyncIteration:
                break
            except asyncio.TimeoutError:
                logger.warning("gemini_planner.stream_timeout model=%s", self.model)
                break
            except Exception as exc:  # noqa: BLE001
                logger.warning("gemini_planner.stream_error model=%s error=%s", self.model, exc)
                break
            if _first_function_call(chunk) is not None:
                # Already committed to a text answer; a late tool call would
                # require replanning, so log and ignore it.
                logger.warning("gemini_planner.late_function_call_ignored model=%s", self.model)
                continue
            for sentence in splitter.push(_chunk_text(chunk)):
                yield sentence
        tail = splitter.flush()
        if tail:
            yield tail

    def _get_client(self):
        if self._client is None:
            from google import genai

            self._client = genai.Client(api_key=self.api_key)
        return self._client


def _sanitize_tool_name(name: str) -> str:
    # Gemini function names are safest without dots; the sanitized->original
    # mapping restores the registry name on the way back.
    return name.replace(".", "_")


def _system_instruction(context: SessionContext | None) -> str:
    custom = (context.system_prompt or "").strip() if context else ""
    if custom:
        return f"{custom}\n\n{PLANNER_SYSTEM}"
    return PLANNER_SYSTEM


def _tools_config(available_tools: list[dict[str, Any]], types) -> list | None:
    if not available_tools:
        return None
    declarations = []
    for tool in available_tools:
        parameters = tool.get("parameters") or None
        # Gemini rejects OBJECT schemas with empty properties; omit instead.
        if isinstance(parameters, dict) and not parameters.get("properties"):
            parameters = None
        declarations.append(
            types.FunctionDeclaration(
                name=_sanitize_tool_name(tool["name"]),
                description=tool.get("description") or "",
                parameters=parameters,
            )
        )
    return [types.Tool(function_declarations=declarations)]


def _build_contents(
    user_text: str,
    observations: list[dict[str, Any]],
    context: SessionContext | None,
    types,
) -> list:
    contents = []
    history = (context.history if context else None) or []
    for message in history[-_MAX_HISTORY_MESSAGES:]:
        text = str(message.get("content") or "").strip()
        if not text:
            continue
        role = "user" if message.get("role") == "user" else "model"
        contents.append(types.Content(role=role, parts=[types.Part(text=text)]))

    contents.append(types.Content(role="user", parts=[types.Part(text=user_text)]))

    for observation in observations:
        name = _sanitize_tool_name(str(observation.get("tool_name") or ""))
        call_part = types.Part.from_function_call(
            name=name,
            args=observation.get("arguments") or {},
        )
        # Gemini 3 requires the thought signature it emitted with the original
        # function call to be replayed here; without it the request is rejected
        # with 400 "Function call is missing a thought_signature".
        signature = observation.get("thought_signature")
        if signature:
            call_part.thought_signature = signature
        contents.append(types.Content(role="model", parts=[call_part]))
        contents.append(
            types.Content(
                role="tool",
                parts=[
                    types.Part.from_function_response(
                        name=name,
                        response={"result": _compact_result(observation.get("result"))},
                    )
                ],
            )
        )
    return contents


def _compact_result(result: Any) -> Any:
    try:
        encoded = json.dumps(result, ensure_ascii=False)
    except TypeError:
        encoded = str(result)
    if len(encoded) <= _MAX_RESULT_CHARS:
        return result
    return {"truncated": True, "preview": encoded[:_MAX_RESULT_CHARS]}


def _first_function_call_part(chunk) -> Any | None:
    for candidate in getattr(chunk, "candidates", None) or []:
        content = getattr(candidate, "content", None)
        for part in getattr(content, "parts", None) or []:
            call = getattr(part, "function_call", None)
            if call is not None and getattr(call, "name", None):
                return part
    return None


def _first_function_call(chunk) -> Any | None:
    part = _first_function_call_part(chunk)
    return part.function_call if part is not None else None


def _chunk_text(chunk) -> str:
    pieces: list[str] = []
    for candidate in getattr(chunk, "candidates", None) or []:
        content = getattr(candidate, "content", None)
        for part in getattr(content, "parts", None) or []:
            text = getattr(part, "text", None)
            if text:
                pieces.append(text)
    return "".join(pieces)
