from __future__ import annotations

from air_engine.cloud.home_assistant.tools import HomeAssistantToolRouter
from air_engine.cloud.skills.registry import SkillRegistry
from air_engine.cloud.skills.types import ToolSpec


def create_home_assistant_skill(router: HomeAssistantToolRouter) -> SkillRegistry:
    registry = SkillRegistry()
    register_home_assistant_tools(registry, router)
    return registry


def register_home_assistant_tools(
    registry: SkillRegistry,
    router: HomeAssistantToolRouter,
) -> None:
    registry.register_tool(
        ToolSpec(
            name="home_assistant.get_states",
            skill="home_assistant",
            description="获取 Home Assistant 全量实体状态。",
            parameters={"type": "object", "properties": {}},
            read_only=True,
        ),
        lambda args: router.handle_tool_call("home_assistant.get_states", args),
    )
    registry.register_tool(
        ToolSpec(
            name="home_assistant.search_entities",
            skill="home_assistant",
            description="按中文名称、区域或 entity_id 搜索 Home Assistant 实体。",
            parameters={
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "domain": {"type": "string"},
                    "limit": {"type": "integer"},
                },
                "required": ["query"],
            },
            read_only=True,
        ),
        lambda args: router.handle_tool_call("home_assistant.search_entities", args),
    )
    registry.register_tool(
        ToolSpec(
            name="home_assistant.get_state",
            skill="home_assistant",
            description="获取单个 Home Assistant 实体状态。",
            parameters={
                "type": "object",
                "properties": {
                    "entity_id": {"type": "string"},
                },
                "required": ["entity_id"],
            },
            read_only=True,
        ),
        lambda args: router.handle_tool_call("home_assistant.get_state", args),
    )
    registry.register_tool(
        ToolSpec(
            name="home_assistant.call_service",
            skill="home_assistant",
            description="调用 Home Assistant 服务控制家庭设备。",
            parameters={
                "type": "object",
                "properties": {
                    "domain": {"type": "string"},
                    "service": {"type": "string"},
                    "service_data": {"type": "object"},
                },
                "required": ["domain", "service"],
            },
            destructive=True,
        ),
        lambda args: router.handle_tool_call("home_assistant.call_service", args),
    )
