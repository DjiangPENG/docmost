import json
import time

import jwt
from fastapi.testclient import TestClient

from app.agent.sse import parse_sse_events
from app.config import Settings
from app.main import create_app
from app.rag import DocumentIndex, PageDoc
from app.rate_limit import RateLimiter
from app.sessions import MemorySessionStore, SessionLockManager

SECRET = "test-secret-with-at-least-32-characters"


def make_token(sub="u1", workspace_id="w1", email="u1@example.com"):
    now = int(time.time())
    payload = {
        "sub": sub,
        "email": email,
        "workspaceId": workspace_id,
        "type": "access",
        "iss": "Docmost",
        "iat": now,
        "exp": now + 3600,
    }
    return jwt.encode(payload, SECRET, algorithm="HS256")


def make_app(**kwargs):
    index = DocumentIndex()
    index.rebuild(
        [
            PageDoc(
                id="p1",
                title="入职指南",
                content="第 1 天需要完成账号开通。\n\n## 账号\n请找管理员开通权限。",
                workspace_id="w1",
                space_id="s1",
                url="/s/s1/p/p1",
            )
        ]
    )
    store = kwargs.pop("session_store", None) or MemorySessionStore()
    settings = kwargs.pop("settings", None) or Settings(app_secret=SECRET, database_url="")
    app = create_app(
        settings=settings,
        role_resolver=lambda uid, wid: "owner" if uid == "admin" else "member",
        index=index,
        session_store=store,
        **kwargs,
    )
    return app, store, index


def auth_headers(sub="u1"):
    return {"Authorization": f"Bearer {make_token(sub=sub)}", "Cookie": f"authToken={make_token(sub=sub)}"}


def test_chat_no_result_and_llm_answer():
    captured = {}

    def llm(messages, tool_specs, thinking_level):
        captured["messages"] = messages
        captured["level"] = thinking_level
        return {"content": "根据入职指南，第 1 天需要完成账号开通。"}

    app, store, _ = make_app(llm=llm)
    client = TestClient(app)
    token = make_token()
    headers = {"Authorization": f"Bearer {token}"}

    resp = client.post("/ai/chat", json={"message": "随便问问完全不存在的问题"}, headers=headers)
    assert resp.status_code == 200
    events = parse_sse_events(resp.text)
    assert events[0][0] == "meta"
    assert events[-1][0] == "done"
    assert any("未在团队文档中找到" in data.get("delta", "") for _, data in events)

    resp = client.post("/ai/chat", json={"message": "第 1 天做什么", "thinking_level": "max"}, headers=headers)
    events = parse_sse_events(resp.text)
    assert events[-1][0] == "done"
    assert any("第 1 天需要完成账号开通" in data.get("delta", "") for _, data in events)
    assert captured["level"] == "max"
    assert "第 1 天需要完成账号开通" in captured["messages"][-1]["content"]

    messages = client.get(
        f"/ai/sessions/{events[0][1]['session_id']}/messages", headers=headers
    ).json()["messages"]
    assert messages[-1]["content"].startswith("根据入职指南")


def test_chat_page_context_and_unavailable_page():
    seen = []

    def llm(messages, tool_specs, thinking_level):
        seen.append(messages)
        return {"content": "回答"}

    app, _, _ = make_app(
        llm=llm,
        page_reader=lambda pid: {"content": "当前页专属内容"} if pid == "p1" else None,
    )
    client = TestClient(app)
    headers = {"Authorization": f"Bearer {make_token()}"}
    resp = client.post(
        "/ai/chat",
        json={"message": "当前页讲什么", "page_id": "p1"},
        headers=headers,
    )
    assert resp.status_code == 200
    assert any("当前页专属内容" in m["content"] for m in seen[-1])

    seen.clear()
    resp = client.post(
        "/ai/chat",
        json={"message": "当前页讲什么", "page_id": "missing"},
        headers=headers,
    )
    assert resp.status_code == 200
    events = parse_sse_events(resp.text)
    assert events[-1][0] == "done"
    assert any("未在团队文档中找到" in d.get("delta", "") for _, d in events)


