"""Cloud-side text LLM backend (chitchat + tool-result finalization)."""

from air_engine.cloud.text.base import ChatHistory, TextBackend
from air_engine.cloud.text.factory import create_text_backend
from air_engine.cloud.text.gemini_text import GeminiText
from air_engine.cloud.text.mock_text import MockText

__all__ = [
    "ChatHistory",
    "TextBackend",
    "GeminiText",
    "MockText",
    "create_text_backend",
]
