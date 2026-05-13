from __future__ import annotations

import asyncio
import json
import os
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True, slots=True)
class SystemAction:
    name: str
    command: list[str]
    timeout_seconds: float = 10.0


class LocalSystemClient:
    def __init__(self, actions: dict[str, SystemAction] | None = None) -> None:
        self.actions = actions or {}

    @classmethod
    def from_env(cls) -> "LocalSystemClient":
        raw_actions = os.getenv("AIR_SYSTEM_ACTIONS")
        if not raw_actions:
            return cls()

        decoded = json.loads(raw_actions)
        actions = {
            name: SystemAction(
                name=name,
                command=list(config["command"]),
                timeout_seconds=float(config.get("timeout_seconds", 10.0)),
            )
            for name, config in decoded.items()
        }
        return cls(actions)

    @property
    def enabled(self) -> bool:
        return bool(self.actions)

    async def run_action(self, name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        action = self.actions.get(name)
        if action is None:
            return {
                "enabled": self.enabled,
                "allowed": False,
                "reason": f"System action is not allowed: {name}",
            }

        process = await asyncio.create_subprocess_exec(
            *action.command,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )

        try:
            stdout, stderr = await asyncio.wait_for(
                process.communicate(),
                timeout=action.timeout_seconds,
            )
        except asyncio.TimeoutError:
            process.kill()
            await process.wait()
            return {
                "enabled": True,
                "allowed": True,
                "name": name,
                "timeout": True,
                "returncode": None,
            }

        return {
            "enabled": True,
            "allowed": True,
            "name": name,
            "returncode": process.returncode,
            "stdout": stdout.decode("utf-8", errors="replace"),
            "stderr": stderr.decode("utf-8", errors="replace"),
            "arguments": arguments or {},
        }
