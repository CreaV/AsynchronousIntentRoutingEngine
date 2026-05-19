from __future__ import annotations

from dataclasses import dataclass, field

from air_engine.cloud.skills.types import ToolHandler, ToolSpec


@dataclass(slots=True)
class RegisteredTool:
    spec: ToolSpec
    handler: ToolHandler


@dataclass(slots=True)
class SkillRegistry:
    _tools: dict[str, RegisteredTool] = field(default_factory=dict)

    def register_tool(self, spec: ToolSpec, handler: ToolHandler) -> None:
        if spec.name in self._tools:
            raise ValueError(f"Tool already registered: {spec.name}")
        self._tools[spec.name] = RegisteredTool(spec=spec, handler=handler)

    def get_tool(self, name: str) -> RegisteredTool | None:
        return self._tools.get(name)

    def list_tools(self) -> list[ToolSpec]:
        return [registered.spec for registered in self._tools.values()]
