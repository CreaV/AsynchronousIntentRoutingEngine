from __future__ import annotations

import asyncio
import json
import os

from fastapi import FastAPI, WebSocket, WebSocketDisconnect

from air_engine.cloud.asr import create_cloud_asr_backend
from air_engine.cloud.engine.connection_manager import ConnectionManager
from air_engine.cloud.engine.session import CognitiveSession
from air_engine.cloud.home_assistant.client import HomeAssistantClient
from air_engine.cloud.home_assistant.tools import HomeAssistantToolRouter
from air_engine.cloud.models.factory import create_cloud_backend
from air_engine.cloud.robot.tools import RobotToolRouter
from air_engine.cloud.skills import ToolExecutor, create_home_assistant_skill, register_robot_tools
from air_engine.cloud.text import create_text_backend
from air_engine.common.env import load_env_file
from air_engine.common.logging import configure_logging, get_logger
from air_engine.common.protocol import ClientEvent, SessionContext

logger = get_logger(__name__)


def create_app() -> FastAPI:
    load_env_file()
    configure_logging()
    app = FastAPI(title="Asynchronous Intent Routing Engine")
    manager = ConnectionManager()
    # Shared robot connection (one rosbridge websocket for all sessions).
    # None unless AIR_ROBOT_ROSBRIDGE_URL is set, e.g. ws://192.168.1.42:9090
    robot_router = RobotToolRouter.from_env()
    if robot_router is not None:
        logger.info("robot skill enabled url=%s", robot_router.client.url)

    @app.websocket("/ws")
    async def websocket_endpoint(websocket: WebSocket):
        await manager.connect(websocket)
        logger.info("websocket connected client=%s", websocket.client)

        session_context = SessionContext(
            session_id=str(id(websocket)),
            system_prompt=os.getenv("AIR_SYSTEM_PROMPT"),
        )
        ha_client = HomeAssistantClient.from_env()
        ha_router = HomeAssistantToolRouter(ha_client)
        registry = create_home_assistant_skill(ha_router)
        if robot_router is not None:
            register_robot_tools(registry, robot_router)
        tool_router = ToolExecutor(registry)
        session = CognitiveSession(
            websocket=websocket,
            context=session_context,
            model=create_cloud_backend(),
            tool_router=tool_router,
            cloud_asr=create_cloud_asr_backend(),
            text_backend=create_text_backend(),
        )

        await session.start()
        try:
            while True:
                raw_data = await websocket.receive_text()
                try:
                    message = json.loads(raw_data)
                except json.JSONDecodeError:
                    continue

                await session.handle_event(ClientEvent.from_json(message))
        except WebSocketDisconnect:
            logger.info("websocket disconnected session_id=%s", session_context.session_id)
            pass
        finally:
            await session.close()
            manager.disconnect(websocket)

    return app


app = create_app()
