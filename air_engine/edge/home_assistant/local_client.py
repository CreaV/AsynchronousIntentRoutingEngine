from __future__ import annotations

from typing import Any

from air_engine.cloud.home_assistant.client import HomeAssistantClient


class LocalHomeAssistantClient(HomeAssistantClient):
    async def execute_intent(self, slots: dict[str, Any]) -> dict[str, Any]:
        service_data = dict(slots.get("service_data", {}))
        area = service_data.pop("area", None)
        if area and "entity_id" not in service_data:
            service_data["area_id"] = area

        return await self.call_service(
            domain=slots["domain"],
            service=slots["service"],
            service_data=service_data,
        )

