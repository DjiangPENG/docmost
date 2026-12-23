import os
import re
import threading
import time
import uuid
from dataclasses import dataclass

MAX_TRACE_CHARS = 20000

# USD per 1M tokens. Sample (input=255, cache_read=768, output=37) = 0.000125508 USD.
MODEL_PRICES_PER_MILLION = {
    "deepseek-flash": {
        "input": 0.32,
        "cache_read": 0.032,
        "output": 0.522486,
    }
}

_SECRET_PATTERNS = [
    (re.compile(r"sk-[A-Za-z0-9_-]{6,}"), "sk-***"),
    (re.compile(r"(?i)bearer\s+[A-Za-z0-9._~+/=-]{8,}"), "Bearer ***"),
    (
        re.compile(
            r"(?i)\b(password|passwd|secret|token|api[_-]?key|authorization|app_secret|database_url)\b\s*[:=]\s*[^\s,;\"']+"
        ),
        r"\1=***",
    ),
    (re.compile(r"(?i)(https?://[^:/\s]+:)[^@\s]+@"), r"\1***@"),
]


def sanitize_text(value: str, max_chars: int = MAX_TRACE_CHARS) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        value = str(value)
    for pattern, replacement in _SECRET_PATTERNS:
        value = pattern.sub(replacement, value)
    if len(value) > max_chars:
        suffix = "…[truncated]"
        value = value[: max_chars - len(suffix)] + suffix
    return value


def sanitize_payload(value, max_chars: int = MAX_TRACE_CHARS):
    if isinstance(value, str):
        return sanitize_text(value, max_chars)
    if isinstance(value, dict):
        result = {}
        for key, item in list(value.items())[:100]:
            lower = str(key).lower()
            if any(word in lower for word in ("password", "secret", "token", "api_key", "apikey")):
                result[str(key)] = "***"
            else:
                result[str(key)] = sanitize_payload(item, max_chars)
        return result
    if isinstance(value, (list, tuple)):
        return [sanitize_payload(item, max_chars) for item in list(value)[:200]]
    return value


def estimate_cost(
    input_tokens: int,
    output_tokens: int,
    cache_read_tokens: int = 0,
    model: str = "deepseek-flash",
) -> float:
    prices = MODEL_PRICES_PER_MILLION[model]
    return (
        input_tokens * prices["input"]
        + cache_read_tokens * prices["cache_read"]
        + output_tokens * prices["output"]
    ) / 1_000_000


def model_price_config(model: str = "deepseek-flash") -> dict:
    return {
        "modelName": model,
        "matchPattern": f"^{re.escape(model)}$",
        "prices": MODEL_PRICES_PER_MILLION[model],
        "unit": "per_1M_tokens",
    }


@dataclass
class TraceRecord:
    trace_id: str
    timestamp: str
    name: str
    session_id: str
    user_id: str
    input: dict
    output: str
    generation: dict
    tools: list[dict]


