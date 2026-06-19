from __future__ import annotations

from air_engine.cloud.agent.router import RoutePolicy
from air_engine.cloud.text import MockText

from .conftest import DummyToolRouter


async def test_chitchat_routes_to_chat_backend(monkeypatch, context, send_queue):
    monkeypatch.setenv("AIR_LLM_AGENT_ENABLED", "0")
    result = await RoutePolicy(
        DummyToolRouter(), send_queue, context, text_backend=MockText()
    ).prepare_text_for_model("给我讲个笑话")

    assert result.route == "chat"
    assert result.handled is True
    assert result.is_final_text is True
    assert "mock-chat" in result.text_for_model


async def test_chitchat_without_backend_falls_back_to_model(monkeypatch, context, send_queue):
    monkeypatch.setenv("AIR_LLM_AGENT_ENABLED", "0")
    result = await RoutePolicy(
        DummyToolRouter(), send_queue, context, text_backend=None
    ).prepare_text_for_model("随便聊聊")

    # No chat backend: hand the raw text to the streaming model backend.
    assert result.route == "chat"
    assert result.handled is False
    assert result.text_for_model == "随便聊聊"


async def test_chat_backend_receives_history(monkeypatch, context, send_queue):
    monkeypatch.setenv("AIR_LLM_AGENT_ENABLED", "0")
    context.history.append({"role": "user", "content": "我叫小明"})
    context.history.append({"role": "assistant", "content": "好的小明"})

    result = await RoutePolicy(
        DummyToolRouter(), send_queue, context, text_backend=MockText()
    ).prepare_text_for_model("我叫什么")

    # MockText counts prior user turns; with one in history this is round 2.
    assert "第2轮" in result.text_for_model
