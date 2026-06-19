from __future__ import annotations

from typing import Protocol

from air_engine.common.protocol import SessionContext

# Conversation history is a list of {"role": "user"|"assistant", "content": str}.
ChatHistory = list[dict[str, str]]


class TextBackend(Protocol):
    """Cloud text LLM backend for chitchat and tool-result finalization.

    The same backend serves two distinct jobs so the cascaded main path can
    always produce real, user-facing final text:

    - ``chat``: free-form conversational reply, multi-turn aware.
    - ``finalize``: turn an internal instruction/observation prompt (produced
      by Fast/LLM agent loops) into a single spoken sentence.
    """

    async def chat(
        self,
        user_text: str,
        context: SessionContext,
        history: ChatHistory,
    ) -> str:
        ...

    async def finalize(self, instruction: str, context: SessionContext) -> str:
        ...
