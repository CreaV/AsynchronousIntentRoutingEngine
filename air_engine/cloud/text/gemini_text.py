from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator
from typing import Any

from air_engine.cloud.text.base import ChatHistory
from air_engine.common.logging import get_logger
from air_engine.common.protocol import SessionContext
from air_engine.common.text_stream import SentenceStreamSplitter

logger = get_logger(__name__)

DEFAULT_CHAT_SYSTEM = (
    "你是 AIR 家庭语音助手。用自然、简洁的口语中文回答，适合语音播报："
    "一般不超过三句话，不要使用 Markdown、列表或表情符号。"
    "你负责闲聊和一般问答；家庭设备控制由其他模块处理，不要假装执行了控制。"
)

FINALIZE_SYSTEM = (
    "你是 AIR 家庭助手的播报生成器。根据给定的执行信息，"
    "用一句自然的口语中文告诉用户结果，适合语音播报。"
    "不要解释过程、不要复述 JSON、不要使用 Markdown。"
    "如果信息里包含 error 或 enabled=false，要说明没有真正执行成功。"
)

# Spoken when the model is unreachable, so the user hears a graceful line
# instead of silence, a stack trace, or a raw internal prompt.
CHAT_FALLBACK = "抱歉，我现在好像连不上网络，待会儿再聊好吗？"
FINALIZE_FALLBACK = "抱歉，我这边出了点问题，刚才的操作可能没成功。"


class GeminiText:
    """Gemini text backend for chitchat and tool-result finalization."""

    def __init__(
        self,
        api_key: str | None = None,
        model: str = "gemini-3.1-flash-lite",
        temperature: float = 0.6,
        max_history_messages: int = 12,
        timeout_seconds: float = 20.0,
    ) -> None:
        self.api_key = api_key
        self.model = model
        self.temperature = temperature
        self.max_history_messages = max_history_messages
        self.timeout_seconds = timeout_seconds

    @classmethod
    def from_env(cls) -> "GeminiText":
        return cls(
            api_key=os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY"),
            model=os.getenv(
                "GEMINI_TEXT_MODEL",
                os.getenv("GEMINI_CHAT_MODEL", "gemini-3.1-flash-lite"),
            ),
            temperature=float(os.getenv("GEMINI_TEXT_TEMPERATURE", "0.6")),
            timeout_seconds=float(os.getenv("GEMINI_TEXT_TIMEOUT", "20")),
        )

    async def chat(
        self,
        user_text: str,
        context: SessionContext,
        history: ChatHistory,
    ) -> str:
        system = (context.system_prompt or "").strip() or DEFAULT_CHAT_SYSTEM
        contents = self._chat_contents(user_text, history)
        return await self._generate(contents, system, self.temperature) or CHAT_FALLBACK

    async def chat_stream(
        self,
        user_text: str,
        context: SessionContext,
        history: ChatHistory,
    ) -> AsyncIterator[str]:
        """Yield the chat reply as sentence-sized chunks while it generates.

        Each yielded sentence can go straight to the edge TTS, so the first
        audio starts before the full reply exists. Falls back to a single
        graceful line when the backend is unavailable or yields nothing.
        """
        system = (context.system_prompt or "").strip() or DEFAULT_CHAT_SYSTEM
        contents = self._chat_contents(user_text, history)
        stream = await self._start_stream(contents, system, self.temperature)
        if stream is None:
            yield CHAT_FALLBACK
            return

        splitter = SentenceStreamSplitter()
        emitted = False
        try:
            iterator = stream.__aiter__()
            while True:
                try:
                    chunk = await asyncio.wait_for(
                        iterator.__anext__(), timeout=self.timeout_seconds
                    )
                except StopAsyncIteration:
                    break
                delta = getattr(chunk, "text", "") or ""
                for sentence in splitter.push(delta):
                    emitted = True
                    yield sentence
        except asyncio.TimeoutError:
            logger.warning(
                "gemini_text.stream_timeout model=%s seconds=%s",
                self.model,
                self.timeout_seconds,
            )
        except Exception as exc:  # noqa: BLE001 - degrade gracefully mid-stream
            logger.warning("gemini_text.stream_error model=%s error=%s", self.model, exc)

        tail = splitter.flush()
        if tail:
            emitted = True
            yield tail
        if not emitted:
            yield CHAT_FALLBACK

    def _chat_contents(self, user_text: str, history: ChatHistory) -> list[dict[str, Any]]:
        contents: list[dict[str, Any]] = []
        for message in (history or [])[-self.max_history_messages :]:
            text = str(message.get("content") or "").strip()
            if not text:
                continue
            role = "user" if message.get("role") == "user" else "model"
            contents.append({"role": role, "parts": [{"text": text}]})
        contents.append({"role": "user", "parts": [{"text": user_text}]})
        return contents

    async def _start_stream(
        self,
        contents: list[dict[str, Any]],
        system_instruction: str,
        temperature: float,
    ):
        if not self.api_key:
            logger.warning("gemini_text.no_api_key")
            return None

        try:
            from google import genai
            from google.genai import types
        except ImportError:
            logger.warning("gemini_text.missing_dependency")
            return None

        try:
            client = genai.Client(api_key=self.api_key)
            return await asyncio.wait_for(
                client.aio.models.generate_content_stream(
                    model=self.model,
                    contents=contents,
                    config=types.GenerateContentConfig(
                        temperature=temperature,
                        system_instruction=system_instruction,
                        max_output_tokens=512,
                    ),
                ),
                timeout=self.timeout_seconds,
            )
        except asyncio.TimeoutError:
            logger.warning(
                "gemini_text.stream_timeout model=%s seconds=%s", self.model, self.timeout_seconds
            )
            return None
        except Exception as exc:  # noqa: BLE001 - degrade gracefully on any backend error
            logger.warning("gemini_text.stream_error model=%s error=%s", self.model, exc)
            return None

    async def finalize(self, instruction: str, context: SessionContext) -> str:
        contents = [{"role": "user", "parts": [{"text": instruction}]}]
        # On failure, return a safe generic line rather than reading the raw
        # internal prompt aloud.
        return await self._generate(contents, FINALIZE_SYSTEM, 0.2) or FINALIZE_FALLBACK

    async def _generate(
        self,
        contents: list[dict[str, Any]],
        system_instruction: str,
        temperature: float,
    ) -> str:
        if not self.api_key:
            logger.warning("gemini_text.no_api_key")
            return ""

        try:
            from google import genai
            from google.genai import types
        except ImportError:
            logger.warning("gemini_text.missing_dependency")
            return ""

        try:
            client = genai.Client(api_key=self.api_key)
            response = await asyncio.wait_for(
                client.aio.models.generate_content(
                    model=self.model,
                    contents=contents,
                    config=types.GenerateContentConfig(
                        temperature=temperature,
                        system_instruction=system_instruction,
                        max_output_tokens=512,
                    ),
                ),
                timeout=self.timeout_seconds,
            )
        except asyncio.TimeoutError:
            logger.warning("gemini_text.timeout model=%s seconds=%s", self.model, self.timeout_seconds)
            return ""
        except Exception as exc:  # noqa: BLE001 - degrade gracefully on any backend error
            logger.warning("gemini_text.error model=%s error=%s", self.model, exc)
            return ""

        text = (getattr(response, "text", "") or "").strip()
        logger.info("gemini_text.reply model=%s length=%s", self.model, len(text))
        return text
