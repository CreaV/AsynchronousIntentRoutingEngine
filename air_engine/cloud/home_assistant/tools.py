from __future__ import annotations

import json
import os
from typing import Any

from air_engine.cloud.home_assistant.client import HomeAssistantClient


class HomeAssistantToolRouter:
    def __init__(self, client: HomeAssistantClient) -> None:
        self.client = client

    async def handle_tool_call(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        if name == "home_assistant.get_states":
            return {"states": await self.client.get_states()}

        if name == "home_assistant.get_state":
            entity_id = arguments.get("entity_id")
            if not entity_id:
                return {"error": "missing_entity_id", "message": "get_state requires entity_id."}
            return await self.client.get_state(str(entity_id))

        if name == "home_assistant.search_entities":
            return await self._search_entities(arguments)

        if name == "home_assistant.call_service":
            if not arguments.get("domain") or not arguments.get("service"):
                return {
                    "error": "missing_domain_or_service",
                    "message": "Home Assistant service calls require domain and service.",
                }
            service_data = _resolve_service_data(arguments.get("service_data", {}))
            target_error = _validate_service_target(service_data)
            if target_error:
                return target_error

            return await self.client.call_service(
                domain=arguments["domain"],
                service=arguments["service"],
                service_data=service_data,
            )

        return {"error": f"Unsupported tool: {name}"}

    async def _search_entities(self, arguments: dict[str, Any]) -> dict[str, Any]:
        query = str(arguments.get("query") or "").strip()
        domain = arguments.get("domain")
        limit = int(arguments.get("limit") or 5)
        states = await self.client.get_states()
        if isinstance(states, dict) and states.get("enabled") is False:
            return states
        if not isinstance(states, list):
            return {"error": "invalid_states_response", "states": states}

        matches = _search_states(states, query=query, domain=str(domain) if domain else None)
        limited_matches = matches[: max(1, limit)]
        return {
            "query": query,
            "domain": domain,
            "count": len(matches),
            "entities": limited_matches,
            "entity_ids": [entity["entity_id"] for entity in limited_matches],
        }


def _validate_service_target(service_data: dict[str, Any]) -> dict[str, Any] | None:
    if any(key in service_data for key in ("entity_id", "area_id", "device_id")):
        return None
    return {
        "error": "missing_target",
        "message": "Home Assistant service calls require entity_id, area_id, or device_id.",
    }


def _resolve_service_data(service_data: dict[str, Any]) -> dict[str, Any]:
    resolved = dict(service_data)
    if any(key in resolved for key in ("entity_id", "area_id", "device_id")):
        return resolved

    area = resolved.get("area")
    domain = resolved.get("domain")
    if not area or not domain:
        return resolved

    entity_id = _entity_id_for_area_domain(str(area), str(domain))
    if entity_id:
        resolved["entity_id"] = entity_id
        resolved.pop("area", None)
        resolved.pop("domain", None)
    return resolved


def _entity_id_for_area_domain(area: str, domain: str) -> str | None:
    mapping = _load_area_entity_map()
    return mapping.get(f"{area}:{domain}") or mapping.get(area)


def _load_area_entity_map() -> dict[str, str]:
    raw_mapping = os.getenv("AIR_HA_AREA_ENTITY_MAP", "")
    if not raw_mapping:
        return {}
    try:
        parsed = json.loads(raw_mapping)
    except json.JSONDecodeError:
        return {}
    if not isinstance(parsed, dict):
        return {}
    return {str(key): str(value) for key, value in parsed.items()}


def _search_states(
    states: list[dict[str, Any]],
    query: str,
    domain: str | None,
) -> list[dict[str, Any]]:
    scored: list[tuple[int, dict[str, Any]]] = []
    normalized_query = _normalize(query)
    area_query = normalized_query.removesuffix("灯") if domain == "light" else normalized_query
    for state in states:
        entity_id = str(state.get("entity_id") or "")
        if domain and not entity_id.startswith(f"{domain}."):
            continue

        attributes = state.get("attributes") if isinstance(state.get("attributes"), dict) else {}
        friendly_name = str(attributes.get("friendly_name") or entity_id)
        haystack = _normalize(f"{entity_id} {friendly_name}")
        score = _match_score(haystack, normalized_query, area_query, domain)
        if score <= 0:
            continue

        scored.append(
            (
                score,
                {
                    "entity_id": entity_id,
                    "name": friendly_name,
                    "state": state.get("state"),
                    "domain": entity_id.split(".", 1)[0] if "." in entity_id else "",
                    "score": score,
                },
            )
        )

    scored.sort(key=lambda item: item[0], reverse=True)
    return [item[1] for item in scored]


def _match_score(
    haystack: str,
    normalized_query: str,
    area_query: str,
    domain: str | None,
) -> int:
    score = 0
    if normalized_query and normalized_query in haystack:
        score += 10
    if area_query and area_query in haystack:
        score += 6
    if domain == "light" and "灯" in normalized_query:
        score += 2
    return score


def _normalize(value: str) -> str:
    return value.lower().replace(" ", "").replace("_", "").replace("-", "")
