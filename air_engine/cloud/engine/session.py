from __future__ import annotations

import asyncio
from typing import Protocol

from fastapi import WebSocket

from air_engine.common.protocol import ClientEvent, ClientEventType, SessionContext


class StreamingModel(Protocol):
    async def stream_response(
        self,
        send_queue: asyncio.Queue,
        interrupt_event: asyncio.Event,
        context: SessionContext,
    ) -> None:
        ...


class ToolRouter(Protocol):
    async def handle_tool_call(self, name: str, arguments: dict) -> dict:
        ...


class CognitiveSession:
    def __init__(
        self,
        websocket: WebSocket,
        context: SessionContext,
        model: StreamingModel,
        tool_router: ToolRouter,
    ) -> None:
        self.websocket = websocket
        self.context = context
        self.model = model
        self.tool_router = tool_router
        self.receive_queue: asyncio.Queue = asyncio.Queue()
        self.send_queue: asyncio.Queue = asyncio.Queue()
        self.interrupt_event = asyncio.Event()
        self._send_task: asyncio.Task | None = None
        self._model_task: asyncio.Task | None = None

    async def start(self) -> None:
        self._send_task = asyncio.create_task(self._send_worker())

    async def handle_event(self, event: ClientEvent) -> None:
        if event.type == ClientEventType.SESSION_UPDATE:
            self._update_context(event.payload)
        elif event.type == ClientEventType.INPUT_AUDIO_APPEND:
            await self.receive_queue.put(event.payload.get("audio"))
        elif event.type == ClientEventType.INPUT_AUDIO_COMMIT:
            await self._start_model_response()
        elif event.type == ClientEventType.INPUT_TEXT_COMMIT:
            await self.receive_queue.put(event.payload.get("text"))
            await self._start_model_response()
        elif event.type == ClientEventType.INTERRUPT:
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
            self._model_task.cancel()

        self._model_task = asyncio.create_task(
            self.model.stream_response(
                self.send_queue,
                self.interrupt_event,
                self.context,
            )
        )

    async def _send_worker(self) -> None:
        try:
            while True:
                message = await self.send_queue.get()
                await self.websocket.send_json(message)
                self.send_queue.task_done()
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            print(f"[Send Worker Error]: {exc}")

    def _clear_send_queue(self) -> None:
        while not self.send_queue.empty():
            try:
                self.send_queue.get_nowait()
                self.send_queue.task_done()
            except asyncio.QueueEmpty:
                break
