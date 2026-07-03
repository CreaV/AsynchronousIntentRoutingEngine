from __future__ import annotations

import asyncio
import base64
from typing import Any

from air_engine.common.intents import IntentResult
from air_engine.common.logging import get_logger
from air_engine.common.protocol import ServerEventType
from air_engine.common.routing import IntentRequest, intent_result_to_request
from air_engine.edge.asr.base import AsrResult, EdgeAsr, transcribe_result
from air_engine.edge.asr.mock_asr import MockAsr
from air_engine.edge.audio.jitter_buffer import JitterBuffer
from air_engine.edge.audio.vad import (
    EnergyVadDetector,
    VadDetector,
    VadState,
    VadStateMachine,
)
from air_engine.edge.client.gateway_client import GatewayClient
from air_engine.edge.home_assistant.local_client import LocalHomeAssistantClient
from air_engine.edge.nlu.intent_classifier import FastIntentClassifier
from air_engine.edge.router.local_router import LocalIntentRouter
from air_engine.edge.tts.base import EdgeTts
from air_engine.edge.tts.console_tts import ConsoleTts
from air_engine.edge.wake.session_mode import WakeSession

logger = get_logger(__name__)


class HomeDeviceRuntime:
    def __init__(
        self,
        gateway_url: str,
        asr: EdgeAsr | None = None,
        tts: EdgeTts | None = None,
        home_assistant: LocalHomeAssistantClient | None = None,
        vad_detector: VadDetector | None = None,
        cloud_fallback_enabled: bool = True,
        wake_idle_timeout_seconds: float | None = 12.0,
        edge_sample_rate: int = 16000,
        asr_cloud_fallback_enabled: bool = True,
        asr_cloud_fallback_confidence: float = 0.6,
        asr_cloud_fallback_min_chars: int = 1,
        barge_in_min_speech_frames: int = 5,
        speaker_verifier: Any = None,
    ) -> None:
        self.gateway = GatewayClient(gateway_url)
        self.vad = VadStateMachine()
        self.vad_detector = vad_detector or EnergyVadDetector()
        self.jitter_buffer = JitterBuffer()
        self.asr = asr or MockAsr()
        self.tts = tts or ConsoleTts()
        self.home_assistant = home_assistant or LocalHomeAssistantClient.from_env()
        self.local_router = LocalIntentRouter(self.home_assistant)
        self.intent_classifier = FastIntentClassifier()
        self.wake_session = WakeSession(idle_timeout_seconds=wake_idle_timeout_seconds)
        self.cloud_fallback_enabled = cloud_fallback_enabled
        self.edge_sample_rate = edge_sample_rate
        self.asr_cloud_fallback_enabled = asr_cloud_fallback_enabled
        self.asr_cloud_fallback_confidence = asr_cloud_fallback_confidence
        self.asr_cloud_fallback_min_chars = asr_cloud_fallback_min_chars
        self._is_playing_remote_audio = False
        self._is_playing_local_tts = False
        self._speak_queue: asyncio.Queue[str] = asyncio.Queue()
        self._speak_worker_task: asyncio.Task | None = None
        self.barge_in_min_speech_frames = max(1, barge_in_min_speech_frames)
        self._barge_in_speech_frames = 0
        self.speaker_verifier = speaker_verifier

    async def run(self) -> None:
        await self.gateway.run(self.handle_server_event)

    async def handle_utterance(self, audio_chunks: list[bytes]) -> None:
        if not self.wake_session.is_awake:
            return

        # Speaker verification: only the enrolled owner is processed. Other
        # people and overlapping speech (which won't match the profile) are
        # ignored. Disabled when no profile is configured.
        if self.speaker_verifier is not None and not self.speaker_verifier.verify(
            audio_chunks, self.edge_sample_rate
        ):
            logger.info("speaker.rejected session_id=edge")
            return

        asr_result = await transcribe_result(self.asr, audio_chunks)
        await self.handle_asr_result(asr_result)
        text = asr_result.text

        # Edge-cloud ASR fusion tier 1: when the edge transcript is unreliable
        # (empty or low confidence), send the raw AUDIO to the cloud so the
        # cloud ASR can re-transcribe it, instead of handing a possibly-wrong
        # edge transcript to the LLM.
        if self._should_send_audio_to_cloud(asr_result):
            logger.info(
                "edge_asr.route decision=cloud_audio confidence=%s chars=%s",
                asr_result.confidence,
                len(text.strip()),
            )
            await self.gateway.send_audio_for_cloud_fallback(audio_chunks, sample_rate=self.edge_sample_rate)
            self.wake_session.touch()
            return

        intent = self.intent_classifier.classify(text)
        request = intent_result_to_request(intent)
        await self.handle_route_decision(text, intent, request)
        self.wake_session.touch()

        # Tier 2: trusted edge transcript with a confident local intent runs on
        # the edge for lowest latency and offline capability.
        if intent.is_local_ready:
            result = await self.local_router.route(request)
            if result.handled:
                logger.info("edge_asr.route decision=local intent=%s", intent.name)
                if result.message:
                    await self.speak_text(result.message)
                return

        if request.is_rejected:
            return

        if not self.cloud_fallback_enabled:
            await self.speak_text("需要云端处理")
            return

        # Tier 3: trusted transcript but the task is chitchat / complex -> send
        # the edge TEXT to the cloud LLM (no need to re-transcribe).
        logger.info("edge_asr.route decision=cloud_text intent=%s", intent.name)
        await self.gateway.send_text_for_cloud_fallback(request.text)

    async def handle_route_decision(
        self,
        text: str,
        intent: IntentResult,
        request: IntentRequest,
    ) -> None:
        pass

    async def handle_asr_result(self, result: AsrResult) -> None:
        pass

    async def handle_wake_detected(self) -> None:
        pass

    async def handle_wake_sleep(self) -> None:
        # End of a conversation session: forget the locked primary speaker so
        # the next session re-picks whoever speaks first.
        verifier = self.speaker_verifier
        reset = getattr(verifier, "reset_dynamic", None) if verifier is not None else None
        if reset is not None:
            reset()
            logger.info("speaker.primary_reset")

    async def speak_text(self, text: str) -> None:
        """Queue text for TTS playback without blocking the caller.

        Playback runs on a background worker so the audio capture loop keeps
        feeding VAD/barge-in/wake-timeout while the device is speaking; a
        synchronous await here would deafen the device for the whole utterance.
        """
        if not text:
            return
        self._ensure_speak_worker()
        await self._speak_queue.put(text)

    @property
    def is_local_tts_busy(self) -> bool:
        return self._is_playing_local_tts or not self._speak_queue.empty()

    def _ensure_speak_worker(self) -> None:
        if self._speak_worker_task is None or self._speak_worker_task.done():
            self._speak_worker_task = asyncio.get_running_loop().create_task(self._speak_worker())

    async def _speak_worker(self) -> None:
        while True:
            text = await self._speak_queue.get()
            self._is_playing_local_tts = True
            try:
                await self._play_text(text)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - keep speaking future texts
                logger.warning("edge_tts.play_error error=%s", exc)
            finally:
                self._is_playing_local_tts = False
                self._speak_queue.task_done()

    async def _play_text(self, text: str) -> None:
        await self.tts.speak(text)

    async def handle_vad_frame(self, is_speech: bool) -> None:
        self.vad.update(is_speech)

        # Require sustained speech before barge-in so a single noisy frame, a
        # click, or a TTS echo tail does not interrupt playback.
        if is_speech:
            self._barge_in_speech_frames += 1
        else:
            self._barge_in_speech_frames = 0

        if not (self._is_playing_remote_audio or self._is_playing_local_tts):
            return
        if self._barge_in_speech_frames < self.barge_in_min_speech_frames:
            return

        logger.info("barge_in.trigger frames=%s", self._barge_in_speech_frames)
        self._barge_in_speech_frames = 0
        if self._is_playing_remote_audio:
            await self.interrupt_remote_audio()
        if self._is_playing_local_tts:
            await self.interrupt_local_tts()

    async def handle_audio_frame(
        self,
        pcm_frame: bytes,
        sample_rate: int = 16000,
    ) -> VadState:
        is_speech = self.vad_detector.is_speech(pcm_frame, sample_rate)
        await self.handle_vad_frame(is_speech)
        return self.vad.state

    async def interrupt_remote_audio(self) -> None:
        self.jitter_buffer.clear()
        self._is_playing_remote_audio = False
        await self.gateway.send_interrupt()

    async def interrupt_local_tts(self) -> None:
        self._clear_speak_queue()
        self._is_playing_local_tts = False
        interrupt = getattr(self.tts, "interrupt", None)
        if interrupt is not None:
            await interrupt()

    def _clear_speak_queue(self) -> None:
        while not self._speak_queue.empty():
            try:
                self._speak_queue.get_nowait()
                self._speak_queue.task_done()
            except asyncio.QueueEmpty:
                break

    async def handle_server_event(self, event: dict[str, Any]) -> None:
        event_type = event.get("type")

        if event_type == ServerEventType.RESPONSE_CREATED:
            self.wake_session.touch()
            self._is_playing_remote_audio = True
            return

        if event_type == ServerEventType.RESPONSE_AUDIO_DELTA:
            self.wake_session.touch()
            audio = event.get("audio")
            if not isinstance(audio, str):
                return

            await self.jitter_buffer.push(base64.b64decode(audio))
            self._is_playing_remote_audio = True
            return

        if event_type == ServerEventType.RESPONSE_TEXT_DELTA:
            self.wake_session.touch()

    # Plausible Mandarin speech runs roughly 3-5 chars/second; transcripts far
    # outside this band mean the edge ASR mis-heard (too few chars for a long
    # capture) or hallucinated (too many), regardless of its confidence value.
    # This matters for SenseVoice, whose confidence is binary (empty=0.0,
    # non-empty=0.9): the rate check is the only low-confidence signal it has.
    ASR_MIN_CHARS_PER_SECOND = 1.0
    ASR_MAX_CHARS_PER_SECOND = 12.0
    ASR_RATE_CHECK_MIN_SECONDS = 2.0

    def _should_send_audio_to_cloud(self, result: AsrResult) -> bool:
        if not self.cloud_fallback_enabled or not self.asr_cloud_fallback_enabled:
            return False
        text = result.text.strip()
        if len(text) < self.asr_cloud_fallback_min_chars:
            return True
        if self._transcript_rate_is_implausible(text, result.duration_seconds):
            logger.info(
                "edge_asr.route reason=implausible_rate chars=%s duration=%s",
                len(text),
                result.duration_seconds,
            )
            return True
        if result.confidence is None:
            return False
        return result.confidence < self.asr_cloud_fallback_confidence

    def _transcript_rate_is_implausible(self, text: str, duration_seconds: float | None) -> bool:
        duration = duration_seconds or 0.0
        if duration < self.ASR_RATE_CHECK_MIN_SECONDS:
            return False
        rate = len(text) / duration
        return rate < self.ASR_MIN_CHARS_PER_SECOND or rate > self.ASR_MAX_CHARS_PER_SECOND
