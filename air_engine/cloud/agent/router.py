from __future__ import annotations

import os
from dataclasses import dataclass

from air_engine.cloud.agent.fast_home_control import AgentLoopResult, FastHomeControlLoop
from air_engine.cloud.agent.llm_loop import LLMAgentLoop
from air_engine.cloud.agent.planner_factory import create_planner
from air_engine.cloud.models.base import ToolRouter
from air_engine.common.logging import get_logger
from air_engine.common.protocol import SessionContext

logger = get_logger(__name__)


@dataclass(slots=True)
class RoutePolicy:
    tool_router: ToolRouter
    send_queue: object
    context: SessionContext
    text_backend: object | None = None

    async def prepare_text_for_model(self, text: str) -> AgentLoopResult:
        fast_result = await FastHomeControlLoop(
            self.tool_router,
            self.send_queue,
            self.context,
        ).run_for_text(text)
        if fast_result.handled:
            logger.info(
                "route_policy.selected session_id=%s route=%s",
                self.context.session_id,
                fast_result.route,
            )
            return fast_result

        if _llm_agent_enabled():
            agent_result = await LLMAgentLoop(
                self.tool_router,
                self.send_queue,
                self.context,
                planner=create_planner(),
            ).run_for_text(text)
            if agent_result.handled:
                logger.info(
                    "route_policy.selected session_id=%s route=%s",
                    self.context.session_id,
                    agent_result.route,
                )
                return agent_result

        if self.text_backend is not None:
            logger.info(
                "route_policy.selected session_id=%s route=%s",
                self.context.session_id,
                "chat",
            )
            chat_stream = getattr(self.text_backend, "chat_stream", None)
            if chat_stream is not None:
                # Stream sentence chunks so the edge TTS can start speaking
                # before the full reply is generated.
                return AgentLoopResult(
                    text_for_model="",
                    handled=True,
                    route="chat",
                    is_final_text=True,
                    text_stream=chat_stream(text, self.context, self.context.history),
                )
            answer = await self.text_backend.chat(text, self.context, self.context.history)
            return AgentLoopResult(
                text_for_model=answer,
                handled=True,
                route="chat",
                is_final_text=True,
            )

        logger.info(
            "route_policy.selected session_id=%s route=%s",
            self.context.session_id,
            "chat",
        )
        return AgentLoopResult(text_for_model=text, handled=False, route="chat")


def _llm_agent_enabled() -> bool:
    return os.getenv("AIR_LLM_AGENT_ENABLED", "0").lower() in {"1", "true", "yes", "on"}
