from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol

from air_engine.common.protocol import SessionContext


@dataclass(frozen=True, slots=True)
class PlannerAction:
    kind: str
    tool_name: str | None = None
    arguments: dict[str, Any] | None = None
    final_text: str | None = None
    # Final answer arriving as an async iterator of sentence chunks, so the
    # reply can start playing on the edge before it is fully generated.
    final_stream: Any = None
    # Opaque per-tool-call token the model attaches to its function-call part
    # (Gemini 3 "thought signature"). It must be echoed back verbatim when the
    # tool result is fed to the next planner turn, or the backend rejects the
    # request. Backend-specific; None for planners that don't use it.
    thought_signature: bytes | None = None

    @classmethod
    def tool(
        cls,
        name: str,
        arguments: dict[str, Any],
        thought_signature: bytes | None = None,
    ) -> "PlannerAction":
        return cls(
            kind="tool",
            tool_name=name,
            arguments=arguments,
            thought_signature=thought_signature,
        )

    @classmethod
    def final(cls, text: str) -> "PlannerAction":
        return cls(kind="final", final_text=text)

    @classmethod
    def streaming_final(cls, stream: Any) -> "PlannerAction":
        return cls(kind="final", final_stream=stream)


class Planner(Protocol):
    # Planners with chat_capable=True answer non-tool requests themselves
    # (their final text IS the chat reply); others hand chitchat back to the
    # dedicated chat backend.
    chat_capable: bool

    async def next_action(
        self,
        user_text: str,
        observations: list[dict[str, Any]],
        available_tools: list[dict[str, Any]],
        context: SessionContext | None = None,
    ) -> PlannerAction:
        ...


class MockPlanner:
    chat_capable = False

    async def next_action(
        self,
        user_text: str,
        observations: list[dict[str, Any]],
        available_tools: list[dict[str, Any]],
        context: SessionContext | None = None,
    ) -> PlannerAction:
        return PlannerAction.final(user_text)
