from __future__ import annotations

import asyncio
import os
from dataclasses import dataclass
from typing import Any


@dataclass(slots=True)
class LocalMqttClient:
    host: str | None = None
    port: int = 1883
    username: str | None = None
    password: str | None = None
    client_id: str = "air-edge"

    @classmethod
    def from_env(cls) -> "LocalMqttClient":
        port = int(os.getenv("MQTT_PORT", "1883"))
        return cls(
            host=os.getenv("MQTT_HOST"),
            port=port,
            username=os.getenv("MQTT_USERNAME"),
            password=os.getenv("MQTT_PASSWORD"),
            client_id=os.getenv("MQTT_CLIENT_ID", "air-edge"),
        )

    @property
    def enabled(self) -> bool:
        return bool(self.host)

    async def publish(
        self,
        topic: str,
        payload: str | bytes,
        qos: int = 0,
        retain: bool = False,
    ) -> dict[str, Any]:
        if not self.enabled:
            return {"enabled": False, "reason": "MQTT_HOST is not configured."}

        return await asyncio.to_thread(
            self._publish_sync,
            topic,
            payload,
            qos,
            retain,
        )

    def _publish_sync(
        self,
        topic: str,
        payload: str | bytes,
        qos: int,
        retain: bool,
    ) -> dict[str, Any]:
        try:
            import paho.mqtt.client as mqtt
        except ImportError as exc:
            raise RuntimeError("LocalMqttClient requires `paho-mqtt`.") from exc

        client = mqtt.Client(client_id=self.client_id)
        if self.username:
            client.username_pw_set(self.username, self.password)

        client.connect(self.host, self.port, keepalive=10)
        result = client.publish(topic, payload=payload, qos=qos, retain=retain)
        result.wait_for_publish()
        client.disconnect()
        return {
            "enabled": True,
            "topic": topic,
            "published": result.is_published(),
            "rc": result.rc,
        }
