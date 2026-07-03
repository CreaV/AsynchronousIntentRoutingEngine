from __future__ import annotations

import io
import os
import wave

from air_engine.common.asr import AsrResult
from air_engine.common.logging import get_logger
from air_engine.common.protocol import SessionContext

logger = get_logger(__name__)

# LLM-based transcription can hallucinate fluent text on noise or silence.
# Real Mandarin speech runs roughly 3-5 chars/second; a transcript denser than
# this ceiling cannot have been spoken in the captured audio.
_MAX_CHARS_PER_SECOND = 12.0


class GeminiCloudAsr:
    def __init__(
        self,
        api_key: str | None = None,
        model: str = "gemini-2.5-flash",
        language_hint: str = "zh-CN",
    ) -> None:
        self.api_key = api_key
        self.model = model
        self.language_hint = language_hint

    @classmethod
    def from_env(cls) -> "GeminiCloudAsr":
        return cls(
            api_key=os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY"),
            model=os.getenv("GEMINI_ASR_MODEL", "gemini-2.5-flash"),
            language_hint=os.getenv("GEMINI_ASR_LANGUAGE", "zh-CN"),
        )

    async def transcribe(
        self,
        audio_chunks: list[bytes],
        sample_rate: int,
        context: SessionContext,
    ) -> AsrResult:
        if not self.api_key:
            return AsrResult(text="", language=context.locale, confidence=0.0, source="gemini-asr")

        try:
            from google import genai
            from google.genai import types
        except ImportError as exc:
            raise RuntimeError("GeminiCloudAsr requires `google-genai`.") from exc

        pcm_audio = b"".join(audio_chunks)
        duration_seconds = len(pcm_audio) / 2 / sample_rate
        wav_audio = _pcm16_mono_to_wav(pcm_audio, sample_rate)
        client = genai.Client(api_key=self.api_key)
        response = await client.aio.models.generate_content(
            model=self.model,
            contents=[
                _transcription_prompt(context.locale or self.language_hint),
                types.Part.from_bytes(data=wav_audio, mime_type="audio/wav"),
            ],
            config=types.GenerateContentConfig(
                temperature=0.0,
                max_output_tokens=1024,
            ),
        )
        text = _strip_transcription_quotes((getattr(response, "text", "") or "").strip())
        if _is_implausibly_dense(text, duration_seconds):
            logger.warning(
                "gemini_asr.hallucination_suspected chars=%s duration=%s text=%s",
                len(text),
                round(duration_seconds, 2),
                text[:80],
            )
            text = ""
        return AsrResult(
            text=text,
            language=context.locale or self.language_hint,
            confidence=None,
            duration_seconds=duration_seconds,
            source="gemini-asr",
        )


def _pcm16_mono_to_wav(pcm_audio: bytes, sample_rate: int) -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as wav_file:
        wav_file.setnchannels(1)
        wav_file.setsampwidth(2)
        wav_file.setframerate(sample_rate)
        wav_file.writeframes(pcm_audio)
    return buffer.getvalue()


def _transcription_prompt(locale: str) -> str:
    return (
        "请把这段音频逐字转写成文本。"
        f"主要语言提示：{locale}。"
        "如果包含英文、数字、设备名或品牌名，请保留原文。"
        "只输出转写文本，不要解释，不要添加标点以外的额外内容。"
    )


def _is_implausibly_dense(text: str, duration_seconds: float) -> bool:
    if not text or duration_seconds <= 0:
        return False
    return len(text) / duration_seconds > _MAX_CHARS_PER_SECOND


def _strip_transcription_quotes(text: str) -> str:
    if len(text) >= 2 and text[0] in {'"', "'", "“"} and text[-1] in {'"', "'", "”"}:
        return text[1:-1].strip()
    return text
