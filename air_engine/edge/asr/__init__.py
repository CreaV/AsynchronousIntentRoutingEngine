"""Edge-side ASR adapters."""

from air_engine.edge.asr.base import EdgeAsr
from air_engine.edge.asr.faster_whisper_asr import FasterWhisperAsr
from air_engine.edge.asr.mock_asr import MockAsr

__all__ = [
    "EdgeAsr",
    "FasterWhisperAsr",
    "MockAsr",
]