class Observability:
    """Langfuse side-channel tracer; all failures degrade to no-op."""

    def __init__(
        self,
        host: str = "",
        public_key: str = "",
        secret_key: str = "",
        http_post=None,
        timeout: float = 2.0,
        max_chars: int = MAX_TRACE_CHARS,
        background_init: bool = True,
    ):
        self.host = host.rstrip("/")
        self.public_key = public_key
        self.secret_key = secret_key
        self._http_post = http_post
        self.timeout = timeout
        self.max_chars = max_chars
        self.enabled = bool(host and public_key and secret_key)
        self.status = "disabled" if not self.enabled else "initializing"
        self.last_error: str | None = None
        self._lock = threading.Lock()
        self._init_thread: threading.Thread | None = None
        if self.enabled and background_init:
            self._init_thread = threading.Thread(target=self.initialize, daemon=True)
            self._init_thread.start()

    @classmethod
    def from_env(cls) -> "Observability":
        return cls(
            host=os.getenv("LANGFUSE_HOST", ""),
            public_key=os.getenv("LANGFUSE_PUBLIC_KEY", ""),
            secret_key=os.getenv("LANGFUSE_SECRET_KEY", ""),
        )

    def _post(self, path: str, payload: dict):
        if self._http_post is not None:
            return self._http_post(path, payload, self.timeout)
        import httpx

        return httpx.post(
            f"{self.host}{path}",
            json=payload,
            auth=(self.public_key, self.secret_key),
            timeout=self.timeout,
        )

    def initialize(self) -> bool:
        if not self.enabled:
            self.status = "disabled"
            return False
        try:
            self._post(
                "/api/public/ingestion",
                {
                    "batch": [
                        {
                            "id": str(uuid.uuid4()),
                            "type": "trace-create",
                            "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                            "body": {
                                "id": str(uuid.uuid4()),
                                "name": "docmost-ai-healthcheck",
                                "metadata": {"modelPrices": model_price_config()},
                            },
                        }
                    ]
                },
            )
            with self._lock:
                self.status = "ready"
                self.last_error = None
            return True
        except Exception as exc:
            with self._lock:
                self.status = "degraded"
                self.last_error = str(exc)
            return False

    def health(self) -> dict:
        with self._lock:
            return {"status": self.status, "enabled": self.enabled, "error": self.last_error}

    def build_ingestion_batch(self, record: TraceRecord, events: list[dict]) -> dict:
        batch = [
            {
                "id": str(uuid.uuid4()),
                "type": "trace-create",
                "timestamp": record.timestamp,
                "body": {
                    "id": record.trace_id,
                    "name": record.name,
                    "timestamp": record.timestamp,
                    "sessionId": record.session_id,
                    "userId": record.user_id,
                    "input": sanitize_payload(record.input, self.max_chars),
                    "output": sanitize_text(record.output, self.max_chars),
                    "metadata": {"modelPrices": model_price_config()},
                },
            },
            {
                "id": str(uuid.uuid4()),
                "type": "generation-create",
                "timestamp": record.timestamp,
                "body": sanitize_payload(record.generation, self.max_chars),
            },
        ]
        for tool in record.tools:
            batch.append(
                {
                    "id": str(uuid.uuid4()),
                    "type": "span-create",
                    "timestamp": record.timestamp,
                    "body": sanitize_payload(
                        {
                            "id": str(uuid.uuid4()),
                            "traceId": record.trace_id,
                            "name": f"tool:{tool.get('name', 'unknown')}",
                            "startTime": record.timestamp,
                            "endTime": record.timestamp,
                            "input": tool.get("input"),
                            "output": tool.get("output"),
                            "level": "DEFAULT" if tool.get("ok", True) else "ERROR",
                        },
                        self.max_chars,
                    ),
                }
            )
        return {"batch": batch}

    def trace_chat(
        self,
        *,
        session_id: str,
        user_id: str,
        question: str,
        page_id: str | None,
        thinking_level: str,
        answer: str,
        events: list[dict] | None = None,
        model: str = "deepseek-flash",
        input_tokens: int = 0,
        output_tokens: int = 0,
        cache_read_tokens: int = 0,
        regenerate: bool = False,
    ) -> str | None:
        if not self.enabled:
            return None
        trace_id = str(uuid.uuid4())
        now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        tools = []
        reasoning = []
        for event in events or []:
            if event.get("event") == "tool_start":
                tools.append({"name": event.get("name"), "input": event.get("data"), "ok": True})
            elif event.get("event") == "tool_result":
                for tool in reversed(tools):
                    if tool["name"] == event.get("name"):
                        tool["ok"] = bool(event.get("ok"))
                        tool["output"] = event.get("data")
                        break
            elif event.get("event") == "thinking":
                reasoning.append(event.get("content", ""))
        cost = estimate_cost(input_tokens, output_tokens, cache_read_tokens, model)
        generation = {
            "id": str(uuid.uuid4()),
            "traceId": trace_id,
            "name": "deepseek-flash",
            "model": model,
            "startTime": now,
            "endTime": now,
            "input": sanitize_payload({"question": question, "pageId": page_id}, self.max_chars),
            "output": sanitize_text(answer, self.max_chars),
            "usage": {
                "input": input_tokens,
                "output": output_tokens,
                "cacheReadInputTokens": cache_read_tokens,
                "totalCost": cost,
            },
            "metadata": {
                "thinkingLevel": thinking_level,
                "reasoning": "".join(reasoning),
                "pricePerMillion": MODEL_PRICES_PER_MILLION[model],
            },
        }
        record = TraceRecord(
            trace_id=trace_id,
            timestamp=now,
            name="docmost-ai-chat-regenerate" if regenerate else "docmost-ai-chat",
            session_id=session_id,
            user_id=user_id,
            input={
                "question": question,
                "pageId": page_id,
                "thinkingLevel": thinking_level,
                "regenerate": regenerate,
            },
            output=answer,
            generation=generation,
            tools=tools,
        )
        try:
            self._post(
                "/api/public/ingestion",
                self.build_ingestion_batch(record, events or []),
            )
            with self._lock:
                self.last_error = None
            return trace_id
        except Exception as exc:
            with self._lock:
                self.status = "degraded"
                self.last_error = str(exc)
            return None
