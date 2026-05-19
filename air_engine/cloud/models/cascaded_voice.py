from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Protocol

from air_engine.cloud.models.base import ToolRouter
from air_engine.common.protocol import ServerEventType, SessionContext


class CloudAsr(Protocol):
    async def transcribe(self, audio_items: list[str], context: SessionContext) -> str:
        ...


class CloudLlm(Protocol):
    async def complete(self, text: str, context: SessionContext) -> str:
        ...


class CloudTts(Protocol):
    async def synthesize(self, text: str, context: SessionContext) -> list[str]:
        ...


class PassthroughTextAsr:
    async def transcribe(self, audio_items: list[str], context: SessionContext) -> str:
        return ""


class EchoLlm:
    async def complete(self, text: str, context: SessionContext) -> str:
        return f"收到：{text}" if text else "收到。"


class SilentTts:
    async def synthesize(self, text: str, context: SessionContext) -> list[str]:
        return []


@dataclass(slots=True)
class CascadedVoiceBackend:
    """ASR -> LLM -> TTS backend.

    This is the practical cloud path for non-native-audio deployments. The
    concrete ASR/LLM/TTS adapters can be replaced independently while the
    cloud gateway protocol remains unchanged.
    """

    asr: CloudAsr
    llm: CloudLlm
    tts: CloudTts

    @classmethod
    def mock(cls) -> "CascadedVoiceBackend":
        return cls(asr=PassthroughTextAsr(), llm=EchoLlm(), tts=SilentTts())

    async def stream_response(
        self,
        receive_queue: asyncio.Queue,
        send_queue: asyncio.Queue,
        interrupt_event: asyncio.Event,
        context: SessionContext,
        tool_router: ToolRouter | None = None,
    ) -> None:
        input_items = _drain_queue(receive_queue)
        text_items = [
            item.get("data", "")
            for item in input_items
            if isinstance(item, dict) and item.get("kind") == "text"
        ]
        audio_items = [
            item.get("data", "")
            for item in input_items
            if isinstance(item, dict) and item.get("kind") == "audio"
        ]

        user_text = "\n".join(text_items).strip()
        if not user_text and audio_items:
            user_text = await self.asr.transcribe(audio_items, context)

        response_id = f"cascade_resp_{context.session_id}"
        await send_queue.put({"type": ServerEventType.RESPONSE_CREATED, "response_id": response_id})

        if interrupt_event.is_set():
            return

        answer = await self.llm.complete(user_text, context)
        await send_queue.put(
            {
                "type": ServerEventType.RESPONSE_TEXT_DELTA,
                "response_id": response_id,
                "text": answer,
            }
        )

        for audio in await self.tts.synthesize(answer, context):
            if interrupt_event.is_set():
                return
            await send_queue.put(
                {
                    "type": ServerEventType.RESPONSE_AUDIO_DELTA,
                    "response_id": response_id,
                    "audio": audio,
                }
            )


def _drain_queue(queue: asyncio.Queue) -> list:
    items = []
    while not queue.empty():
        try:
            items.append(queue.get_nowait())
            queue.task_done()
        except asyncio.QueueEmpty:
            break
    return items
