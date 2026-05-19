from __future__ import annotations

import asyncio
import base64
import os
from dataclasses import dataclass
from typing import Any

from air_engine.cloud.models.base import ToolRouter
from air_engine.common.logging import get_logger
from air_engine.common.protocol import ServerEventType, SessionContext

logger = get_logger(__name__)


@dataclass(slots=True)
class GeminiLiveBackend:
    """Gemini Live native-audio backend skeleton.

    Google Live API uses 16 kHz PCM input, 24 kHz PCM output, and a stateful
    WebSocket session. This adapter keeps that path behind the same AIR cloud
    protocol used by the mock and cascaded backends.
    """

    api_key: str | None = None
    model: str = "gemini-live-2.5-flash-preview-native-audio"
    response_modality: str = "AUDIO"

    @classmethod
    def from_env(cls) -> "GeminiLiveBackend":
        return cls(
            api_key=os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY"),
            model=os.getenv("GEMINI_LIVE_MODEL", "gemini-live-2.5-flash-preview-native-audio"),
            response_modality=os.getenv("GEMINI_LIVE_RESPONSE_MODALITY", "AUDIO"),
        )

    async def stream_response(
        self,
        receive_queue: asyncio.Queue,
        send_queue: asyncio.Queue,
        interrupt_event: asyncio.Event,
        context: SessionContext,
        tool_router: ToolRouter | None = None,
    ) -> None:
        if not self.api_key:
            await send_queue.put(
                {
                    "type": ServerEventType.ERROR,
                    "error": "Gemini Live backend requires GEMINI_API_KEY or GOOGLE_API_KEY.",
                }
            )
            return

        try:
            from google import genai
            from google.genai import types
        except ImportError:
            await send_queue.put(
                {
                    "type": ServerEventType.ERROR,
                    "error": "Gemini Live backend requires `google-genai`.",
                }
            )
            return

        response_id = f"gemini_live_resp_{context.session_id}"
        await send_queue.put({"type": ServerEventType.RESPONSE_CREATED, "response_id": response_id})

        client = genai.Client(api_key=self.api_key)
        config_kwargs: dict[str, Any] = {"response_modalities": [self.response_modality]}
        if tool_router is not None:
            config_kwargs["tools"] = _tool_declarations()
        if context.system_prompt:
            config_kwargs["system_instruction"] = context.system_prompt
        config = types.LiveConnectConfig(**config_kwargs)

        try:
            async with client.aio.live.connect(model=self.model, config=config) as session:
                await self._send_inputs(session, receive_queue)
                async for message in session.receive():
                    if interrupt_event.is_set():
                        await session.close()
                        return
                    if await self._handle_tool_call(message, session, tool_router, send_queue, response_id):
                        continue
                    await self._forward_message(message, send_queue, response_id)
        except Exception as exc:
            await send_queue.put(
                {
                    "type": ServerEventType.ERROR,
                    "error": f"Gemini Live backend error: {exc}",
                }
            )

    async def _send_inputs(self, session, receive_queue: asyncio.Queue) -> None:
        while not receive_queue.empty():
            item = receive_queue.get_nowait()
            receive_queue.task_done()
            if not isinstance(item, dict):
                continue

            if item.get("kind") == "text":
                logger.info("gemini_live.input_text text=%s", item.get("data", ""))
                await session.send_client_content(
                    turns=[{"role": "user", "parts": [{"text": item.get("data", "")}]}],
                    turn_complete=True,
                )
            elif item.get("kind") == "audio":
                audio_data = item.get("data", "")
                if isinstance(audio_data, str):
                    audio_data = base64.b64decode(audio_data)
                await session.send_realtime_input(
                    audio={
                        "data": audio_data,
                        "mime_type": "audio/pcm;rate=16000",
                    }
                )

    async def _forward_message(self, message, send_queue: asyncio.Queue, response_id: str) -> None:
        text = _extract_text(message)
        if text:
            await send_queue.put(
                {
                    "type": ServerEventType.RESPONSE_TEXT_DELTA,
                    "response_id": response_id,
                    "text": text,
                }
            )

        audio = _extract_audio(message)
        if audio:
            await send_queue.put(
                {
                    "type": ServerEventType.RESPONSE_AUDIO_DELTA,
                    "response_id": response_id,
                    "audio": audio,
                }
            )

    async def _handle_tool_call(
        self,
        message,
        session,
        tool_router: ToolRouter | None,
        send_queue: asyncio.Queue,
        response_id: str,
    ) -> bool:
        tool_call = getattr(message, "tool_call", None)
        function_calls = getattr(tool_call, "function_calls", None) if tool_call else None
        if not function_calls:
            return False

        await send_queue.put(
            {
                "type": ServerEventType.TOOL_CALL,
                "response_id": response_id,
                "tool_calls": [
                    {
                        "id": getattr(call, "id", None),
                        "name": getattr(call, "name", ""),
                        "arguments": _function_args(call),
                    }
                    for call in function_calls
                ],
            }
        )

        if tool_router is None:
            return True

        from google.genai import types

        function_responses = []
        tool_results = []
        for call in function_calls:
            name = getattr(call, "name", "")
            result = await tool_router.handle_tool_call(_air_tool_name(name), _function_args(call))
            tool_results.append(
                {
                    "id": getattr(call, "id", None),
                    "name": name,
                    "result": result,
                }
            )
            function_responses.append(
                types.FunctionResponse(
                    id=getattr(call, "id", None),
                    name=name,
                    response=result,
                )
            )

        await send_queue.put(
            {
                "type": ServerEventType.TOOL_RESULT,
                "response_id": response_id,
                "tool_results": tool_results,
            }
        )
        await session.send_tool_response(function_responses=function_responses)
        return True


