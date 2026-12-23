import pytest

from app.context import resolve_page_context
from app.rate_limit import IdentitySigner, InvalidIdentityError, RateLimiter
from app.sandbox import CodeSandbox, SandboxUnavailable
from app.sessions import (
    MemorySessionStore,
    SessionAccessError,
    SessionConflictError,
    SessionLockManager,
    prune_messages,
    round_contains_write,
)


def _tool_turn(turn: int):
    return [
        {"role": "user", "content": f"q{turn}"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [{"id": f"c{turn}", "name": "search_docs", "arguments": {}}],
        },
        {"role": "tool", "tool_call_id": f"c{turn}", "name": "search_docs", "content": "{}"},
        {"role": "assistant", "content": f"a{turn}"},
    ]


def test_prune_keeps_last_20_turns_without_splitting_tool_pairs():
    messages = []
    for i in range(25):
        messages.extend(_tool_turn(i))
    pruned = prune_messages(messages, max_turns=20)
    assert len(pruned) == 20 * 4
    assert pruned[0] == {"role": "user", "content": "q5"}
    assert pruned[1]["role"] == "assistant"
    assert pruned[1]["tool_calls"]
    assert pruned[2]["role"] == "tool"


def test_write_round_regenerate_detection():
    read_messages = [
        {"role": "user", "content": "q"},
        {"role": "assistant", "tool_calls": [{"name": "search_docs"}]},
        {"role": "tool", "content": "{}"},
    ]
    assert round_contains_write(read_messages) is False
    write_messages = [
        {"role": "user", "content": "q"},
        {"role": "assistant", "tool_calls": [{"name": "append_page"}]},
    ]
    assert round_contains_write(write_messages) is True


def test_session_store_isolation_and_feedback():
    store = MemorySessionStore()
    s1 = store.create_session("u1", "w1", "会话一")
    s2 = store.create_session("u2", "w1", "会话二")
    msg = store.add_message(s1.id, {"role": "user", "content": "hello"})
    assert store.get_messages(s1.id, "u1")[0]["content"] == "hello"
    with pytest.raises(SessionAccessError):
        store.get_messages(s1.id, "u2")
    assert [s.id for s in store.list_sessions("u1")] == [s1.id]
    store.set_feedback("u1", msg.id, "up")
    assert store.get_feedback("u1", msg.id) == "up"
    store.set_feedback("u1", msg.id, "down")
    assert store.get_feedback("u1", msg.id) == "down"
    assert store.get_feedback("u2", msg.id) is None
    assert isinstance(s2.id, str)


def test_session_cleanup_expired():
    store = MemorySessionStore()
    s = store.create_session("u1", "w1")
    old = store.add_message(s.id, {"role": "user", "content": "old"})
    old.created_at -= 100 * 86400
    new = store.add_message(s.id, {"role": "user", "content": "new"})
    removed = store.cleanup_expired(days=90)
    assert removed == 1
    assert [m.content for m in store.messages[s.id]] == ["new"]


def test_session_lock_409():
    lock = SessionLockManager()
    lock.acquire("s1")
    with pytest.raises(SessionConflictError):
        lock.acquire("s1")
    lock.release("s1")
    lock.acquire("s1")


def test_signed_identity_and_rate_limit():
    signer = IdentitySigner("secret")
    token = signer.sign("u1")
    assert signer.verify(token) == "u1"
    with pytest.raises(InvalidIdentityError):
        signer.verify("u2." + token.rsplit(".", 1)[1])

    limiter = RateLimiter(limit=20, window=600)
    for i in range(20):
        assert limiter.allow("u1", now=1000.0 + i)
    assert limiter.allow("u1", now=1021.0) is False
    assert limiter.allow("u1", now=1601.0) is True
    for i in range(300):
        assert limiter.allow("ip:1.2.3.4", is_ip=True, now=1000.0 + i * 0.01)
    assert limiter.allow("ip:1.2.3.4", is_ip=True, now=1001.0) is False


def test_sandbox_probe_failure_rejects():
    sandbox = CodeSandbox(network_probe=lambda: False)
    with pytest.raises(SandboxUnavailable):
        sandbox.run("print(1)")


def test_sandbox_runs_with_limits_when_isolation_available():
    sandbox = CodeSandbox(
        cpu_seconds=1,
        memory_mb=128,
        network_probe=lambda: True,
        command_prefix=[],
    )
    result = sandbox.run("print('ok')")
    assert result.ok is True
    assert result.stdout.strip() == "ok"


def test_page_context_rules():
    pages = {"p1": {"content": "页面内容"}}
    assert resolve_page_context("p1", {"id": "u1"}, lambda pid: pages.get(pid)) == "页面内容"
    assert resolve_page_context("p2", {"id": "u1"}, lambda pid: pages.get(pid)) is None
    assert (
        resolve_page_context(
            "p1",
            {"id": "u1"},
            lambda pid: pages.get(pid),
            permission_checker=lambda pid, user: False,
        )
        is None
    )
    assert resolve_page_context(None, {"id": "u1"}, lambda pid: pages.get(pid)) is None
