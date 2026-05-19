from __future__ import annotations

import asyncio
import os

from fastapi import WebSocket

from air_engine.cloud.agent import RoutePolicy
from air_engine.cloud.models.base import StreamingCognitiveBackend, ToolRouter
from air_engine.common.logging import get_logger
from air_engine.common.protocol import ClientEvent, ClientEventType, SessionContext

logger = get_logger(__name__)


class CognitiveSession:
    def __init__(
        self,
        websocket: WebSocket,
        context: SessionContext,
        model: StreamingCognitiveBackend,
        tool_router: ToolRouter,
    ) -> None:
        self.websocket = websocket
        self.context = context
        self.model = model
        self.tool_router = tool_router
        self.receive_queue: asyncio.Queue = asyncio.Queue()
        self.send_queue: asyncio.Queue = asyncio.Queue()
        self.interrupt_event = asyncio.Event()
        self._audio_delta_send_count = 0
        self._send_task: asyncio.Task | None = None
        self._model_task: asyncio.Task | None = None

    async def start(self) -> None:
        self._send_task = asyncio.create_task(self._send_worker())

    async def handle_event(self, event: ClientEvent) -> None:
        if event.type == ClientEventType.SESSION_UPDATE:
            logger.info("session.update session_id=%s payload=%s", self.context.session_id, event.payload)
            self._update_context(event.payload)
        elif event.type == ClientEventType.INPUT_AUDIO_APPEND:
            await self.receive_queue.put({"kind": "audio", "data": event.payload.get("audio")})
        elif event.type == ClientEventType.INPUT_AUDIO_COMMIT:
            logger.info("input_audio.commit session_id=%s", self.context.session_id)
            await self._start_model_response()
        elif event.type == ClientEventType.INPUT_TEXT_COMMIT:
            raw_text = str(event.payload.get("text") or "")
            logger.info("input_text.commit session_id=%s text=%s", self.context.session_id, raw_text)
            text = await self._prepare_text_input_for_model(raw_text)
            await self.receive_queue.put({"kind": "text", "data": text})
            await self._start_model_response()
        elif event.type == ClientEventType.INTERRUPT:
            logger.info("client.interrupt session_id=%s", self.context.session_id)
            await self.interrupt()

    async def interrupt(self) -> None:
        self.interrupt_event.set()
        self._clear_send_queue()

    async def close(self) -> None:
        if self._send_task:
            self._send_task.cancel()
        if self._model_task and not self._model_task.done():
            self._model_task.cancel()

    def _update_context(self, payload: dict) -> None:
        context = payload.get("context") or {}
        self.context.home_id = context.get("home_id", self.context.home_id)
        self.context.user_id = context.get("user_id", self.context.user_id)
        self.context.locale = context.get("locale", self.context.locale)
        self.context.system_prompt = context.get("system_prompt", self.context.system_prompt)

    async def _start_model_response(self) -> None:
        self.interrupt_event.clear()
        if self._model_task and not self._model_task.done():
            logger.info("model.cancel_previous session_id=%s", self.context.session_id)
            self._model_task.cancel()

        logger.info("model.start_response session_id=%s", self.context.session_id)
        self._model_task = asyncio.create_task(
            self.model.stream_response(
                self.receive_queue,
                self.send_queue,
                self.interrupt_event,
                self.context,
                self.tool_router,
            )
        )

    async def _prepare_text_input_for_model(self, text: str) -> str:
        if not _cloud_tool_gate_enabled():
            logger.info("voice.input_text session_id=%s text=%s", self.context.session_id, text)
            return text

        result = await RoutePolicy(self.tool_router, self.send_queue, self.context).prepare_text_for_model(text)
        logger.info(
            "voice.input_text session_id=%s route=%s handled=%s text=%s",
            self.context.session_id,
            result.route,
            result.handled,
            result.text_for_model,
        )
        if result.handled:
            logger.info(
                "voice.output_text session_id=%s route=%s text=%s",
                self.context.session_id,
                result.route,
                result.text_for_model,
            )
            return _exact_speech_prompt(result.text_for_model)
        return result.text_for_model

    async def _send_worker(self) -> None:
        try:
            while True:
                message = await self.send_queue.get()
                self._log_send(message)
                await self.websocket.send_json(message)
                self.send_queue.task_done()
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            print(f"[Send Worker Error]: {exc}")

    def _log_send(self, message: dict) -> None:
        event_type = message.get("type")
        if event_type == "response.audio.delta":
            self._audio_delta_send_count += 1
            if self._audio_delta_send_count == 1 or self._audio_delta_send_count % 20 == 0:
                logger.info(
                    "server.send_audio session_id=%s chunks=%s",
                    self.context.session_id,
                    self._audio_delta_send_count,
                )
            return

        logger.info("server.send session_id=%s type=%s", self.context.session_id, event_type)

    def _clear_send_queue(self) -> None:
        while not self.send_queue.empty():
            try:
                self.send_queue.get_nowait()
                self.send_queue.task_done()
            except asyncio.QueueEmpty:
                break


def _cloud_tool_gate_enabled() -> bool:
    return os.getenv("AIR_CLOUD_TOOL_GATE", "1").lower() not in {"0", "false", "no", "off"}


def _exact_speech_prompt(text: str) -> str:
    return (
        "请只把 <air_speech> 标签中的内容作为语音逐字播报。"
        "不要回答、不要解释、不要改写、不要添加任何开场白或结束语。\n"
        f"<air_speech>{text}</air_speech>"
    )
