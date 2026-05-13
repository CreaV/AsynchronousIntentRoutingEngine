from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any

from air_engine.common.intents import IntentResult, IntentRoute


class IntentDomain(str, Enum):
    HOME_ASSISTANT = "home_assistant"
    MQTT = "mqtt"
    SYSTEM = "system"
    CHAT = "chat"
    EXTERNAL_API = "external_api"
    UNKNOWN = "unknown"


class RouteTarget(str, Enum):
    LOCAL = "local"
    CLOUD = "cloud"
    REJECT = "reject"


@dataclass(slots=True)
class IntentRequest:
    domain: IntentDomain
    action: str
    arguments: dict[str, Any] = field(default_factory=dict)
    target: RouteTarget = RouteTarget.CLOUD
    confidence: float = 0.0
    text: str = ""
    source: str = "edge_nlu"

    @property
    def is_local(self) -> bool:
        return self.target == RouteTarget.LOCAL

    @property
    def is_cloud(self) -> bool:
        return self.target == RouteTarget.CLOUD

    @property
    def is_rejected(self) -> bool:
        return self.target == RouteTarget.REJECT


def intent_result_to_request(intent: IntentResult, source: str = "edge_nlu") -> IntentRequest:
    if intent.route == IntentRoute.REJECT:
        return IntentRequest(
            domain=IntentDomain.UNKNOWN,
            action=intent.name,
            arguments=intent.slots,
            target=RouteTarget.REJECT,
            confidence=intent.confidence,
            text=intent.text,
            source=source,
        )

    if intent.name.startswith("home_assistant."):
        return IntentRequest(
            domain=IntentDomain.HOME_ASSISTANT,
            action=intent.name.removeprefix("home_assistant."),
            arguments=intent.slots,
            target=_route_target(intent.route),
            confidence=intent.confidence,
            text=intent.text,
            source=source,
        )

    if intent.name.startswith("mqtt."):
        return IntentRequest(
            domain=IntentDomain.MQTT,
            action=intent.name.removeprefix("mqtt."),
            arguments=intent.slots,
            target=_route_target(intent.route),
            confidence=intent.confidence,
            text=intent.text,
            source=source,
        )

    if intent.name.startswith("system."):
        return IntentRequest(
            domain=IntentDomain.SYSTEM,
            action=intent.name.removeprefix("system."),
            arguments=intent.slots,
            target=_route_target(intent.route),
            confidence=intent.confidence,
            text=intent.text,
            source=source,
        )

    if intent.name in {"chat", "cloud.fallback"}:
        return IntentRequest(
            domain=IntentDomain.CHAT,
            action="ask",
            arguments={"text": intent.text},
            target=RouteTarget.CLOUD,
            confidence=intent.confidence,
            text=intent.text,
            source=source,
        )

    return IntentRequest(
        domain=IntentDomain.UNKNOWN,
        action=intent.name,
        arguments=intent.slots,
        target=_route_target(intent.route),
        confidence=intent.confidence,
        text=intent.text,
        source=source,
    )


def _route_target(route: IntentRoute) -> RouteTarget:
    if route == IntentRoute.LOCAL:
        return RouteTarget.LOCAL
    if route == IntentRoute.REJECT:
        return RouteTarget.REJECT
    return RouteTarget.CLOUD
