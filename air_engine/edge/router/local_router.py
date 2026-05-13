from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from air_engine.common.routing import IntentDomain, IntentRequest, RouteTarget
from air_engine.edge.home_assistant.local_client import LocalHomeAssistantClient
from air_engine.edge.mqtt.local_client import LocalMqttClient
from air_engine.edge.system.local_client import LocalSystemClient


@dataclass(slots=True)
class LocalRouteResult:
    handled: bool
    message: str | None = None
    payload: dict[str, Any] = field(default_factory=dict)


class LocalIntentRouter:
    def __init__(
        self,
        home_assistant: LocalHomeAssistantClient,
        mqtt: LocalMqttClient | None = None,
        system: LocalSystemClient | None = None,
    ) -> None:
        self.home_assistant = home_assistant
        self.mqtt = mqtt or LocalMqttClient.from_env()
        self.system = system or LocalSystemClient.from_env()

    async def route(self, request: IntentRequest) -> LocalRouteResult:
        if request.target != RouteTarget.LOCAL:
            return LocalRouteResult(handled=False)

        if request.domain == IntentDomain.HOME_ASSISTANT:
            return await self._route_home_assistant(request)

        if request.domain == IntentDomain.MQTT:
            return await self._route_mqtt(request)

        if request.domain == IntentDomain.SYSTEM:
            return await self._route_system(request)

        return LocalRouteResult(
            handled=False,
            message=f"Unsupported local domain: {request.domain.value}",
        )

    async def _route_home_assistant(self, request: IntentRequest) -> LocalRouteResult:
        if request.action != "call_service":
            return LocalRouteResult(
                handled=False,
                message=f"Unsupported Home Assistant action: {request.action}",
            )

        payload = await self.home_assistant.execute_intent(request.arguments)
        return LocalRouteResult(
            handled=True,
            message="已执行",
            payload={"home_assistant": payload},
        )

    async def _route_mqtt(self, request: IntentRequest) -> LocalRouteResult:
        if request.action != "publish":
            return LocalRouteResult(
                handled=False,
                message=f"Unsupported MQTT action: {request.action}",
            )

        payload = await self.mqtt.publish(
            topic=request.arguments["topic"],
            payload=request.arguments.get("payload", ""),
            qos=int(request.arguments.get("qos", 0)),
            retain=bool(request.arguments.get("retain", False)),
        )
        return LocalRouteResult(
            handled=True,
            message="已发送",
            payload={"mqtt": payload},
        )

    async def _route_system(self, request: IntentRequest) -> LocalRouteResult:
        if request.action != "run":
            return LocalRouteResult(
                handled=False,
                message=f"Unsupported system action: {request.action}",
            )

        payload = await self.system.run_action(
            name=str(request.arguments["name"]),
            arguments=request.arguments.get("arguments", {}),
        )
        return LocalRouteResult(
            handled=bool(payload.get("allowed")),
            message="已执行" if payload.get("allowed") else payload.get("reason"),
            payload={"system": payload},
        )
