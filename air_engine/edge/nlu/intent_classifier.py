from __future__ import annotations

from air_engine.common.intents import IntentResult, IntentRoute


class FastIntentClassifier:
    """Small deterministic classifier for latency-sensitive home commands."""

    def classify(self, text: str) -> IntentResult:
        normalized = text.strip()
        if not normalized:
            return IntentResult(name="empty", confidence=1.0, route=IntentRoute.REJECT, text=text)

        light_result = self._classify_light(normalized)
        if light_result:
            return light_result

        climate_result = self._classify_climate(normalized)
        if climate_result:
            return climate_result

        return IntentResult(
            name="cloud.fallback",
            confidence=0.5,
            route=IntentRoute.CLOUD,
            text=text,
        )

    def _classify_light(self, text: str) -> IntentResult | None:
        if "灯" not in text:
            return None

        if any(word in text for word in ("打开", "开灯", "开一下")):
            return IntentResult(
                name="home_assistant.call_service",
                confidence=0.92,
                route=IntentRoute.LOCAL,
                slots={
                    "domain": "light",
                    "service": "turn_on",
                    "service_data": self._entity_service_data(text, "light"),
                },
                text=text,
            )

        if any(word in text for word in ("关闭", "关灯", "关掉")):
            return IntentResult(
                name="home_assistant.call_service",
                confidence=0.92,
                route=IntentRoute.LOCAL,
                slots={
                    "domain": "light",
                    "service": "turn_off",
                    "service_data": self._entity_service_data(text, "light"),
                },
                text=text,
            )

        return None

    def _classify_climate(self, text: str) -> IntentResult | None:
        if not any(word in text for word in ("空调", "温度", "制冷", "制热")):
            return None

        if any(word in text for word in ("打开", "开空调")):
            return IntentResult(
                name="home_assistant.call_service",
                confidence=0.9,
                route=IntentRoute.LOCAL,
                slots={
                    "domain": "climate",
                    "service": "turn_on",
                    "service_data": self._entity_service_data(text, "climate"),
                },
                text=text,
            )

        if any(word in text for word in ("关闭", "关空调", "关掉")):
            return IntentResult(
                name="home_assistant.call_service",
                confidence=0.9,
                route=IntentRoute.LOCAL,
                slots={
                    "domain": "climate",
                    "service": "turn_off",
                    "service_data": self._entity_service_data(text, "climate"),
                },
                text=text,
            )

        return IntentResult(name="cloud.fallback", confidence=0.7, route=IntentRoute.CLOUD, text=text)

    def _entity_service_data(self, text: str, domain: str) -> dict[str, str]:
        area = self._extract_area(text)
        if not area:
            return {}
        return {"area": area, "domain": domain}

    def _extract_area(self, text: str) -> str | None:
        for area in ("客厅", "卧室", "主卧", "次卧", "厨房", "书房", "阳台", "卫生间"):
            if area in text:
                return area
        return None

