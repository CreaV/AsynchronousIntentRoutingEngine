from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from air_engine.cloud.models.base import ToolRouter
from air_engine.common.logging import get_logger
from air_engine.common.protocol import ServerEventType, SessionContext
from air_engine.common.routing import IntentDomain, IntentRequest, intent_result_to_request
from air_engine.edge.nlu.intent_classifier import FastIntentClassifier

logger = get_logger(__name__)


@dataclass(slots=True)
class AgentLoopResult:
    text_for_model: str
    handled: bool = False
    route: str = "chat"
    # True when text_for_model is already user-facing final text; False when it
    # is an internal prompt that still needs a text backend to finalize.
    is_final_text: bool = False
    # When set, the final text arrives as an async iterator of sentence chunks
    # (streaming chat); text_for_model is empty and the session streams each
    # sentence downstream as its own response.text.delta.
    text_stream: Any = None


class FastHomeControlLoop:
    def __init__(self, tool_router: ToolRouter, send_queue, context: SessionContext) -> None:
        self.tool_router = tool_router
        self.send_queue = send_queue
        self.context = context
        self.intent_classifier = FastIntentClassifier()
        self.step = 0

    async def run_for_text(self, text: str) -> AgentLoopResult:
        self._log_step("start", text=text)
        intent = self.intent_classifier.classify(text)
        request = intent_result_to_request(intent, source="cloud_agent_loop")
        self._log_step(
            "route",
            intent=intent.name,
            confidence=round(intent.confidence, 2),
            target=request.target.value,
            domain=request.domain.value,
            action=request.action,
            arguments=request.arguments,
        )
        if not intent.is_local_ready or request.domain != IntentDomain.HOME_ASSISTANT:
            self._log_step("handoff_to_model", reason="not_home_assistant_fast_path")
            return AgentLoopResult(text_for_model=text, handled=False, route="chat")

        result = await self._handle_home_assistant_request(text, request)
        self._log_step(
            "finish",
            handled=True,
            final_tool=result["tool_name"],
            result=_summarize_tool_result(result["result"]),
        )
        return AgentLoopResult(
            text_for_model=_tool_result_prompt(text, result["tool_name"], result["result"]),
            handled=True,
            route="fast_home_control",
        )

    async def _handle_home_assistant_request(
        self,
        user_text: str,
        request: IntentRequest,
    ) -> dict[str, Any]:
        service_data = dict(request.arguments.get("service_data", {}))
        self._log_step("prepare_service_data", service_data=service_data)
        if not _has_explicit_target(service_data):
            search_args = _search_arguments(user_text, service_data, request.arguments.get("domain"))
            self._log_step("search_entities", arguments=search_args)
            search_result = await self._call_tool("home_assistant.search_entities", search_args)
            self._log_step("search_candidates", **_summarize_search_result(search_result))
            search_error = _search_error(search_result)
            if search_error:
                self._log_step("stop_before_service_call", reason=search_error.get("error"))
                return {
                    "tool_name": "home_assistant.search_entities",
                    "result": search_error,
                }
            service_data = _service_data_with_search_result(service_data, search_result)
            self._log_step(
                "resolved_target",
                service_data=service_data,
                strategy=_selection_strategy(search_result),
            )

        arguments = {
            "domain": request.arguments.get("domain"),
            "service": request.arguments.get("service"),
            "service_data": service_data,
        }
        self._log_step("call_service", arguments=arguments)
        result = await self._call_tool("home_assistant.call_service", arguments)
        return {"tool_name": "home_assistant.call_service", "result": result}

    async def _call_tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        call_id = f"agent_{self.context.session_id}_{name.replace('.', '_')}"
        logger.info(
            "agent.tool_call session_id=%s call_id=%s name=%s args=%s",
            self.context.session_id,
            call_id,
            name,
            arguments,
        )
        await self.send_queue.put(
            {
                "type": ServerEventType.TOOL_CALL,
                "response_id": call_id,
                "tool_calls": [
                    {
                        "id": call_id,
                        "name": name.replace(".", "_"),
                        "arguments": arguments,
                    }
                ],
            }
        )
        result = await self.tool_router.handle_tool_call(name, arguments)
        logger.info(
            "agent.tool_result session_id=%s call_id=%s name=%s result=%s",
            self.context.session_id,
            call_id,
            name,
            _summarize_tool_result(result),
        )
        await self.send_queue.put(
            {
                "type": ServerEventType.TOOL_RESULT,
                "response_id": call_id,
                "tool_results": [
                    {
                        "id": call_id,
                        "name": name.replace(".", "_"),
                        "result": result,
                    }
                ],
            }
        )
        return result

    def _log_step(self, event: str, **fields: Any) -> None:
        self.step += 1
        logger.info(
            "fast_home_control.trace session_id=%s step=%s event=%s %s",
            self.context.session_id,
            self.step,
            event,
            _format_trace_fields(fields),
        )


