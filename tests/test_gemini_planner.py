from __future__ import annotations

from google.genai import types

from air_engine.cloud.agent.gemini_planner import (
    _build_contents,
    _compact_result,
    _first_function_call_part,
    _sanitize_tool_name,
    _tools_config,
)
from air_engine.common.protocol import SessionContext


def test_tool_names_are_sanitized_for_gemini():
    assert _sanitize_tool_name("home_assistant.search_entities") == (
        "home_assistant_search_entities"
    )


def test_tools_config_builds_function_declarations():
    tools = [
        {
            "name": "home_assistant.search_entities",
            "description": "搜索实体",
            "parameters": {
                "type": "object",
                "properties": {"query": {"type": "string"}},
                "required": ["query"],
            },
        }
    ]
    config = _tools_config(tools, types)
    assert len(config) == 1
    declaration = config[0].function_declarations[0]
    assert declaration.name == "home_assistant_search_entities"


def test_tools_config_omits_empty_object_parameters():
    # Gemini rejects OBJECT schemas with no properties (e.g. get_states).
    tools = [
        {
            "name": "home_assistant.get_states",
            "description": "全量状态",
            "parameters": {"type": "object", "properties": {}},
        }
    ]
    declaration = _tools_config(tools, types)[0].function_declarations[0]
    assert declaration.parameters is None


def test_build_contents_includes_history_and_observations():
    context = SessionContext(session_id="s")
    context.history.extend(
        [
            {"role": "user", "content": "我叫小明"},
            {"role": "assistant", "content": "你好小明"},
        ]
    )
    observations = [
        {
            "tool_name": "home_assistant.search_entities",
            "arguments": {"query": "书房灯"},
            "result": {"entities": [{"entity_id": "light.study"}]},
        }
    ]

    contents = _build_contents("书房灯什么状态", observations, context, types)

    # history(2) + user text + function call + function response
    assert len(contents) == 5
    assert contents[0].role == "user"
    assert contents[1].role == "model"
    assert contents[2].parts[0].text == "书房灯什么状态"
    assert contents[3].parts[0].function_call.name == "home_assistant_search_entities"
    assert contents[4].role == "tool"
    assert contents[4].parts[0].function_response.name == "home_assistant_search_entities"


def test_build_contents_replays_thought_signature():
    # Gemini 3 rejects the tool-result turn unless the signature it emitted on
    # the original function call is echoed back on the replayed call part.
    observations = [
        {
            "tool_name": "home_assistant.search_entities",
            "arguments": {"query": "书房灯"},
            "result": {"entities": []},
            "thought_signature": b"sig-123",
        }
    ]

    contents = _build_contents("书房灯", observations, None, types)

    call_part = contents[1].parts[0]
    assert call_part.function_call.name == "home_assistant_search_entities"
    assert call_part.thought_signature == b"sig-123"


def test_build_contents_without_signature_leaves_it_unset():
    observations = [
        {
            "tool_name": "home_assistant.get_states",
            "arguments": {},
            "result": {"states": []},
        }
    ]

    contents = _build_contents("状态", observations, None, types)

    assert contents[1].parts[0].thought_signature is None


def test_first_function_call_part_carries_signature():
    part = types.Part.from_function_call(name="home_assistant_get_state", args={"entity_id": "light.study"})
    part.thought_signature = b"sig-xyz"
    content = types.Content(role="model", parts=[part])
    candidate = types.Candidate(content=content)
    chunk = types.GenerateContentResponse(candidates=[candidate])

    found = _first_function_call_part(chunk)
    assert found is not None
    assert found.function_call.name == "home_assistant_get_state"
    assert found.thought_signature == b"sig-xyz"


def test_compact_result_truncates_huge_payloads():
    huge = {"states": [{"entity_id": f"light.l{i}", "attributes": "x" * 50} for i in range(500)]}
    compacted = _compact_result(huge)
    assert compacted["truncated"] is True
    assert len(compacted["preview"]) <= 4000


def test_compact_result_keeps_small_payloads():
    small = {"entities": [{"entity_id": "light.study"}]}
    assert _compact_result(small) == small
