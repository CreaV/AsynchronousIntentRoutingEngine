from __future__ import annotations

from air_engine.common.intents import IntentRoute
from air_engine.edge.asr.base import EdgeAsr
from air_engine.edge.asr.mock_asr import MockAsr
from air_engine.edge.audio.jitter_buffer import JitterBuffer
from air_engine.edge.audio.vad import VadStateMachine
from air_engine.edge.client.gateway_client import GatewayClient
from air_engine.edge.home_assistant.local_client import LocalHomeAssistantClient
from air_engine.edge.nlu.intent_classifier import FastIntentClassifier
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
    ) -> None:
        self.gateway = GatewayClient(gateway_url)
        self.vad = VadStateMachine()
        self.jitter_buffer = JitterBuffer()
        self.asr = asr or MockAsr()
        self.tts = tts or ConsoleTts()
        self.home_assistant = home_assistant or LocalHomeAssistantClient.from_env()
        self.intent_classifier = FastIntentClassifier()
        self.wake_session = WakeSession()

    async def run(self) -> None:
        await self.gateway.run()

    async def handle_utterance(self, audio_chunks: list[bytes]) -> None:
        if not self.wake_session.is_awake:
            return

        text = await self.asr.transcribe(audio_chunks)
        intent = self.intent_classifier.classify(text)
        self.wake_session.touch()

        if intent.is_local_ready and intent.name == "home_assistant.call_service":
            await self.home_assistant.execute_intent(intent.slots)
            await self.tts.speak("已执行")
            return

        if intent.route == IntentRoute.REJECT:
            return

        await self.gateway.send_text_for_cloud_fallback(text)
