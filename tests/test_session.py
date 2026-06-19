from __future__ import annotations

from air_engine.cloud.engine.session import DEGRADATION_TEXT, CognitiveSession
from air_engine.cloud.text import MockText
from air_engine.common.protocol import ServerEventType

from .conftest import DummyToolRouter


class FailingText:
    """Text backend whose calls raise, to exercise graceful degradation."""

    def __init__(self, fail_chat: bool = False, fail_finalize: bool = False) -> None:
        self.fail_chat = fail_chat
        self.fail_finalize = fail_finalize

    async def chat(self, user_text, context, history):
        if self.fail_chat:
            raise RuntimeError("boom-chat")
        return "ok-chat"

    async def finalize(self, instruction, context):
        if self.fail_finalize:
            raise RuntimeError("boom-finalize")
        return "ok-final"


class FakeWebSocket:
    def __init__(self) -> None:
        self.sent: list[dict] = []

    async def send_json(self, message: dict) -> None:
        self.sent.append(message)


def _make_session(tool_router, text_backend) -> tuple[CognitiveSession, FakeWebSocket]:
    from air_engine.common.protocol import SessionContext

    ws = FakeWebSocket()
    session = CognitiveSession(
        websocket=ws,
        context=SessionContext(session_id="s"),
        model=None,
        tool_router=tool_router,
        text_backend=text_backend,
    )
    return session, ws


async def _drain_text_deltas(session) -> list[str]:
    deltas: list[str] = []
    while not session.send_queue.empty():
        message = session.send_queue.get_nowait()
        if message.get("type") == ServerEventType.RESPONSE_TEXT_DELTA:
            deltas.append(message["text"])
    return deltas


async def test_home_control_prompt_is_finalized_not_spoken_raw(monkeypatch):
    monkeypatch.setenv("AIR_CLOUD_TOOL_GATE", "1")
    monkeypatch.setenv("AIR_DIRECT_TEXT_RESPONSE", "1")
    monkeypatch.setenv("AIR_LLM_AGENT_ENABLED", "0")

    router = DummyToolRouter(results={"home_assistant.search_entities": {"entities": []}})
    session, _ = _make_session(router, MockText())

    out = await session._prepare_text_input_for_model("打开客厅灯")

    # Direct response is sent, so the prepared text is consumed (None).
    assert out is None
    deltas = await _drain_text_deltas(session)
    spoken = deltas[-1]
    # The raw tool-result prompt must NOT be spoken; the finalized text is.
    assert spoken == "(mock) 已处理你的请求。"
    assert "用户请求" not in spoken
    # The finalized text (not the prompt) is what gets remembered.
    assert session.context.history[-1] == {
        "role": "assistant",
        "content": "(mock) 已处理你的请求。",
    }


async def test_chat_route_skips_finalize(monkeypatch):
    monkeypatch.setenv("AIR_CLOUD_TOOL_GATE", "1")
    monkeypatch.setenv("AIR_DIRECT_TEXT_RESPONSE", "1")
    monkeypatch.setenv("AIR_LLM_AGENT_ENABLED", "0")

    session, _ = _make_session(DummyToolRouter(), MockText())

    out = await session._prepare_text_input_for_model("陪我聊聊天")

    assert out is None
    deltas = await _drain_text_deltas(session)
    # Chat answers are already final: MockText.chat output, not finalize output.
    assert "mock-chat" in deltas[-1]


async def test_chat_backend_failure_degrades_gracefully(monkeypatch):
    monkeypatch.setenv("AIR_CLOUD_TOOL_GATE", "1")
    monkeypatch.setenv("AIR_DIRECT_TEXT_RESPONSE", "1")
    monkeypatch.setenv("AIR_LLM_AGENT_ENABLED", "0")

    session, _ = _make_session(DummyToolRouter(), FailingText(fail_chat=True))

    out = await session._prepare_text_input_for_model("陪我聊聊天")

    assert out is None
    deltas = await _drain_text_deltas(session)
    assert deltas[-1] == DEGRADATION_TEXT


async def test_finalize_failure_degrades_gracefully(monkeypatch):
    monkeypatch.setenv("AIR_CLOUD_TOOL_GATE", "1")
    monkeypatch.setenv("AIR_DIRECT_TEXT_RESPONSE", "1")
    monkeypatch.setenv("AIR_LLM_AGENT_ENABLED", "0")

    router = DummyToolRouter(results={"home_assistant.search_entities": {"entities": []}})
    session, _ = _make_session(router, FailingText(fail_finalize=True))

    out = await session._prepare_text_input_for_model("打开客厅灯")

    assert out is None
    deltas = await _drain_text_deltas(session)
    assert deltas[-1] == DEGRADATION_TEXT


async def test_history_is_trimmed(monkeypatch):
    monkeypatch.setenv("AIR_CLOUD_TOOL_GATE", "1")
    monkeypatch.setenv("AIR_DIRECT_TEXT_RESPONSE", "1")
    monkeypatch.setenv("AIR_LLM_AGENT_ENABLED", "0")

    session, _ = _make_session(DummyToolRouter(), MockText())
    for n in range(20):
        await session._prepare_text_input_for_model(f"消息{n}")

    assert len(session.context.history) <= 24
