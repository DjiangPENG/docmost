from typing import Any, Callable, TypedDict

from langgraph.graph import END, START, StateGraph

from .tools import ToolPermissionError, ToolRegistry


class AgentState(TypedDict, total=False):
    messages: list[dict]
    pending_tool_calls: list[dict]
    tool_results: list[dict]
    final_answer: str | None
    steps: int
    stopped_reason: str | None


class AgentGraph:
    """LangGraph tool loop: model decision node + tool execution node."""

    def __init__(
        self,
        llm: Callable[[list[dict], list[dict]], dict],
        tools: ToolRegistry,
        recursion_limit: int = 100,
        event_callback: Callable[[str, dict], None] | None = None,
    ):
        self.llm = llm
        self.tools = tools
        self.recursion_limit = recursion_limit
        self.event_callback = event_callback
        self._graph = self._build()

    def _emit(self, event: str, data: dict) -> None:
        if self.event_callback is not None:
            self.event_callback(event, data)

    def _call_model(self, state: AgentState) -> AgentState:
        steps = state.get("steps", 0)
        messages = list(state.get("messages", []))
        response = self.llm(messages, self.tools.specs())
        assistant_message = {
            "role": "assistant",
            "content": response.get("content", ""),
        }
        if response.get("reasoning_content"):
            assistant_message["reasoning_content"] = response["reasoning_content"]
            self._emit("thinking", {"content": response["reasoning_content"]})
        tool_calls = response.get("tool_calls") or []
        if tool_calls:
            assistant_message["tool_calls"] = tool_calls
            messages.append(assistant_message)
            return {
                **state,
                "messages": messages,
                "pending_tool_calls": tool_calls,
                "steps": steps,
            }
        messages.append(assistant_message)
        content = response.get("content", "")
        if content:
            self._emit("text_delta", {"delta": content})
        return {
            **state,
            "messages": messages,
            "pending_tool_calls": [],
            "final_answer": content,
            "steps": steps,
        }

    def _run_tools(self, state: AgentState) -> AgentState:
        messages = list(state.get("messages", []))
        results = list(state.get("tool_results", []))
        for call in state.get("pending_tool_calls", []):
            name = call.get("name") or call.get("function", {}).get("name", "")
            arguments = call.get("arguments") or call.get("function", {}).get("arguments", {})
            if isinstance(arguments, str):
                import json

                try:
                    arguments = json.loads(arguments)
                except json.JSONDecodeError:
                    arguments = {}
            self._emit("tool_start", {"name": name, "tool_call_id": call.get("id")})
            try:
                output = self.tools.execute(name, arguments)
                result = {"ok": True, "result": output}
            except ToolPermissionError as exc:
                result = {"ok": False, "error": str(exc)}
            except Exception as exc:  # unified tool error handling
                result = {"ok": False, "error": str(exc)}
            self._emit(
                "tool_result",
                {
                    "name": name,
                    "tool_call_id": call.get("id"),
                    "ok": result["ok"],
                    "error": result.get("error"),
                },
            )
            results.append({"name": name, "tool_call_id": call.get("id"), **result})
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": call.get("id", ""),
                    "name": name,
                    "content": result
                    if isinstance(result, str)
                    else __import__("json").dumps(result, ensure_ascii=False),
                }
            )
        return {
            **state,
            "messages": messages,
            "pending_tool_calls": [],
            "tool_results": results,
            "steps": state.get("steps", 0) + 1,
        }

    def _after_model(self, state: AgentState) -> str:
        if state.get("pending_tool_calls"):
            if state.get("steps", 0) >= self.recursion_limit:
                return "stop"
            return "tools"
        return "end"

    def _stop(self, state: AgentState) -> AgentState:
        return {**state, "stopped_reason": "recursion_limit"}

    def _build(self):
        graph = StateGraph(AgentState)
        graph.add_node("model", self._call_model)
        graph.add_node("tools", self._run_tools)
        graph.add_node("stop", self._stop)
        graph.add_edge(START, "model")
        graph.add_conditional_edges(
            "model",
            self._after_model,
            {"tools": "tools", "end": END, "stop": "stop"},
        )
        graph.add_edge("tools", "model")
        graph.add_edge("stop", END)
        return graph.compile()

    def invoke(self, messages: list[dict], **kwargs) -> AgentState:
        initial: AgentState = {
            "messages": list(messages),
            "pending_tool_calls": [],
            "tool_results": [],
            "final_answer": None,
            "steps": 0,
        }
        return self._graph.invoke(
            initial,
            config={"recursion_limit": self.recursion_limit * 3 + 10, **kwargs},
        )
