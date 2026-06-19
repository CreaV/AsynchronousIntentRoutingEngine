from __future__ import annotations

from typing import Any

from air_engine.cloud.agent.llm_loop import LLMAgentLoop
from air_engine.cloud.agent.planner import PlannerAction

from .conftest import DummyToolRouter


class ScriptedPlanner:
    def __init__(self, actions: list[PlannerAction]) -> None:
        self.actions = list(actions)
        self.index = 0

    async def next_action(
        self,
        user_text: str,
        observations: list[dict[str, Any]],
        available_tools: list[dict[str, Any]],
    ) -> PlannerAction:
        action = self.actions[min(self.index, len(self.actions) - 1)]
        self.index += 1
        return action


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
