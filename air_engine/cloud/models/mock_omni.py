from __future__ import annotations

import asyncio
import base64
import random

from air_engine.common.protocol import ServerEventType, SessionContext


def generate_mock_audio_chunk(size: int = 640) -> str:
    raw_bytes = bytes(random.getrandbits(8) for _ in range(size))
    return base64.b64encode(raw_bytes).decode("utf-8")


class MockOmniModel:
    """Mock streaming multimodal model used for gateway protocol validation."""

    async def stream_response(
        self,
        send_queue: asyncio.Queue,
        interrupt_event: asyncio.Event,
        context: SessionContext,
    ) -> None:
        print("[LLM] Start generating response in 500ms...")
        await asyncio.sleep(0.5)

        if interrupt_event.is_set():
            print("[LLM] Interrupted before response.created.")
            return

        response_id = f"mock_resp_{context.session_id}"
        await send_queue.put(
            {
                "type": ServerEventType.RESPONSE_CREATED,
                "response_id": response_id,
            }
        )

        for i in range(50):
            if interrupt_event.is_set():
                print(f"[LLM] Generation interrupted at chunk {i}.")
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
            print("[LLM] Response generation completed.")

