from __future__ import annotations

from typing import Any

from air_engine.cloud.agent.llm_loop import LLMAgentLoop, _normalize_action
from air_engine.cloud.agent.planner import PlannerAction

from .conftest import DummyToolRouter


class ScriptedPlanner:
    chat_capable = False

    def __init__(self, actions: list[PlannerAction]) -> None:
        self.actions = list(actions)
        self.index = 0

    async def next_action(
        self,
        user_text: str,
        observations: list[dict[str, Any]],
        available_tools: list[dict[str, Any]],
        context=None,
    ) -> PlannerAction:
        action = self.actions[min(self.index, len(self.actions) - 1)]
        self.index += 1
        return action


class ChatCapablePlanner(ScriptedPlanner):
    chat_capable = True


async def test_planner_final_without_tool_hands_off_to_chat(context, send_queue):
    planner = ScriptedPlanner([PlannerAction.final("随便聊的回答")])
    result = await LLMAgentLoop(
        DummyToolRouter(), send_queue, context, planner=planner
    ).run_for_text("讲个笑话")

    # No tool was executed -> not a tool task -> hand back to chat routing.
    assert result.handled is False
    assert result.route == "chat"


async def test_planner_tool_then_final_is_handled_agent(context, send_queue):
    router = DummyToolRouter(
        results={"home_assistant.get_state": {"state": "on"}},
        tool_names=["home_assistant.get_state"],
    )
    planner = ScriptedPlanner(
        [
            PlannerAction.tool("home_assistant.get_state", {"entity_id": "light.x"}),
            PlannerAction.final("灯是开着的"),
        ]
    )
    result = await LLMAgentLoop(router, send_queue, context, planner=planner).run_for_text(
        "书房灯什么状态"
    )

    assert result.handled is True
    assert result.route == "llm_agent"
    assert result.is_final_text is True
    assert result.text_for_model == "灯是开着的"
    assert router.calls  # the tool was actually invoked


async def test_chat_capable_planner_answers_chitchat_directly(context, send_queue):
    # A merged planner+chat backend answers non-tool requests itself: one LLM
    # round trip, no handoff to a separate chat backend.
    planner = ChatCapablePlanner([PlannerAction.final("哈哈，这个笑话很短。")])
    result = await LLMAgentLoop(
        DummyToolRouter(), send_queue, context, planner=planner
    ).run_for_text("讲个笑话")

    assert result.handled is True
    assert result.route == "chat"
    assert result.is_final_text is True
    assert result.text_for_model == "哈哈，这个笑话很短。"


def test_normalize_action_preserves_thought_signature():
    # Filling in domain/limit must not drop the Gemini thought signature, or
    # the follow-up tool-result turn is rejected with a 400.
    action = PlannerAction.tool(
        "home_assistant.search_entities",
        {"query": "客厅灯"},
        thought_signature=b"sig-abc",
    )
    normalized = _normalize_action(action, "打开客厅灯")

    assert normalized.arguments["domain"] == "light"
    assert normalized.arguments["limit"] == 5
    assert normalized.thought_signature == b"sig-abc"


async def test_tool_observation_carries_thought_signature(context, send_queue):
    router = DummyToolRouter(
        results={"home_assistant.get_state": {"state": "on"}},
        tool_names=["home_assistant.get_state"],
    )
    seen: list[list[dict[str, Any]]] = []

    class RecordingPlanner(ScriptedPlanner):
        async def next_action(self, user_text, observations, available_tools, context=None):
            seen.append([dict(o) for o in observations])
            return await super().next_action(user_text, observations, available_tools, context)

    planner = RecordingPlanner(
        [
            PlannerAction.tool(
                "home_assistant.get_state", {"entity_id": "light.x"}, thought_signature=b"sig-1"
            ),
            PlannerAction.final("灯是开着的"),
        ]
    )
    await LLMAgentLoop(router, send_queue, context, planner=planner).run_for_text("状态")

    # Second planner call sees the observation with the signature preserved.
    assert seen[1][0]["thought_signature"] == b"sig-1"


async def test_chat_capable_planner_streaming_final(context, send_queue):
    async def sentences():
        yield "第一句。"
        yield "第二句。"

    planner = ChatCapablePlanner([PlannerAction.streaming_final(sentences())])
    result = await LLMAgentLoop(
        DummyToolRouter(), send_queue, context, planner=planner
    ).run_for_text("讲个故事")

    assert result.handled is True
    assert result.route == "chat"
    assert result.is_final_text is True
    assert result.text_stream is not None
    collected = [sentence async for sentence in result.text_stream]
    assert collected == ["第一句。", "第二句。"]
