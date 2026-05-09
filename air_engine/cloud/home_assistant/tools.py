from __future__ import annotations

from typing import Any

from air_engine.cloud.home_assistant.client import HomeAssistantClient


class HomeAssistantToolRouter:
    def __init__(self, client: HomeAssistantClient) -> None:
        self.client = client

    async def handle_tool_call(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        if name == "home_assistant.get_states":
            return {"states": await self.client.get_states()}

        if name == "home_assistant.call_service":
            return await self.client.call_service(
                domain=arguments["domain"],
                service=arguments["service"],
                service_data=arguments.get("service_data", {}),
            )

        return {"error": f"Unsupported tool: {name}"}

