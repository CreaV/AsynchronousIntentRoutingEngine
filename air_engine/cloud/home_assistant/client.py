from __future__ import annotations

import asyncio
import json
import os
from typing import Any
from urllib import request


class HomeAssistantClient:
    def __init__(
        self,
        base_url: str | None,
        token: str | None,
        timeout_seconds: float = 5.0,
    ) -> None:
        self.base_url = base_url.rstrip("/") if base_url else None
        self.token = token
        # An unreachable or slow Home Assistant must fail fast: the request runs
        # inside a serially-processed turn, so a long timeout stalls the whole
        # conversation queue and later utterances batch up behind it.
        self.timeout_seconds = timeout_seconds

    @classmethod
    def from_env(cls) -> "HomeAssistantClient":
        return cls(
            base_url=os.getenv("HOME_ASSISTANT_URL"),
            token=os.getenv("HOME_ASSISTANT_TOKEN"),
            timeout_seconds=float(os.getenv("HOME_ASSISTANT_TIMEOUT_SECONDS", "5")),
        )

    @property
    def enabled(self) -> bool:
        return bool(self.base_url and self.token)

    async def get_states(self) -> list[dict[str, Any]]:
        return await asyncio.to_thread(self._request_json, "GET", "/api/states")

    async def get_state(self, entity_id: str) -> dict[str, Any]:
        return await asyncio.to_thread(self._request_json, "GET", f"/api/states/{entity_id}")

    async def call_service(
        self,
        domain: str,
        service: str,
        service_data: dict[str, Any],
    ) -> dict[str, Any]:
        path = f"/api/services/{domain}/{service}"
        return await asyncio.to_thread(self._request_json, "POST", path, service_data)

    def _request_json(
        self,
        method: str,
        path: str,
        body: dict[str, Any] | None = None,
    ) -> Any:
        if not self.enabled:
            return {"enabled": False, "reason": "Home Assistant credentials are not configured."}

        payload = json.dumps(body).encode("utf-8") if body is not None else None
        req = request.Request(
            f"{self.base_url}{path}",
            data=payload,
            method=method,
            headers={
                "Authorization": f"Bearer {self.token}",
                "Content-Type": "application/json",
            },
        )
        with request.urlopen(req, timeout=self.timeout_seconds) as response:
            raw = response.read().decode("utf-8")
            return json.loads(raw) if raw else {}
