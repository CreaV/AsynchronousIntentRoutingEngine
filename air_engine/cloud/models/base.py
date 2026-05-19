from __future__ import annotations

import asyncio
from typing import Any, Protocol

from air_engine.common.protocol import SessionContext


class ToolRouter(Protocol):
    async def handle_tool_call(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        ...


class StreamingCognitiveBackend(Protocol):
    async def stream_response(
        self,
        receive_queue: asyncio.Queue,
        send_queue: asyncio.Queue,
        interrupt_event: asyncio.Event,
        context: SessionContext,
        tool_router: ToolRouter | None = None,
    ) -> None:
        ...
