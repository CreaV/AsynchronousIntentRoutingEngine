from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol


@dataclass(frozen=True, slots=True)
class PlannerAction:
    kind: str
    tool_name: str | None = None
    arguments: dict[str, Any] | None = None
    final_text: str | None = None

    @classmethod
    def tool(cls, name: str, arguments: dict[str, Any]) -> "PlannerAction":
        return cls(kind="tool", tool_name=name, arguments=arguments)

    @classmethod
    def final(cls, text: str) -> "PlannerAction":
        return cls(kind="final", final_text=text)


class Planner(Protocol):
    async def next_action(
        self,
        user_text: str,
        observations: list[dict[str, Any]],
        available_tools: list[dict[str, Any]],
    ) -> PlannerAction:
        ...


class MockPlanner:
    async def next_action(
        self,
        user_text: str,
        observations: list[dict[str, Any]],
        available_tools: list[dict[str, Any]],
    ) -> PlannerAction:
        return PlannerAction.final(user_text)
