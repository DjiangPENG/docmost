from app.agent.llm import (
    DEFAULT_THINKING_LEVEL,
    ThinkingLevel,
    build_chat_request,
    normalize_thinking_level,
)
from app.agent.prompt import (
    INSUFFICIENT_REPLY,
    NO_RESULT_REPLY,
    build_context_block,
    build_messages,
    compose_answer,
)
from app.agent.sse import (
    encode_events,
    format_sse_event,
    parse_sse_events,
    stream_is_interrupted,
)
from app.rag.models import SearchHit


def _hit(page_id="p1", section="第 6 天 Milvus"):
    return SearchHit(
        page_id=page_id,
        title="第 6 天 Milvus",
        section_path=section,
        url=f"/s/wiki/{page_id}",
        text="Milvus 是向量数据库。",
        score=1.0,
    )


def test_sse_seven_event_types_and_roundtrip():
    events = [
        ("meta", {"session_id": "s1"}),
        ("thinking", {"delta": "思考"}),
        ("text_delta", {"delta": "答案"}),
        ("tool_start", {"name": "search_docs"}),
        ("tool_result", {"ok": True}),
        ("done", {"message_id": "m1"}),
        ("error", {"message": "boom", "terminal": True}),
    ]
    text = encode_events(events)
    parsed = parse_sse_events(text)
    assert [e for e, _ in parsed] == [name for name, _ in events]
    assert parsed[0][1]["session_id"] == "s1"
    assert not stream_is_interrupted(parsed[:-1])
    assert stream_is_interrupted([("meta", {})])
    assert format_sse_event("done", {}).startswith("event: done")


def test_thinking_levels_and_payload():
    assert DEFAULT_THINKING_LEVEL == ThinkingLevel.HIGH
    assert normalize_thinking_level("max") == ThinkingLevel.MAX
    assert normalize_thinking_level("bogus") == ThinkingLevel.HIGH

    history = [
        {"role": "user", "content": "q1"},
        {
            "role": "assistant",
            "content": "a1",
            "reasoning_content": "历史思考内容",
        },
    ]
    payload = build_chat_request(
        "deepseek-flash", history, thinking_level="high", temperature=0.7
    )
    assert payload["messages"][1]["reasoning_content"] == "历史思考内容"
    assert "temperature" not in payload
    assert payload["reasoning_effort"] == "high"

    no_thinking = build_chat_request(
        "deepseek-flash", history, thinking_level="none", temperature=0.3
    )
    assert no_thinking["temperature"] == 0.3


def test_prompt_empty_result_and_citation():
    result = compose_answer("问题", [], generate=lambda m: "should not be called")
    assert result.status == "no_result"
    assert result.answer == NO_RESULT_REPLY
    assert result.sources == []

    captured = {}

    def gen(messages):
        captured["messages"] = messages
        return "答案内容引用 [第 6 天 Milvus › 第 6 天 Milvus](/s/wiki/p1)" + "补充说明" * 10

    hits = [_hit()]
    result = compose_answer("Milvus", hits, generate=gen, page_context="当前页内容")
    assert result.status == "answered"
    assert len(result.answer) <= 500
    assert result.sources[0]["page_id"] == "p1"
    joined = "\n".join(m["content"] for m in captured["messages"])
    assert "当前页内容" in joined
    assert "第 6 天 Milvus" in joined
    assert "300 到 500 字" in joined


def test_prompt_insufficient_result():
    result = compose_answer("问题", [_hit()], generate=lambda m: "")
    assert result.status == "insufficient"
    assert result.answer == INSUFFICIENT_REPLY


def test_build_messages_contains_history_roles():
    messages = build_messages(
        "新问题", [_hit()], history=[{"role": "user", "content": "旧问题"}]
    )
    assert messages[0]["role"] == "system"
    assert any(m["content"] == "旧问题" for m in messages[1:-1])


def test_context_includes_related_pages_only_when_present():
    related_hit = SearchHit(
        page_id="p1",
        title="Milvus",
        section_path="Milvus › 概述",
        url="/s/general/p/p1",
        text="Milvus 是向量数据库。",
        score=1.0,
        related=[
            {
                "page_id": "p2",
                "title": "RAG",
                "url": "/s/general/p/p2",
                "relation": "outgoing",
                "kind": "mention",
            }
        ],
    )
    block = build_context_block([related_hit])
    assert "相关页面：RAG (/s/general/p/p2)" in block
    messages = build_messages("问题", [related_hit])
    assert "相关页面：RAG (/s/general/p/p2)" in messages[-1]["content"]

    plain_hit = _hit()
    plain_block = build_context_block([plain_hit])
    assert "相关页面" not in plain_block
    plain_messages = build_messages("问题", [plain_hit])
    assert "相关页面" not in plain_messages[-1]["content"]
