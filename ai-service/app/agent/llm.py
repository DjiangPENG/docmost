from enum import Enum


class ThinkingLevel(str, Enum):
    NONE = "none"
    LOW = "low"
    HIGH = "high"
    MAX = "max"


DEFAULT_THINKING_LEVEL = ThinkingLevel.HIGH

_THINKING_BUDGETS = {
    ThinkingLevel.LOW: 1024,
    ThinkingLevel.HIGH: 4096,
    ThinkingLevel.MAX: 8192,
}


def normalize_thinking_level(value: str | None) -> ThinkingLevel:
    if not value:
        return DEFAULT_THINKING_LEVEL
    try:
        return ThinkingLevel(value.lower())
    except ValueError:
        return DEFAULT_THINKING_LEVEL


def prepare_history_messages(messages: list[dict]) -> list[dict]:
    """Keep reasoning_content on historical assistant messages."""
    prepared = []
    for message in messages:
        item = {"role": message["role"], "content": message.get("content", "")}
        if message.get("reasoning_content"):
            item["reasoning_content"] = message["reasoning_content"]
        if message.get("tool_calls"):
            normalized_calls = []
            for call in message["tool_calls"]:
                if call.get("type") == "function" and "function" in call:
                    normalized_calls.append(call)
                    continue
                arguments = call.get("arguments", {})
                if not isinstance(arguments, str):
                    import json

                    arguments = json.dumps(arguments, ensure_ascii=False)
                normalized_calls.append(
                    {
                        "id": call.get("id", ""),
                        "type": "function",
                        "function": {
                            "name": call.get("name", ""),
                            "arguments": arguments,
                        },
                    }
                )
            item["tool_calls"] = normalized_calls
        if message.get("tool_call_id"):
            item["tool_call_id"] = message["tool_call_id"]
        if message.get("name"):
            item["name"] = message["name"]
        prepared.append(item)
    return prepared


def build_chat_request(
    model: str,
    messages: list[dict],
    thinking_level: str | None = None,
    temperature: float = 0.7,
    max_tokens: int = 8192,
) -> dict:
    level = normalize_thinking_level(thinking_level)
    payload: dict = {
        "model": model,
        "messages": prepare_history_messages(messages),
        "max_tokens": min(max_tokens, 8192),
    }
    if level == ThinkingLevel.NONE:
        payload["temperature"] = temperature
        payload["reasoning_effort"] = "none"
        payload["thinking"] = {"type": "disabled"}
    else:
        payload["reasoning_effort"] = level.value
        payload["thinking"] = {
            "type": "enabled",
            "budget_tokens": _THINKING_BUDGETS[level],
        }
        # Thinking mode ignores temperature.
    return payload