def test_feedback_and_session_isolation():
    app, _, _ = make_app(llm=lambda m, t, l: {"content": "回答"})
    client = TestClient(app)
    headers = {"Authorization": f"Bearer {make_token()}"}
    session = client.post("/ai/sessions", json={"title": "会话"}, headers=headers).json()
    msg = client.post(
        "/ai/chat",
        json={"message": "第 1 天做什么", "session_id": session["id"]},
        headers=headers,
    )
    events = parse_sse_events(msg.text)
    message_id = events[-1][1]["message_id"]

    resp = client.post(
        f"/ai/sessions/{session['id']}/feedback",
        json={"message_id": message_id, "value": "up"},
        headers=headers,
    )
    assert resp.status_code == 200
    resp = client.post(
        f"/ai/sessions/{session['id']}/feedback",
        json={"message_id": message_id, "value": "down"},
        headers=headers,
    )
    assert resp.status_code == 200
    history = client.get(
        f"/ai/sessions/{session['id']}/messages", headers=headers
    ).json()["messages"]
    assistant = [item for item in history if item["role"] == "assistant"][-1]
    assert assistant["id"] == message_id
    assert assistant["feedback"] == "down"
    other = {"Authorization": f"Bearer {make_token(sub='u2')}"}
    assert client.get(f"/ai/sessions/{session['id']}/messages", headers=other).status_code == 403
    assert (
        client.post(
            f"/ai/sessions/{session['id']}/feedback",
            json={"message_id": message_id, "value": "up"},
            headers=other,
        ).status_code
        == 403
    )


def test_rate_limit_forgery_and_429():
    app, _, _ = make_app(
        llm=lambda m, t, l: {"content": "回答"},
        limiter=RateLimiter(limit=2, window=600),
    )
    client = TestClient(app)
    token = make_token()
    headers = {"Authorization": f"Bearer {token}"}
    me = client.get("/ai/me", headers=headers).json()
    signed = me["rate_limit_token"]
    good = {**headers, "x-ai-identity": signed}
    assert client.post("/ai/chat", json={"message": "第 1 天做什么"}, headers=good).status_code == 200
    assert client.post("/ai/chat", json={"message": "第 1 天做什么"}, headers=good).status_code == 200
    assert client.post("/ai/chat", json={"message": "第 1 天做什么"}, headers=good).status_code == 429
    forged = {**headers, "x-ai-identity": signed + "tampered"}
    assert client.post("/ai/chat", json={"message": "第 1 天做什么"}, headers=forged).status_code == 403


def test_concurrent_409_and_regenerate_write_rejected():
    app, store, _ = make_app(llm=lambda m, t, l: {"content": "回答"})
    client = TestClient(app)
    headers = {"Authorization": f"Bearer {make_token()}"}
    session = client.post("/ai/sessions", json={"title": "会话"}, headers=headers).json()

    lock: SessionLockManager = app.state.session_locks
    lock.acquire(session["id"])
    resp = client.post(
        "/ai/chat",
        json={"message": "问题", "session_id": session["id"]},
        headers=headers,
    )
    assert resp.status_code == 409
    lock.release(session["id"])

    store.add_message(session["id"], {"role": "user", "content": "创建页面"})
    store.add_message(
        session["id"],
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [{"id": "c1", "name": "create_page", "arguments": {}}],
        },
    )
    resp = client.post(
        "/ai/chat",
        json={"message": "创建页面", "session_id": session["id"], "regenerate": True},
        headers=headers,
    )
    assert resp.status_code == 400


def test_chat_requires_auth():
    app, _, _ = make_app(llm=lambda m, t, l: {"content": "回答"})
    client = TestClient(app)
    assert client.post("/ai/chat", json={"message": "x"}).status_code == 401
    assert client.post("/ai/sessions", json={}).status_code == 401


