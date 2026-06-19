from __future__ import annotations

import os

from air_engine.cloud.text.base import TextBackend
from air_engine.cloud.text.gemini_text import GeminiText
from air_engine.cloud.text.mock_text import MockText


def create_text_backend() -> TextBackend | None:
    backend = os.getenv("AIR_TEXT_BACKEND", "mock").strip().lower()

    if backend in {"none", "off", "disabled", ""}:
        return None

    if backend == "mock":
        return MockText()

    if backend in {"gemini", "gemini_text"}:
        return GeminiText.from_env()

    raise ValueError(f"Unsupported AIR_TEXT_BACKEND: {backend}")
