from __future__ import annotations

import json
from dataclasses import dataclass, field, replace
from typing import Any

from air_engine.cloud.agent.loop import AgentLoopResult
from air_engine.cloud.agent.planner import MockPlanner, Planner, PlannerAction
from air_engine.cloud.models.base import ToolRouter
from air_engine.common.logging import get_logger
from air_engine.common.protocol import ServerEventType, SessionContext

logger = get_logger(__name__)


@dataclass(slots=True)
class LLMAgentLoop:
    tool_router: ToolRouter
    send_queue: object
    context: SessionContext
    planner: Planner = field(default_factory=MockPlanner)
    max_steps: int = 4
    step: int = 0
    tool_call_count: int = 0

    async def run_for_text(self, text: str) -> AgentLoopResult:
        observations: list[dict[str, Any]] = []
        available_tools = _available_tools(self.tool_router)
        available_tool_names = {tool["name"] for tool in available_tools}
        self._trace("start", text=text, max_steps=self.max_steps)
        for _ in range(self.max_steps):
            action = await self.planner.next_action(
                user_text=text,
                observations=observations,
                available_tools=available_tools,
                context=self.context,
            )
            self._trace("planner_action", action=_summarize_action(action))
            normalized_action = _normalize_action(action, text)
            if normalized_action != action:
                self._trace(
                    "planner_action_normalized",
                    before=_summarize_action(action),
                    after=_summarize_action(normalized_action),
                )
                action = normalized_action

            if action.kind == "final":
                chat_capable = bool(getattr(self.planner, "chat_capable", False))
                if not observations and not chat_capable:
                    # Planner produced a final answer without calling any tool
                    # and cannot chat itself: hand off to the chat backend.
                    self._trace("handoff_to_chat", reason="planner_final_without_tool")
                    return AgentLoopResult(text_for_model=text, handled=False, route="chat")
                # A chat-capable planner's direct answer IS the chat reply, so
                # chitchat costs one LLM round trip instead of planner+chat.
                route = "llm_agent" if observations else "chat"
                if action.final_stream is not None:
                    self._trace("finish", final="stream", route=route)
                    return AgentLoopResult(
                        text_for_model="",
                        handled=True,
                        route=route,
                        is_final_text=True,
                        text_stream=action.final_stream,
                    )
                final_text = action.final_text or text
                logger.info(
                    "llm_agent.voice_final_text session_id=%s text=%s",
                    self.context.session_id,
                    final_text,
                )
                self._trace("finish", final_text=final_text)
                return AgentLoopResult(
                    text_for_model=final_text,
                    handled=True,
                    route=route,
                    is_final_text=True,
                )

            if action.kind != "tool" or not action.tool_name:
                self._trace("finish", reason="invalid_planner_action")
                return AgentLoopResult(text_for_model=text, handled=False, route="chat")

            if action.tool_name not in available_tool_names:
                result = {
                    "error": "unsupported_planner_tool",
                    "message": f"Planner selected unavailable tool: {action.tool_name}",
                    "available_tools": sorted(available_tool_names),
                }
                self._trace("tool_rejected", tool_name=action.tool_name, result=result)
                observations.append(
                    {
                        "tool_name": action.tool_name,
                        "arguments": action.arguments or {},
                        "result": result,
                        "thought_signature": action.thought_signature,
                    }
                )
                continue

            result = await self._call_tool(action.tool_name, action.arguments or {})
            observations.append(
                {
                    "tool_name": action.tool_name,
                    "arguments": action.arguments or {},
                    "result": result,
                    "thought_signature": action.thought_signature,
                }
            )

        self._trace("finish", reason="max_steps_reached", observations=len(observations))
        final_text = _observations_prompt(text, observations)
        logger.info("llm_agent.voice_final_text session_id=%s text=%s", self.context.session_id, final_text)
        return AgentLoopResult(
            text_for_model=final_text,
            handled=True,
            route="llm_agent",
        )

    async def _call_tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        self.tool_call_count += 1
        call_id = f"llm_agent_{self.context.session_id}_{name.replace('.', '_')}_{self.tool_call_count}"
        logger.info("llm_agent.tool_call session_id=%s call_id=%s name=%s args=%s", self.context.session_id, call_id, name, arguments)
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
        logger.info("llm_agent.tool_result session_id=%s call_id=%s name=%s result=%s", self.context.session_id, call_id, name, _summarize_result(result))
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

    def _trace(self, event: str, **fields: Any) -> None:
        self.step += 1
        logger.info(
            "llm_agent.trace session_id=%s step=%s event=%s %s",
            self.context.session_id,
            self.step,
            event,
            json.dumps(fields, ensure_ascii=False, separators=(",", ":")),
        )


