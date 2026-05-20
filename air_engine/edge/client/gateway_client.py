from __future__ import annotations

import asyncio
import base64
import json
from collections.abc import Awaitable, Callable
from typing import Any

import websockets

ServerEventHandler = Callable[[dict[str, Any]], Awaitable[None]]


class GatewayClient:
    def __init__(self, url: str) -> None:
        self.url = url
        self._websocket: Any | None = None
        self._receive_task: asyncio.Task | None = None

    @property
    def is_connected(self) -> bool:
        return self._websocket is not None and self._websocket.close_code is None

    async def connect(self, context: dict[str, Any] | None = None) -> None:
        if self.is_connected:
            return

        self._websocket = await websockets.connect(self.url)
        await self.send_session_update(context or {})

    async def run(self, on_event: ServerEventHandler | None = None) -> None:
        await self.connect()
        if on_event is not None:
            await self.receive_forever(on_event)

    async def close(self) -> None:
        if self._receive_task and not self._receive_task.done():
            self._receive_task.cancel()
        if self.is_connected:
            await self._websocket.close()
        self._websocket = None

    async def start_receiving(self, on_event: ServerEventHandler) -> None:
        await self.connect()
        if self._receive_task and not self._receive_task.done():
            return
        self._receive_task = asyncio.create_task(self.receive_forever(on_event))

    async def receive_forever(self, on_event: ServerEventHandler) -> None:
        await self.connect()
        assert self._websocket is not None

        async for raw_message in self._websocket:
            try:
                message = json.loads(raw_message)
            except json.JSONDecodeError:
                continue
            await on_event(message)

    async def send_session_update(self, context: dict[str, Any]) -> None:
        await self._send({"type": "session.update", "context": context})

    async def send_text_for_cloud_fallback(self, text: str) -> None:
        await self.send_session_update({"input_mode": "edge_asr_text"})
        await self._send(
            {
                "type": "input_text_buffer.commit",
                "text": text,
            }
        )

    async def send_audio_for_cloud_fallback(
        self,
        audio_chunks: list[bytes],
        sample_rate: int = 16000,
    ) -> None:
        await self.send_session_update(
            {
                "input_mode": "edge_audio_fallback",
                "sample_rate": sample_rate,
            }
        )
        for chunk in audio_chunks:
            await self._send(
                {
                    "type": "input_audio_buffer.append",
                    "audio": base64.b64encode(chunk).decode("utf-8"),
                }
            )
        await self._send({"type": "input_audio_buffer.commit"})

    async def send_interrupt(self) -> None:
        await self._send({"type": "client.interrupt"})

    async def _send(self, message: dict[str, Any]) -> None:
        await self.connect()
        assert self._websocket is not None
        await self._websocket.send(json.dumps(message))
