from __future__ import annotations

import os

from air_engine.cloud.asr.base import CloudAsrBackend
from air_engine.cloud.asr.faster_whisper import FasterWhisperCloudAsr
from air_engine.cloud.asr.gemini import GeminiCloudAsr
from air_engine.cloud.asr.mock import MockCloudAsr


def create_cloud_asr_backend() -> CloudAsrBackend:
    backend = os.getenv("AIR_CLOUD_ASR_BACKEND", "gemini").strip().lower()

    if backend == "mock":
        return MockCloudAsr.from_env()

    if backend in {"gemini", "gemini_stt", "gemini-asr"}:
        return GeminiCloudAsr.from_env()

    if backend in {"faster_whisper", "faster-whisper", "whisper"}:
        return FasterWhisperCloudAsr.from_env()

    raise ValueError(f"Unsupported AIR_CLOUD_ASR_BACKEND: {backend}")