def _has_explicit_target(service_data: dict[str, Any]) -> bool:
    return any(key in service_data for key in ("entity_id", "area_id", "device_id"))


def _search_arguments(
    user_text: str,
    service_data: dict[str, Any],
    domain: Any,
) -> dict[str, Any]:
    query = str(service_data.get("area") or user_text)
    if domain == "light" and "灯" not in query:
        query = f"{query}灯"
    return {
        "query": query,
        "domain": domain,
        "limit": 5,
    }


def _service_data_with_search_result(
    service_data: dict[str, Any],
    search_result: dict[str, Any],
) -> dict[str, Any]:
    resolved = dict(service_data)
    entity = _selected_entity(search_result)
    if not entity:
        return resolved

    resolved["entity_id"] = entity["entity_id"]
    resolved.pop("area", None)
    resolved.pop("domain", None)
    return resolved


def _search_error(search_result: dict[str, Any]) -> dict[str, Any] | None:
    if not isinstance(search_result, dict):
        return {"error": "invalid_search_result", "result": search_result}
    if search_result.get("error"):
        return search_result

    entities = search_result.get("entities")
    if not isinstance(entities, list) or not entities:
        return {
            "error": "entity_not_found",
            "message": "没有找到匹配的 Home Assistant 实体。",
            "search": search_result,
        }
    if _selected_entity(search_result) is None:
        return {
            "error": "ambiguous_entity",
            "message": "找到多个候选实体，需要更明确的目标。",
            "search": search_result,
        }
    return None


def _selected_entity(search_result: dict[str, Any]) -> dict[str, Any] | None:
    if not isinstance(search_result, dict):
        return None
    entities = search_result.get("entities")
    if not isinstance(entities, list) or not entities:
        return None
    if not isinstance(entities[0], dict) or not entities[0].get("entity_id"):
        return None
    if len(entities) == 1:
        return entities[0]

    top_score = int(entities[0].get("score") or 0)
    second_score = int(entities[1].get("score") or 0) if isinstance(entities[1], dict) else 0
    if top_score >= second_score + 5:
        return entities[0]
    return None


def _selection_strategy(search_result: dict[str, Any]) -> str:
    entities = search_result.get("entities") if isinstance(search_result, dict) else None
    if isinstance(entities, list) and len(entities) > 1:
        return "top_score_gap"
    return "single_candidate"


def _tool_result_prompt(user_text: str, tool_name: str, result: dict[str, Any]) -> str:
    result_json = json.dumps(result, ensure_ascii=False)
    return (
        f"用户请求：{user_text}\n"
        f"AIR FastHomeControlLoop 已执行工具 {tool_name}，结果 JSON：{result_json}\n"
        "请用一句中文告诉用户执行结果。如果结果包含 error 或 enabled=false，请说明没有真正执行成功。"
    )


AgentLoop = FastHomeControlLoop


def _summarize_search_result(result: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(result, dict):
        return {"result": result}
    entities = result.get("entities")
    if not isinstance(entities, list):
        return _summarize_tool_result(result)
    return {
        "query": result.get("query"),
        "domain": result.get("domain"),
        "count": result.get("count"),
        "candidates": [
            {
                "entity_id": entity.get("entity_id"),
                "name": entity.get("name"),
                "state": entity.get("state"),
                "score": entity.get("score"),
            }
            for entity in entities[:5]
            if isinstance(entity, dict)
        ],
    }


def _summarize_tool_result(result: Any) -> Any:
    if isinstance(result, dict):
        if "entities" in result:
            return _summarize_search_result(result)
        if "states" in result and isinstance(result["states"], list):
            return {"states_count": len(result["states"])}
        return result
    if isinstance(result, list):
        return {"items_count": len(result)}
    return result


def _format_trace_fields(fields: dict[str, Any]) -> str:
    compact = _compact_trace_fields(fields)
    if not compact:
        return ""
    return json.dumps(compact, ensure_ascii=False, separators=(",", ":"))


def _compact_trace_fields(fields: dict[str, Any]) -> dict[str, Any]:
    compact = dict(fields)
    arguments = compact.get("arguments")
    if isinstance(arguments, dict) and "service_data" in arguments:
        compact["arguments"] = {
            "domain": arguments.get("domain"),
            "service": arguments.get("service"),
            "service_data": arguments.get("service_data"),
        }

    service_data = compact.get("service_data")
    if isinstance(service_data, dict):
        compact["service_data"] = service_data

    result = compact.get("result")
    if isinstance(result, dict):
        compact["result"] = _summarize_tool_result(result)

    return compact
