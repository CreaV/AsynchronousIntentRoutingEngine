from __future__ import annotations

import json

import websockets


class GatewayClient:
    def __init__(self, url: str) -> None:
        self.url = url

    async def run(self) -> None:
        async with websockets.connect(self.url) as websocket:
            await websocket.send(json.dumps({"type": "session.update", "context": {}}))

    async def send_text_for_cloud_fallback(self, text: str) -> None:
        async with websockets.connect(self.url) as websocket:
            await websocket.send(
                json.dumps(
                    {
                        "type": "session.update",
                        "context": {"input_mode": "edge_asr_text"},
                    }
                )
            )
            await websocket.send(
                json.dumps(
                    {
                        "type": "input_text_buffer.commit",
                        "text": text,
                    }
                )
            )