def _observations_prompt(user_text: str, observations: list[dict[str, Any]]) -> str:
    # thought_signature is opaque bytes for the planner backend only; drop it
    # so the summary prompt stays JSON-serializable and human-readable.
    visible = [
        {k: v for k, v in observation.items() if k != "thought_signature"}
        for observation in observations
    ]
    return (
        f"用户请求：{user_text}\n"
        f"LLM Agent 已执行工具观察：{json.dumps(visible, ensure_ascii=False)}\n"
        "请用一句中文总结结果。"
    )


def _summarize_action(action: PlannerAction) -> dict[str, Any]:
    return {
        "kind": action.kind,
        "tool_name": action.tool_name,
        "arguments": action.arguments,
        "final_text": action.final_text,
    }


def _summarize_result(result: Any) -> Any:
    if isinstance(result, dict) and "states" in result and isinstance(result["states"], list):
        return {"states_count": len(result["states"])}
    if isinstance(result, dict) and "entities" in result and isinstance(result["entities"], list):
        return {
            "query": result.get("query"),
            "count": result.get("count"),
            "entity_ids": result.get("entity_ids"),
        }
    return result


def _normalize_action(action: PlannerAction, user_text: str) -> PlannerAction:
    if action.kind != "tool" or not action.tool_name:
        return action

    if action.tool_name != "home_assistant.search_entities":
        return action

    arguments = dict(action.arguments or {})
    query = str(arguments.get("query") or user_text).strip()
    if query and not arguments.get("query"):
        arguments["query"] = query

    if not arguments.get("domain"):
        inferred_domain = _infer_home_assistant_domain(query, user_text)
        if inferred_domain:
            arguments["domain"] = inferred_domain

    arguments.setdefault("limit", 5)
    if arguments == (action.arguments or {}):
        return action
    # replace() keeps the thought_signature (and any other fields) intact; a
    # fresh PlannerAction.tool() would drop it and break the tool-result turn.
    return replace(action, arguments=arguments)


def _infer_home_assistant_domain(*texts: str) -> str | None:
    joined = " ".join(texts).lower()
    if any(word in joined for word in ("灯", "台灯", "筒灯", "射灯", "light")):
        return "light"
    if any(word in joined for word in ("空调", "温度", "制冷", "制热", "climate", "thermostat")):
        return "climate"
    if any(word in joined for word in ("窗帘", "卷帘", "cover", "curtain", "blind")):
        return "cover"
    if any(word in joined for word in ("开关", "插座", "switch", "outlet", "plug")):
        return "switch"
    if any(word in joined for word in ("传感器", "sensor")):
        return "sensor"
    return None


def _available_tools(tool_router: ToolRouter) -> list[dict[str, Any]]:
    list_tool_specs = getattr(tool_router, "list_tool_specs", None)
    if not callable(list_tool_specs):
        return []
    return [
        {
            "name": spec.name,
            "description": spec.description,
            "parameters": spec.parameters,
            "skill": spec.skill,
            "read_only": spec.read_only,
            "destructive": spec.destructive,
        }
        for spec in list_tool_specs()
    ]
