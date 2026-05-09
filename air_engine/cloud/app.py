from __future__ import annotations

import asyncio
import json

from fastapi import FastAPI, WebSocket, WebSocketDisconnect

from air_engine.cloud.engine.connection_manager import ConnectionManager
from air_engine.cloud.engine.session import CognitiveSession
from air_engine.cloud.home_assistant.client import HomeAssistantClient
from air_engine.cloud.home_assistant.tools import HomeAssistantToolRouter
from air_engine.cloud.models.mock_omni import MockOmniModel
from air_engine.common.protocol import ClientEvent, SessionContext


def create_app() -> FastAPI:
    app = FastAPI(title="Asynchronous Intent Routing Engine")
    manager = ConnectionManager()

    @app.websocket("/ws")
    async def websocket_endpoint(websocket: WebSocket):
        await manager.connect(websocket)

        session_context = SessionContext(session_id=str(id(websocket)))
        ha_client = HomeAssistantClient.from_env()
        tool_router = HomeAssistantToolRouter(ha_client)
        session = CognitiveSession(
            websocket=websocket,
            context=session_context,
            model=MockOmniModel(),
            tool_router=tool_router,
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
            pass
        finally:
            await session.close()
            manager.disconnect(websocket)

    return app


app = create_app()

