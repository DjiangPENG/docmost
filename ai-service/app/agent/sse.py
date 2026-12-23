import json
from typing import Any, Iterable

EVENT_TYPES = (
    "meta",
    "thinking",
    "text_delta",
    "tool_start",
    "tool_result",
    "done",
    "error",
)


def format_sse_event(event: str, data: Any) -> str:
    if event not in EVENT_TYPES:
        raise ValueError(f"Unknown SSE event type: {event}")
    payload = json.dumps(data, ensure_ascii=False)
    return f"event: {event}\ndata: {payload}\n\n"


def parse_sse_events(text: str) -> list[tuple[str, Any]]:
    events: list[tuple[str, Any]] = []
    for block in text.strip().split("\n\n") if text.strip() else []:
        event = "message"
        data_lines = []
        for line in block.splitlines():
            if line.startswith("event:"):
                event = line[6:].strip()
            elif line.startswith("data:"):
                data_lines.append(line[5:].strip())
        if data_lines:
            raw = "\n".join(data_lines)
            try:
                data = json.loads(raw)
            except json.JSONDecodeError:
                data = raw
            events.append((event, data))
    return events


def stream_is_interrupted(events: Iterable[tuple[str, Any]]) -> bool:
    events = list(events)
    if not events:
        return True
    last_event = events[-1][0]
    return last_event not in ("done", "error")


def encode_events(events: Iterable[tuple[str, Any]]) -> str:
    return "".join(format_sse_event(event, data) for event, data in events)
