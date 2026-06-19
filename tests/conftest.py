from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from air_engine.common.protocol import SessionContext


class DummyToolRouter:
    """Minimal ToolRouter with scriptable tool results and tool specs."""

    def __init__(
        self,
        results: dict[str, Any] | None = None,
        tool_names: list[str] | None = None,
    ) -> None:
        self.results = results or {}
        self.tool_names = tool_names or []
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def list_tool_specs(self) -> list[Any]:
        return [
            SimpleNamespace(
                name=name,
                description="",
                parameters={},
                skill="test",
                read_only=True,
                destructive=False,
            )
            for name in self.tool_names
        ]

    async def handle_tool_call(self, name: str, arguments: dict[str, Any]) -> Any:
        self.calls.append((name, arguments))
        if name in self.results:
            return self.results[name]
        return {}


@pytest.fixture
def context() -> SessionContext:
    return SessionContext(session_id="test")


@pytest.fixture
def send_queue() -> asyncio.Queue:
    return asyncio.Queue()