def _extract_text(message) -> str | None:
    server_content = getattr(message, "server_content", None)
    if not server_content:
        return None

    model_turn = getattr(server_content, "model_turn", None)
    parts = getattr(model_turn, "parts", None) if model_turn else None
    if not parts:
        return None

    chunks = [getattr(part, "text", "") for part in parts]
    text = "".join(chunk for chunk in chunks if chunk)
    return text or None


def _extract_audio(message) -> str | None:
    server_content = getattr(message, "server_content", None)
    if not server_content:
        return None

    model_turn = getattr(server_content, "model_turn", None)
    parts = getattr(model_turn, "parts", None) if model_turn else None
    if not parts:
        return None

    for part in parts:
        inline_data = getattr(part, "inline_data", None)
        data = getattr(inline_data, "data", None) if inline_data else None
        if data:
            return base64.b64encode(data).decode("utf-8") if isinstance(data, bytes) else data
    return None


def _function_args(call) -> dict[str, Any]:
    args = getattr(call, "args", None)
    return dict(args) if args else {}


def _air_tool_name(gemini_tool_name: str) -> str:
    return {
        "home_assistant_get_states": "home_assistant.get_states",
        "home_assistant_get_state": "home_assistant.get_state",
        "home_assistant_search_entities": "home_assistant.search_entities",
        "home_assistant_call_service": "home_assistant.call_service",
    }.get(gemini_tool_name, gemini_tool_name)


def _tool_declarations() -> list[dict[str, Any]]:
    return [
        {
            "function_declarations": [
                {
                    "name": "home_assistant_get_states",
                    "description": "获取 Home Assistant 当前所有实体状态。",
                    "parameters": {
                        "type": "object",
                        "properties": {},
                    },
                },
                {
                    "name": "home_assistant_get_state",
                    "description": "获取单个 Home Assistant 实体状态。",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "entity_id": {
                                "type": "string",
                                "description": "Home Assistant entity_id，例如 light.study_light。",
                            },
                        },
                        "required": ["entity_id"],
                    },
                },
                {
                    "name": "home_assistant_search_entities",
                    "description": "按中文名称、区域或 entity_id 搜索 Home Assistant 实体。",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "query": {
                                "type": "string",
                                "description": "搜索关键词，例如 书房灯、客厅、light.study。",
                            },
                            "domain": {
                                "type": "string",
                                "description": "可选 domain，例如 light、climate。",
                            },
                            "limit": {
                                "type": "integer",
                                "description": "最多返回多少个候选实体。",
                            },
                        },
                        "required": ["query"],
                    },
                },
                {
                    "name": "home_assistant_call_service",
                    "description": "调用 Home Assistant 服务控制家庭设备。",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "domain": {
                                "type": "string",
                                "description": "Home Assistant domain，例如 light、climate。",
                            },
                            "service": {
                                "type": "string",
                                "description": "服务名，例如 turn_on、turn_off、set_temperature。",
                            },
                            "service_data": {
                                "type": "object",
                                "description": "传给服务的参数，例如 entity_id、area_id 或 temperature。",
                            },
                        },
                        "required": ["domain", "service"],
                    },
                },
            ]
        }
    ]
