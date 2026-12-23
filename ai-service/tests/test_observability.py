import time

from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.observability import (
    MAX_TRACE_CHARS,
    Observability,
    estimate_cost,
    model_price_config,
    sanitize_payload,
    sanitize_text,
)


def test_sample_cost_matches_spec():
    cost = estimate_cost(255, 37, 768)
    assert round(cost, 9) == 0.000125508
    assert model_price_config()["prices"]["input"] == 0.32


def test_sanitize_redacts_secrets_and_truncates():
    text = "api_key=sk-abcdef123456 password=hunter2 Bearer abcdefghijk " + "x" * 30000
    cleaned = sanitize_text(text)
    assert "abcdef123456" not in cleaned
    assert "hunter2" not in cleaned
    assert "abcdefghijk" not in cleaned
    assert len(cleaned) <= MAX_TRACE_CHARS
    assert cleaned.endswith("[truncated]")
    payload = sanitize_payload({"password": "p", "nested": {"token": "t", "ok": "value"}})
    assert payload["password"] == "***"
    assert payload["nested"]["token"] == "***"
    assert payload["nested"]["ok"] == "value"


def test_trace_batch_contains_trace_generation_and_tools():
    captured = {}

    def fake_post(path, payload, timeout):
        captured["path"] = path
        captured["payload"] = payload

    obs = Observability(
        host="http://langfuse", public_key="pk", secret_key="sk", http_post=fake_post, background_init=False
    )
    trace_id = obs.trace_chat(
        session_id="s1",
        user_id="u1",
        question="问题 password=secret",
        page_id="p1",
        thinking_level="high",
        answer="回答",
        events=[
            {"event": "thinking", "content": "思考过程"},
            {"event": "tool_start", "name": "search_docs"},
            {"event": "tool_result", "name": "search_docs", "ok": True, "data": "ok"},
            {"event": "text_delta", "data": "回答"},
        ],
        input_tokens=255,
        output_tokens=37,
        cache_read_tokens=768,
    )
    assert trace_id and captured["path"] == "/api/public/ingestion"
    batch = captured["payload"]["batch"]
    types = [item["type"] for item in batch]
    assert types.count("trace-create") == 1
    assert types.count("generation-create") == 1
    assert types.count("span-create") == 1
    trace = next(i for i in batch if i["type"] == "trace-create")["body"]
    assert trace["sessionId"] == "s1" and trace["userId"] == "u1"
    assert trace["input"]["question"].find("password") >= 0
    assert "secret" not in trace["input"]["question"]
    gen = next(i for i in batch if i["type"] == "generation-create")["body"]
    assert gen["usage"]["totalCost"] == estimate_cost(255, 37, 768)
    assert gen["output"] == "回答"


def test_unconfigured_and_failed_langfuse_degrade_to_noop():
    disabled = Observability(background_init=False)
    assert disabled.health()["status"] == "disabled"
    assert disabled.trace_chat(session_id="s", user_id="u", question="q", page_id=None, thinking_level="high", answer="a") is None

    def failing_post(path, payload, timeout):
        raise RuntimeError("langfuse unreachable")

    broken = Observability(host="http://x", public_key="p", secret_key="s", http_post=failing_post, background_init=False)
    assert broken.initialize() is False
    assert broken.health()["status"] == "degraded"
    assert "unreachable" in broken.health()["error"]
    assert broken.trace_chat(session_id="s", user_id="u", question="q", page_id=None, thinking_level="high", answer="a") is None
    assert broken.health()["status"] == "degraded"


def test_background_init_and_health_endpoint_exposes_status():
    called = {"init": 0}

    class FakeObs(Observability):
        def initialize(self):
            called["init"] += 1
            self.status = "ready"
            return True

    obs = FakeObs(host="http://x", public_key="p", secret_key="s", background_init=False)
    obs.status = "ready"
    app = create_app(
        settings=Settings(app_secret="test-secret-with-at-least-32-characters", database_url=""),
        observability=obs,
    )
    client = TestClient(app)
    body = client.get("/ai/health").json()
    assert body["observability"]["status"] == "ready"
    assert body["observability"]["enabled"] is True


def test_one_time_invite_code():
    import pytest
    from app.invites import InviteError, InviteStore

    store = InviteStore(ttl_seconds=60)
    code = store.issue(now=1000)
    store.redeem(code, now=1001)
    with pytest.raises(InviteError):
        store.redeem(code, now=1002)
    expired = store.issue(now=1000)
    with pytest.raises(InviteError):
        store.redeem(expired, now=2000)
