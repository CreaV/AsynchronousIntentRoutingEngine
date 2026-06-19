from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class ClientEventType(str, Enum):
    SESSION_UPDATE = "session.update"
    INPUT_AUDIO_APPEND = "input_audio_buffer.append"
    INPUT_AUDIO_COMMIT = "input_audio_buffer.commit"
    INPUT_TEXT_COMMIT = "input_text_buffer.commit"
    INTERRUPT = "client.interrupt"


class ServerEventType(str, Enum):
    RESPONSE_CREATED = "response.created"
    RESPONSE_AUDIO_DELTA = "response.audio.delta"
    RESPONSE_TEXT_DELTA = "response.text.delta"
    TOOL_CALL = "response.tool_call"
    TOOL_RESULT = "response.tool_result"
    ERROR = "error"


@dataclass(slots=True)
class ClientEvent:
    type: str
    payload: dict[str, Any]

    @classmethod
    def from_json(cls, message: dict[str, Any]) -> "ClientEvent":
        msg_type = str(message.get("type", ""))
        return cls(type=msg_type, payload=message)


@dataclass(slots=True)
class SessionContext:
    session_id: str
    home_id: str | None = None
    user_id: str | None = None
    locale: str = "zh-CN"
    system_prompt: str | None = None
    home_state: dict[str, Any] | None = None
    # Multi-turn chat history: [{"role": "user"|"assistant", "content": str}, ...]
    history: list[dict[str, str]] = field(default_factory=list)
