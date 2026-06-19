"""Cloud ASR adapters."""

from air_engine.cloud.asr.base import CloudAsrBackend
from air_engine.cloud.asr.factory import create_cloud_asr_backend
from air_engine.cloud.asr.faster_whisper import FasterWhisperCloudAsr
from air_engine.cloud.asr.gemini import GeminiCloudAsr
from air_engine.cloud.asr.mock import MockCloudAsr

__all__ = [
    "CloudAsrBackend",
    "FasterWhisperCloudAsr",
    "GeminiCloudAsr",
    "MockCloudAsr",
    "create_cloud_asr_backend",
]
