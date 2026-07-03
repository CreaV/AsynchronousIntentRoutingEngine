from __future__ import annotations

from air_engine.common.protocol import ServerEventType
from air_engine.common.text_stream import SentenceStreamSplitter

from .conftest import DummyToolRouter
from .test_session import _drain_text_deltas, _make_session


# --- incremental sentence splitter ---

def test_splitter_emits_sentence_on_terminator():
    splitter = SentenceStreamSplitter()
    assert splitter.push("今天天气") == []
    assert splitter.push("不错。明天") == ["今天天气不错。"]
    assert splitter.flush() == "明天"


def test_splitter_caps_runons():
    splitter = SentenceStreamSplitter(max_chars=5)
    sentences = splitter.push("啊" * 12)
    assert sentences == ["啊" * 5, "啊" * 5]
    assert splitter.flush() == "啊啊"


def test_splitter_flush_empty():
    splitter = SentenceStreamSplitter()
    assert splitter.flush() is None


# --- streaming chat backend through the session ---

class StreamingText:
    """Chat backend that streams sentences, like GeminiText.chat_stream."""

    def __init__(self, sentences: list[str]) -> None:
        self.sentences = sentences

    async def chat(self, user_text, context, history):
        return "".join(self.sentences)

    async def chat_stream(self, user_text, context, history):
        for sentence in self.sentences:
            yield sentence

    async def finalize(self, instruction, context):
        return "(final) 已处理。"


async def test_chat_stream_sends_each_sentence_as_delta(monkeypatch):
    monkeypatch.setenv("AIR_CLOUD_TOOL_GATE", "1")
    monkeypatch.setenv("AIR_DIRECT_TEXT_RESPONSE", "1")
    monkeypatch.setenv("AIR_LLM_AGENT_ENABLED", "0")

    backend = StreamingText(["第一句。", "第二句。", "第三句。"])
    session, _ = _make_session(DummyToolRouter(), backend)

    out = await session._prepare_text_input_for_model("给我讲个故事")

    assert out is None
    deltas = await _drain_text_deltas(session)
    # Each sentence goes out as its own delta so the edge TTS can start early.
    assert deltas == ["第一句。", "第二句。", "第三句。"]
    # History remembers the full joined reply.
    assert session.context.history[-1] == {
        "role": "assistant",
        "content": "第一句。第二句。第三句。",
    }


async def test_chat_stream_stops_on_barge_in(monkeypatch):
    monkeypatch.setenv("AIR_CLOUD_TOOL_GATE", "1")
    monkeypatch.setenv("AIR_DIRECT_TEXT_RESPONSE", "1")
    monkeypatch.setenv("AIR_LLM_AGENT_ENABLED", "0")

    session, _ = _make_session(DummyToolRouter(), StreamingText([]))

    class InterruptingStream:
        def __init__(self, session) -> None:
            self.session = session
            self.emitted = 0

        def __aiter__(self):
            return self

        async def __anext__(self):
            self.emitted += 1
            if self.emitted == 2:
                # Barge-in arrives while the second sentence is generating.
                self.session.interrupt_event.set()
            if self.emitted > 3:
                raise StopAsyncIteration
            return f"第{self.emitted}句。"

    final_text = await session._send_streaming_text_response(
        InterruptingStream(session), route="chat"
    )

    deltas = await _drain_text_deltas(session)
    # The first sentence was sent; the rest were dropped after the interrupt.
    assert deltas == ["第1句。"]
    assert final_text == "第1句。"


async def test_chat_stream_failure_before_output_degrades(monkeypatch):
    monkeypatch.setenv("AIR_CLOUD_TOOL_GATE", "1")
    monkeypatch.setenv("AIR_DIRECT_TEXT_RESPONSE", "1")
    monkeypatch.setenv("AIR_LLM_AGENT_ENABLED", "0")

    class FailingStreamText(StreamingText):
        async def chat_stream(self, user_text, context, history):
            raise RuntimeError("boom-stream")
            yield  # pragma: no cover - makes this an async generator

    from air_engine.cloud.engine.session import DEGRADATION_TEXT

    session, _ = _make_session(DummyToolRouter(), FailingStreamText([]))

    out = await session._prepare_text_input_for_model("聊聊天")

    assert out is None
    deltas = await _drain_text_deltas(session)
    assert deltas[-1] == DEGRADATION_TEXT