def test_admin_write_tool_uses_editing_proxy_and_user_denied():
    calls = []

    class FakeResponse:
        status_code = 200
        text = ""

        def json(self):
            return {"state": "applied", "result": {"page": {"id": "new-page"}}}

    def fake_post(url, headers=None, json=None, timeout=None):
        calls.append((url, headers, json))
        return FakeResponse()

    import app.main as main_module

    original = main_module.httpx.post
    main_module.httpx.post = fake_post
    try:
        def admin_llm(messages, tool_specs, thinking_level):
            if not any(m.get("role") == "tool" for m in messages):
                return {
                    "content": "",
                    "tool_calls": [
                        {
                            "id": "c1",
                            "name": "create_page",
                            "arguments": {
                                "space_id": "s1",
                                "title": "新文档",
                                "markdown": "正文",
                            },
                        }
                    ],
                }
            return {"content": "已创建"}

        settings = Settings(
            app_secret=SECRET,
            database_url="",
            editing_proxy_url="http://editing-proxy:3052",
            editing_proxy_token="internal-token",
        )
        app, _, _ = make_app(llm=admin_llm, settings=settings)
        client = TestClient(app)
        headers = {"Authorization": f"Bearer {make_token(sub='admin')}"}
        resp = client.post("/ai/chat", json={"message": "第 1 天做什么"}, headers=headers)
        assert resp.status_code == 200
        events = parse_sse_events(resp.text)
        assert events[-1][0] == "done"
        assert calls and calls[0][0] == "http://editing-proxy:3052/markdown/new"
        assert calls[0][1]["x-user-role"] == "admin"
        assert calls[0][2]["spaceId"] == "s1"

        def user_llm(messages, tool_specs, thinking_level):
            if not any(m.get("role") == "tool" for m in messages):
                return {
                    "content": "",
                    "tool_calls": [
                        {
                            "id": "c2",
                            "name": "create_page",
                            "arguments": {"space_id": "s1", "title": "x"},
                        }
                    ],
                }
            return {"content": "无权限"}

        calls.clear()
        app2, _, _ = make_app(llm=user_llm, settings=settings)
        client2 = TestClient(app2)
        headers2 = {"Authorization": f"Bearer {make_token(sub='u1')}"}
        resp = client2.post("/ai/chat", json={"message": "第 1 天做什么"}, headers=headers2)
        assert resp.status_code == 200
        assert not calls
    finally:
        main_module.httpx.post = original


def test_tool_specs_have_parameters_and_history_uses_openai_format():
    from app.agent.llm import prepare_history_messages

    registry = __import__("app.agent.tools", fromlist=["ToolRegistry"]).ToolRegistry("admin")
    specs = registry.specs()
    assert len(specs) == 10
    create = next(s for s in specs if s["function"]["name"] == "create_page")
    assert "space_id" in create["function"]["parameters"]["properties"]

    history = prepare_history_messages(
        [
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [{"id": "c1", "name": "read_page", "arguments": {"page_id": "p1"}}],
            }
        ]
    )
    call = history[0]["tool_calls"][0]
    assert call["type"] == "function"
    assert call["function"]["name"] == "read_page"
    assert "p1" in call["function"]["arguments"]


def test_search_docs_tool_returns_related_pages():
    from app.links import LinkGraph, LinkPage

    graph = LinkGraph()
    graph.rebuild(
        [
            LinkPage(
                id="p1",
                title="入职指南",
                slug_id="p1",
                workspace_id="w1",
                space_id="s1",
                space_slug="s1",
                content={
                    "type": "doc",
                    "content": [
                        {
                            "type": "paragraph",
                            "content": [
                                {
                                    "type": "mention",
                                    "attrs": {
                                        "entityType": "page",
                                        "entityId": "p2",
                                        "slugId": "p2",
                                    },
                                }
                            ],
                        }
                    ],
                },
            ),
            LinkPage(
                id="p2",
                title="权限申请",
                slug_id="p2",
                workspace_id="w1",
                space_id="s1",
                space_slug="s1",
            ),
        ]
    )
    seen = {}

    def llm(messages, tool_specs, thinking_level):
        tool_messages = [m for m in messages if m.get("role") == "tool"]
        if not tool_messages:
            return {
                "content": "",
                "tool_calls": [
                    {
                        "id": "c1",
                        "name": "search_docs",
                        "arguments": {"query": "第 1 天"},
                    }
                ],
            }
        seen["tool_content"] = tool_messages[-1]["content"]
        return {"content": "回答"}

    app, _, _ = make_app(llm=llm, link_graph=graph)
    client = TestClient(app)
    headers = {"Authorization": f"Bearer {make_token()}"}
    resp = client.post("/ai/chat", json={"message": "第 1 天做什么"}, headers=headers)
    assert resp.status_code == 200
    events = parse_sse_events(resp.text)
    assert events[-1][0] == "done"

    tool_payload = json.loads(seen["tool_content"])
    assert tool_payload["ok"] is True
    sources = tool_payload["result"]
    assert sources and sources[0]["page_id"] == "p1"
    related = sources[0]["related"]
    assert related[0]["page_id"] == "p2"
    assert related[0]["title"] == "权限申请"
    assert related[0]["url"] == "/s/s1/p/p2"
