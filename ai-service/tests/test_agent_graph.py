from app.agent.graph import AgentGraph
from app.agent.tools import ToolRegistry


def test_multi_turn_tool_loop():
    calls = {"model": 0}

    def llm(messages, tool_specs):
        calls["model"] += 1
        if calls["model"] == 1:
            return {
                "content": "",
                "tool_calls": [
                    {"id": "c1", "name": "search_docs", "arguments": {"q": "Milvus"}}
                ],
            }
        assert any(m.get("role") == "tool" for m in messages)
        return {"content": "最终答案"}

    tools = ToolRegistry(
        "user", handlers={"search_docs": lambda q: [{"title": "Milvus"}]}
    )
    result = AgentGraph(llm, tools).invoke([{"role": "user", "content": "问题"}])
    assert result["final_answer"] == "最终答案"
    assert result["tool_results"][0]["ok"] is True
    assert calls["model"] == 2


def test_tool_error_is_returned_to_model():
    seen = []

    def llm(messages, tool_specs):
        if not any(m.get("role") == "tool" for m in messages):
            return {
                "content": "",
                "tool_calls": [{"id": "c1", "name": "read_page", "arguments": {}}],
            }
        seen.extend(messages)
        return {"content": "工具失败了，我来说明"}

    def broken_read_page():
        raise RuntimeError("page unavailable")

    tools = ToolRegistry("user", handlers={"read_page": broken_read_page})
    result = AgentGraph(llm, tools).invoke([{"role": "user", "content": "读页"}])
    tool_message = next(m for m in seen if m.get("role") == "tool")
    assert "page unavailable" in tool_message["content"]
    assert result["final_answer"].startswith("工具失败")


def test_recursion_limit_stops_loop():
    def llm(messages, tool_specs):
        return {
            "content": "",
            "tool_calls": [{"id": "c", "name": "search_docs", "arguments": {}}],
        }

    tools = ToolRegistry("user", handlers={"search_docs": lambda: []})
    result = AgentGraph(llm, tools, recursion_limit=3).invoke(
        [{"role": "user", "content": "loop"}]
    )
    assert result["stopped_reason"] == "recursion_limit"
    assert result["steps"] == 3
