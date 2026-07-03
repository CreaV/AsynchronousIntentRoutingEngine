from __future__ import annotations

import asyncio
import base64
import os

from fastapi import WebSocket

from air_engine.cloud.agent import RoutePolicy
from air_engine.cloud.asr import CloudAsrBackend
from air_engine.cloud.models.base import StreamingCognitiveBackend, ToolRouter
from air_engine.cloud.text import TextBackend
from air_engine.common.logging import get_logger
from air_engine.common.protocol import ClientEvent, ClientEventType, SessionContext

logger = get_logger(__name__)

# Spoken when a cloud backend (ASR / planner / text) fails, so the user hears a
# graceful line instead of silence or a stack trace.
DEGRADATION_TEXT = "抱歉，我这边好像出了点问题，请稍后再试一次。"


class CognitiveSession:
    def __init__(
        self,
        websocket: WebSocket,
        context: SessionContext,
        model: StreamingCognitiveBackend,
        tool_router: ToolRouter,
        cloud_asr: CloudAsrBackend | None = None,
        text_backend: TextBackend | None = None,
    ) -> None:
        self.websocket = websocket
        self.context = context
        self.model = model
        self.tool_router = tool_router
        self.cloud_asr = cloud_asr
        self.text_backend = text_backend
        self.receive_queue: asyncio.Queue = asyncio.Queue()
        self.send_queue: asyncio.Queue = asyncio.Queue()
        self.audio_input_chunks: list[bytes] = []
        self.audio_input_sample_rate = 16000
        self.interrupt_event = asyncio.Event()
        self._audio_delta_send_count = 0
        self._send_task: asyncio.Task | None = None
        self._model_task: asyncio.Task | None = None

    async def start(self) -> None:
        self._send_task = asyncio.create_task(self._send_worker())

    async def handle_event(self, event: ClientEvent) -> None:
        if event.type == ClientEventType.SESSION_UPDATE:
            logger.info("session.update session_id=%s payload=%s", self.context.session_id, event.payload)
            self._update_context(event.payload)
        elif event.type == ClientEventType.INPUT_AUDIO_APPEND:
            self._append_audio_input(event.payload.get("audio"))
        elif event.type == ClientEventType.INPUT_AUDIO_COMMIT:
            logger.info("input_audio.commit session_id=%s", self.context.session_id)
            await self._handle_audio_commit()
        elif event.type == ClientEventType.INPUT_TEXT_COMMIT:
            raw_text = str(event.payload.get("text") or "")
            logger.info("input_text.commit session_id=%s text=%s", self.context.session_id, raw_text)
            text = await self._prepare_text_input_for_model(raw_text)
            if text is None:
                return
            await self.receive_queue.put({"kind": "text", "data": text})
            await self._start_model_response()
        elif event.type == ClientEventType.INTERRUPT:
            logger.info("client.interrupt session_id=%s", self.context.session_id)
            await self.interrupt()

    async def interrupt(self) -> None:
        self.interrupt_event.set()
        self._clear_send_queue()

    async def close(self) -> None:
        if self._send_task:
            self._send_task.cancel()
        if self._model_task and not self._model_task.done():
            self._model_task.cancel()

    def _update_context(self, payload: dict) -> None:
        context = payload.get("context") or {}
        self.context.home_id = context.get("home_id", self.context.home_id)
        self.context.user_id = context.get("user_id", self.context.user_id)
        self.context.locale = context.get("locale", self.context.locale)
        self.context.system_prompt = context.get("system_prompt", self.context.system_prompt)
        self.audio_input_sample_rate = int(context.get("sample_rate", self.audio_input_sample_rate) or 16000)

    def _append_audio_input(self, audio: object) -> None:
        if not isinstance(audio, str):
            return
        try:
            self.audio_input_chunks.append(base64.b64decode(audio))
        except Exception:
            logger.warning("input_audio.append invalid_base64 session_id=%s", self.context.session_id)

    async def _handle_audio_commit(self) -> None:
        audio_chunks = self.audio_input_chunks
        self.audio_input_chunks = []
        if not audio_chunks:
            logger.info("input_audio.commit_empty session_id=%s", self.context.session_id)
            return

        if _cloud_audio_asr_enabled() and self.cloud_asr is not None:
            try:
                result = await self.cloud_asr.transcribe(
                    audio_chunks,
                    sample_rate=self.audio_input_sample_rate,
                    context=self.context,
                )
            except Exception as exc:  # noqa: BLE001 - degrade gracefully on ASR failure
                logger.warning(
                    "cloud_asr.error session_id=%s error=%s", self.context.session_id, exc
                )
                await self._emit_degradation()
                return
            logger.info(
                "cloud_asr.result session_id=%s source=%s language=%s confidence=%s text=%s",
                self.context.session_id,
                result.source,
                result.language,
                result.confidence,
                result.text,
            )
            text = await self._prepare_text_input_for_model(result.text)
            if text is None:
                return
            await self.receive_queue.put({"kind": "text", "data": text})
            await self._start_model_response()
            return

        for chunk in audio_chunks:
            await self.receive_queue.put(
                {
                    "kind": "audio",
                    "data": base64.b64encode(chunk).decode("utf-8"),
                }
            )
        await self._start_model_response()

    async def _start_model_response(self) -> None:
        self.interrupt_event.clear()
        if self._model_task and not self._model_task.done():
            logger.info("model.cancel_previous session_id=%s", self.context.session_id)
            self._model_task.cancel()

        logger.info("model.start_response session_id=%s", self.context.session_id)
        self._model_task = asyncio.create_task(
            self.model.stream_response(
                self.receive_queue,
                self.send_queue,
                self.interrupt_event,
                self.context,
                self.tool_router,
            )
        )

    async def _prepare_text_input_for_model(self, text: str) -> str | None:
        # A new user input starts a new response; a stale barge-in flag from the
        # previous turn must not kill the streaming reply for this one.
        self.interrupt_event.clear()
        if not _cloud_tool_gate_enabled():
            logger.info("voice.input_text session_id=%s text=%s", self.context.session_id, text)
            return text

        try:
            result = await RoutePolicy(
                self.tool_router,
                self.send_queue,
                self.context,
                text_backend=self.text_backend,
            ).prepare_text_for_model(text)
        except Exception as exc:  # noqa: BLE001 - degrade gracefully on routing/planner failure
            logger.warning(
                "route_policy.error session_id=%s error=%s", self.context.session_id, exc
            )
            await self._emit_degradation()
            return None
        logger.info(
            "voice.input_text session_id=%s route=%s handled=%s text=%s",
            self.context.session_id,
            result.route,
            result.handled,
            result.text_for_model,
        )
        if result.handled:
            if result.text_stream is not None:
                return await self._handle_streaming_result(text, result)
            final_text = result.text_for_model
            if not result.is_final_text and self.text_backend is not None:
                try:
                    final_text = await self.text_backend.finalize(
                        result.text_for_model, self.context
                    )
                except Exception as exc:  # noqa: BLE001 - degrade gracefully on finalize failure
                    logger.warning(
                        "voice.finalize_error session_id=%s error=%s",
                        self.context.session_id,
                        exc,
                    )
                    await self._emit_degradation()
                    return None
                logger.info(
                    "voice.finalize session_id=%s route=%s text=%s",
                    self.context.session_id,
                    result.route,
                    final_text,
                )
            logger.info(
                "voice.output_text session_id=%s route=%s text=%s",
                self.context.session_id,
                result.route,
                final_text,
            )
            self._remember_turn(text, final_text)
            if _direct_text_response_enabled():
                await self._send_direct_text_response(final_text, result.route)
                return None
            return _exact_speech_prompt(final_text)
        return result.text_for_model

    async def _handle_streaming_result(self, user_text: str, result) -> str | None:
        if _direct_text_response_enabled():
            final_text = await self._send_streaming_text_response(result.text_stream, result.route)
            if final_text:
                self._remember_turn(user_text, final_text)
            return None

        # Non-direct mode (e.g. the Gemini Live experimental path speaks the
        # text itself): collect the full reply and use the exact-speech prompt.
        sentences = [sentence async for sentence in result.text_stream]
        final_text = "".join(sentences)
        if not final_text:
            await self._emit_degradation()
            return None
        logger.info(
            "voice.output_text session_id=%s route=%s text=%s",
            self.context.session_id,
            result.route,
            final_text,
        )
        self._remember_turn(user_text, final_text)
        return _exact_speech_prompt(final_text)

    async def _send_streaming_text_response(self, stream, route: str) -> str:
        """Forward each streamed sentence as its own response.text.delta.

        The edge TTS speaks sentence-by-sentence, so the first audio starts
        before the full reply is generated. Stops early on barge-in.
        """
        response_id = f"text_resp_{self.context.session_id}"
        await self.send_queue.put({"type": "response.created", "response_id": response_id})
        parts: list[str] = []
        try:
            async for sentence in stream:
                if self.interrupt_event.is_set():
                    logger.info(
                        "voice.stream_interrupted session_id=%s sentences=%s",
                        self.context.session_id,
                        len(parts),
                    )
                    break
                parts.append(sentence)
                await self.send_queue.put(
                    {
                        "type": "response.text.delta",
                        "response_id": response_id,
                        "text": sentence,
                    }
                )
        except Exception as exc:  # noqa: BLE001 - degrade gracefully mid-stream
            logger.warning(
                "voice.stream_error session_id=%s error=%s", self.context.session_id, exc
            )
            if not parts:
                await self._emit_degradation()
                return ""

        final_text = "".join(parts)
        logger.info(
            "voice.output_text session_id=%s route=%s streamed=%s text=%s",
            self.context.session_id,
            route,
            len(parts),
            final_text,
        )
        return final_text

    async def _send_direct_text_response(self, text: str, route: str) -> None:
        response_id = f"text_resp_{self.context.session_id}"
        logger.info(
            "voice.direct_text_response session_id=%s route=%s text=%s",
            self.context.session_id,
            route,
            text,
        )
        await self.send_queue.put({"type": "response.created", "response_id": response_id})
        await self.send_queue.put(
            {
                "type": "response.text.delta",
                "response_id": response_id,
                "text": text,
            }
        )

    async def _emit_degradation(self) -> None:
        """Send a graceful spoken line when a backend fails, instead of silence."""
        response_id = f"degraded_{self.context.session_id}"
        logger.info("voice.degradation session_id=%s text=%s", self.context.session_id, DEGRADATION_TEXT)
        await self.send_queue.put({"type": "response.created", "response_id": response_id})
        await self.send_queue.put(
            {
                "type": "response.text.delta",
                "response_id": response_id,
                "text": DEGRADATION_TEXT,
            }
        )

    def _remember_turn(self, user_text: str, assistant_text: str) -> None:
        if user_text:
            self.context.history.append({"role": "user", "content": user_text})
        if assistant_text:
            self.context.history.append({"role": "assistant", "content": assistant_text})
        max_messages = 24
        if len(self.context.history) > max_messages:
            self.context.history = self.context.history[-max_messages:]

    async def _send_worker(self) -> None:
        try:
            while True:
                message = await self.send_queue.get()
                self._log_send(message)
                await self.websocket.send_json(message)
                self.send_queue.task_done()
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            print(f"[Send Worker Error]: {exc}")

    def _log_send(self, message: dict) -> None:
        event_type = message.get("type")
        if event_type == "response.audio.delta":
            self._audio_delta_send_count += 1
            if self._audio_delta_send_count == 1 or self._audio_delta_send_count % 20 == 0:
                logger.info(
                    "server.send_audio session_id=%s chunks=%s",
                    self.context.session_id,
                    self._audio_delta_send_count,
                )
            return

        logger.info("server.send session_id=%s type=%s", self.context.session_id, event_type)

    def _clear_send_queue(self) -> None:
        while not self.send_queue.empty():
            try:
                self.send_queue.get_nowait()
                self.send_queue.task_done()
            except asyncio.QueueEmpty:
                break


def _cloud_tool_gate_enabled() -> bool:
    return os.getenv("AIR_CLOUD_TOOL_GATE", "1").lower() not in {"0", "false", "no", "off"}


def _cloud_audio_asr_enabled() -> bool:
    return os.getenv("AIR_CLOUD_AUDIO_ASR", "1").lower() not in {"0", "false", "no", "off"}


def _direct_text_response_enabled() -> bool:
    return os.getenv("AIR_DIRECT_TEXT_RESPONSE", "1").lower() not in {"0", "false", "no", "off"}


def _exact_speech_prompt(text: str) -> str:
    return (
        "请只把 <air_speech> 标签中的内容作为语音逐字播报。"
        "不要回答、不要解释、不要改写、不要添加任何开场白或结束语。\n"
        f"<air_speech>{text}</air_speech>"
    )
