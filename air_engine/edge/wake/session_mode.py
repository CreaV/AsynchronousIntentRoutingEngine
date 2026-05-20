from __future__ import annotations

import time
from enum import Enum


class ConversationMode(str, Enum):
    SLEEPING = "sleeping"
    COMMAND = "command"
    CHITCHAT = "chitchat"


class WakeSession:
    def __init__(self, idle_timeout_seconds: float | None = 12.0) -> None:
        self.mode = ConversationMode.SLEEPING
        self.idle_timeout_seconds = idle_timeout_seconds
        self._last_active_at = 0.0

    def wake(self, chitchat: bool = False) -> None:
        self.mode = ConversationMode.CHITCHAT if chitchat else ConversationMode.COMMAND
        self._last_active_at = time.monotonic()

    def touch(self) -> None:
        self._last_active_at = time.monotonic()

    def expire_if_idle(self) -> None:
        if self.mode == ConversationMode.SLEEPING:
            return
        if self.idle_timeout_seconds is None or self.idle_timeout_seconds <= 0:
            return
        if time.monotonic() - self._last_active_at > self.idle_timeout_seconds:
            self.sleep()

    def sleep(self) -> None:
        self.mode = ConversationMode.SLEEPING

    @property
    def is_awake(self) -> bool:
        self.expire_if_idle()
        return self.mode != ConversationMode.SLEEPING
