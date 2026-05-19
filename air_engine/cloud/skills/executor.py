from __future__ import annotations

from typing import Any

from air_engine.cloud.skills.registry import SkillRegistry
from air_engine.cloud.skills.types import ToolSpec
from air_engine.common.logging import get_logger

logger = get_logger(__name__)


class ToolExecutor:
    def __init__(self, registry: SkillRegistry) -> None:
        self.registry = registry

    def list_tool_specs(self) -> list[ToolSpec]:
        return self.registry.list_tools()

    async def handle_tool_call(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        registered = self.registry.get_tool(name)
        if registered is None:
            return {"error": "unsupported_tool", "message": f"Unsupported tool: {name}"}

        logger.info(
            "tool_executor.call name=%s skill=%s args=%s",
            name,
            registered.spec.skill,
            arguments,
        )
        try:
            result = await registered.handler(arguments)
        except Exception as exc:
            logger.exception("tool_executor.error name=%s", name)
            return {"error": "tool_execution_error", "message": str(exc)}

        logger.info("tool_executor.result name=%s result=%s", name, _summarize_result(result))
        return result


def _summarize_result(result: dict[str, Any]) -> dict[str, Any]:
    if "states" in result and isinstance(result["states"], list):
        return {"states_count": len(result["states"])}
    if "entities" in result and isinstance(result["entities"], list):
        return {
            "query": result.get("query"),
            "count": result.get("count"),
            "entity_ids": result.get("entity_ids"),
        }
    return result
