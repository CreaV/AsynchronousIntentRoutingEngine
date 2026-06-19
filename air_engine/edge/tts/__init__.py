"""Edge-side TTS adapters."""

from air_engine.edge.tts.base import EdgeTts
from air_engine.edge.tts.console_tts import ConsoleTts
from air_engine.edge.tts.sherpa_onnx_tts import SherpaOnnxTts

__all__ = [
    "ConsoleTts",
    "EdgeTts",
    "SherpaOnnxTts",
]
