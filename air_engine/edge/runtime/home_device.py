from __future__ import annotations

import base64
from typing import Any

from air_engine.common.intents import IntentResult
from air_engine.common.protocol import ServerEventType
from air_engine.common.routing import IntentRequest, intent_result_to_request
from air_engine.edge.asr.base import EdgeAsr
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


class HomeDeviceRuntime:
    def __init__(
        self,
        gateway_url: str,
        asr: EdgeAsr | None = None,
        tts: EdgeTts | None = None,
        home_assistant: LocalHomeAssistantClient | None = None,
        vad_detector: VadDetector | None = None,
        cloud_fallback_enabled: bool = True,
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
        self.wake_session = WakeSession()
        self.cloud_fallback_enabled = cloud_fallback_enabled
        self._is_playing_remote_audio = False

    async def run(self) -> None:
        await self.gateway.run(self.handle_server_event)

    async def handle_utterance(self, audio_chunks: list[bytes]) -> None:
        if not self.wake_session.is_awake:
            return

        text = await self.asr.transcribe(audio_chunks)
        intent = self.intent_classifier.classify(text)
        request = intent_result_to_request(intent)
        await self.handle_route_decision(text, intent, request)
        self.wake_session.touch()

        if intent.is_local_ready:
            result = await self.local_router.route(request)
            if result.handled:
                if result.message:
                    await self.tts.speak(result.message)
                return

        if request.is_rejected:
            return

        if not self.cloud_fallback_enabled:
            await self.tts.speak("需要云端处理")
            return

        await self.gateway.send_text_for_cloud_fallback(request.text)

    async def handle_route_decision(
        self,
        text: str,
        intent: IntentResult,
        request: IntentRequest,
    ) -> None:
        pass

    async def handle_vad_frame(self, is_speech: bool) -> None:
        state = self.vad.update(is_speech)
        if state == VadState.SPEAKING and self._is_playing_remote_audio:
            await self.interrupt_remote_audio()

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

    async def handle_server_event(self, event: dict[str, Any]) -> None:
        event_type = event.get("type")

        if event_type == ServerEventType.RESPONSE_CREATED:
            self._is_playing_remote_audio = True
            return

        if event_type == ServerEventType.RESPONSE_AUDIO_DELTA:
            audio = event.get("audio")
            if not isinstance(audio, str):
                return

            await self.jitter_buffer.push(base64.b64decode(audio))
            self._is_playing_remote_audio = True
