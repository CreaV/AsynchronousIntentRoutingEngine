from __future__ import annotations

import asyncio
import base64
import random

from air_engine.common.protocol import ServerEventType, SessionContext
from air_engine.cloud.models.base import ToolRouter


def generate_mock_audio_chunk(size: int = 640) -> str:
    raw_bytes = bytes(random.getrandbits(8) for _ in range(size))
    return base64.b64encode(raw_bytes).decode("utf-8")


class MockStreamingBackend:
    """Mock streaming backend used for gateway protocol validation."""

    async def stream_response(
        self,
        receive_queue: asyncio.Queue,
        send_queue: asyncio.Queue,
        interrupt_event: asyncio.Event,
        context: SessionContext,
        tool_router: ToolRouter | None = None,
    ) -> None:
        input_items = _drain_queue(receive_queue)
        print(f"[MockBackend] Start response for {len(input_items)} input item(s).")
        await asyncio.sleep(0.5)

        if interrupt_event.is_set():
            print("[MockBackend] Interrupted before response.created.")
            return

        response_id = f"mock_resp_{context.session_id}"
        await send_queue.put(
            {
                "type": ServerEventType.RESPONSE_CREATED,
                "response_id": response_id,
            }
        )

        await send_queue.put(
            {
                "type": ServerEventType.RESPONSE_TEXT_DELTA,
                "response_id": response_id,
                "text": "收到。",
            }
        )

        for index in range(50):
            if interrupt_event.is_set():
                print(f"[MockBackend] Generation interrupted at chunk {index}.")
                break

            await send_queue.put(
                {
                    "type": ServerEventType.RESPONSE_AUDIO_DELTA,
                    "response_id": response_id,
                    "audio": generate_mock_audio_chunk(),
                }
            )
            await asyncio.sleep(0.02)

        if not interrupt_event.is_set():
            print("[MockBackend] Response generation completed.")


def _drain_queue(queue: asyncio.Queue) -> list:
    items = []
    while not queue.empty():
        try:
            items.append(queue.get_nowait())
            queue.task_done()
        except asyncio.QueueEmpty:
            break
    return items
