from __future__ import annotations

import os

from air_engine.cloud.models.base import StreamingCognitiveBackend
from air_engine.cloud.models.cascaded_voice import CascadedVoiceBackend
from air_engine.cloud.models.gemini_live import GeminiLiveBackend
from air_engine.cloud.models.mock_backend import MockStreamingBackend


def create_cloud_backend() -> StreamingCognitiveBackend:
    backend = os.getenv("AIR_CLOUD_BACKEND", "mock").strip().lower()

    if backend == "mock":
        return MockStreamingBackend()

    if backend in {"cascade", "cascaded", "asr_llm_tts"}:
        return CascadedVoiceBackend.mock()

    if backend in {"gemini", "gemini_live", "omni"}:
        return GeminiLiveBackend.from_env()

    raise ValueError(f"Unsupported AIR_CLOUD_BACKEND: {backend}")
