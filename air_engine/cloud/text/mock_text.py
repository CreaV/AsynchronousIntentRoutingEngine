from __future__ import annotations

from air_engine.cloud.text.base import ChatHistory
from air_engine.common.protocol import SessionContext


class MockText:
    """Offline text backend for development without an API key.

    Replies are clearly marked as mock so they are never mistaken for a real
    model answer, while still exercising the routing and history plumbing.
    """

    async def chat(
        self,
        user_text: str,
        context: SessionContext,
        history: ChatHistory,
    ) -> str:
        turns = len([msg for msg in history if msg.get("role") == "user"])
        return f"(mock-chat 第{turns + 1}轮) 我听到了：{user_text}"

    async def finalize(self, instruction: str, context: SessionContext) -> str:
        return "(mock) 已处理你的请求。"
