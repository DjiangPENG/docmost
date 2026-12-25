import base64
import time

import pytest

from app.docmost import DocmostError, PermissionDeniedError
from app.server import TokenAuthMiddleware, create_mcp_server, _current_token
from app.tokens import (
    McpConfigError,
    PERSONAL,
    SERVICE,
    TEAM_READONLY,
    TokenStore,
    issue_login_token,
)
from app.tools_impl import McpTools, READ_TOOL_NAMES, WRITE_TOOL_NAMES


class FakeDocmost:
    def __init__(self):
        self.pages = {"p1": {"id": "p1", "content": "原文段落一\n\n原文段落二"}}
        self.calls = []
        self.uploads = []
        self.login_count = 0
        self.deny_write = False

    def login(self, email, password):
        self.login_count += 1
        return f"session-{self.login_count}", {"email": email}

    def get_identity(self, session_token=""):
        return {"id": "u1", "email": "u1@example.com", "session": session_token}

    def list_spaces(self, session_token=""):
        return [{"id": "s1", "name": "空间"}]

    def list_pages(self, space_id="", session_token=""):
        return [{"id": "p1", "title": "页面"}]

    def read_page(self, page_id, session_token="", format="markdown"):
        if page_id not in self.pages:
            raise DocmostError("not found", 404)
        return self.pages[page_id]

    def search_pages(self, query, session_token=""):
        return [{"id": "p1", "title": query}]

    def get_page_links(self, page_id, session_token=""):
        if page_id not in self.pages:
            raise DocmostError("not found", 404)
        return {
            "page_id": page_id,
            "title": "页面",
            "incoming": [
                {
                    "page_id": "p0",
                    "title": "上级",
                    "slug_id": "parent",
                    "url": "/s/general/p/parent",
                    "kind": "hierarchy",
                }
            ],
            "outgoing": [],
        }

    def _guard_write(self):
        if self.deny_write:
            raise PermissionDeniedError("no edit permission", 403)

    def create_page(self, space_id, title, content, session_token="", parent_page_id=""):
        self._guard_write()
        self.pages["p2"] = {"id": "p2", "content": content}
        return self.pages["p2"]

    def update_page(self, page_id, content, session_token="", title=None, operation="replace"):
        self._guard_write()
        self.pages.setdefault(page_id, {"id": page_id})["content"] = content
        return self.pages[page_id]

    def append_page(self, page_id, content, session_token=""):
        self._guard_write()
        page = self.pages.setdefault(page_id, {"id": page_id, "content": ""})
        page["content"] = (page.get("content") or "") + "\n\n" + content
        return page

    def upload_attachment(self, filename, data, session_token="", page_id="", attachment_type=""):
        self._guard_write()
        self.uploads.append((filename, data))
        return {"id": f"att{len(self.uploads)}", "url": f"/api/files/att{len(self.uploads)}"}


def make_store(tmp_path):
    return TokenStore(tmp_path / "tokens.json", secret="token-secret-123")


def test_service_token_required_and_token_layers(tmp_path):
    store = make_store(tmp_path)
    with pytest.raises(McpConfigError):
        store.ensure_service_token("")
    service, raw_service = store.add_token("service", SERVICE)
    assert store.authenticate(raw_service).kind == SERVICE

    team, raw_team = store.add_token("team", TEAM_READONLY, now=1000)
    rec = store.authenticate(raw_team, now=1000)
    assert rec.kind == TEAM_READONLY and not rec.revoked
    assert abs(rec.expires_at - (1000 + 180 * 86400)) < 1
    assert store.authenticate(raw_team, now=1000 + 181 * 86400) is None

    personal, raw_personal = issue_login_token(
        store, "a@example.com", "pw", "u1", "admin", now=1000
    )
    rec = store.authenticate(raw_personal, now=1000 + 20 * 86400)
    assert rec.expires_at == pytest.approx(1000 + 50 * 86400)
    assert store.credentials(rec) == {"email": "a@example.com", "password": "pw"}
    # token secrets are hashed in storage, never stored in plaintext
    raw_file = (tmp_path / "tokens.json").read_text()
    assert raw_personal not in raw_file
    assert raw_team not in raw_file


def test_token_revocation_and_cli_list_does_not_leak(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("MCP_TOKEN_FILE", str(tmp_path / "tokens.json"))
    monkeypatch.setenv("MCP_TOKEN_SECRET", "")
    store = make_store(tmp_path)
    team, raw_team = store.add_token("team-batch", TEAM_READONLY)
    from app.token_cli import main

    assert main(["list"]) == 0
    out = capsys.readouterr().out
    assert "team-batch" in out and team.token_id in out
    assert raw_team not in out
    assert main(["revoke", team.token_id]) == 0
    restarted = TokenStore(tmp_path / "tokens.json", secret="")
    assert restarted.authenticate(raw_team) is None
    # revoking service token prevents startup
    monkeypatch.setenv("MCP_SERVICE_TOKEN", "svc-secret")
    svc_store = TokenStore(tmp_path / "tokens.json", secret="")
    svc_store.ensure_service_token("svc-secret")
    svc_store.revoke(svc_store.authenticate("svc-secret").token_id)
    with pytest.raises(McpConfigError):
        TokenStore(tmp_path / "tokens.json", secret="").ensure_service_token("svc-secret")


def test_twelve_tools_registered(tmp_path):
    store = make_store(tmp_path)
    server = create_mcp_server(store, McpTools(store, FakeDocmost()))
    tools = server._tool_manager.list_tools()
    names = {t.name for t in tools}
    assert len(names) == 12
    assert len(READ_TOOL_NAMES) == 6
    assert "get_page_links" in names
    assert set(READ_TOOL_NAMES).issubset(names)
    assert set(WRITE_TOOL_NAMES).issubset(names)


def test_read_tools_with_service_token_and_write_denied(tmp_path):
    store = make_store(tmp_path)
    docmost = FakeDocmost()
    tools = McpTools(store, docmost)
    _, raw_service = store.add_token("service", SERVICE)
    record = store.authenticate(raw_service)
    assert tools.list_spaces(record) == [{"id": "s1", "name": "空间"}]
    assert tools.read_page(record, "p1")["content"].startswith("原文")
    links = tools.get_page_links(record, "p1")
    assert links["page_id"] == "p1"
    assert links["incoming"][0]["kind"] == "hierarchy"
    with pytest.raises(PermissionError) as exc:
        tools.create_page(record, "标题", "s1", "内容")
    assert exc.value.status_code == 401
    assert "/signup" in str(exc.value)
    assert "p2" not in docmost.pages

    _, raw_team = store.add_token("team", TEAM_READONLY)
    team_record = store.authenticate(raw_team)
    assert tools.get_page_links(team_record, "p1")["page_id"] == "p1"
    with pytest.raises(PermissionError) as exc:
        tools.append_to_page(team_record, "p1", "新增")
    assert exc.value.status_code == 401


def test_personal_user_denied_and_admin_allowed_with_platform_check(tmp_path):
    store = make_store(tmp_path)
    docmost = FakeDocmost()
    tools = McpTools(store, docmost)
    _, raw_user = issue_login_token(store, "u@example.com", "pw", "u2", "user")
    user_record = store.authenticate(raw_user)
    with pytest.raises(PermissionError) as exc:
        tools.update_page(user_record, "p1", "x")
    assert exc.value.status_code == 403
    assert "无权限" in str(exc.value)

    _, raw_admin = issue_login_token(store, "a@example.com", "pw", "u1", "admin")
    admin = store.authenticate(raw_admin)
    created = tools.create_page(admin, "新页", "s1", "正文")
    assert created["id"] == "p2"
    assert docmost.login_count >= 1
    # session token reused
    before = docmost.login_count
    tools.update_page(admin, "p2", "新正文")
    assert docmost.login_count == before

    docmost.deny_write = True
    with pytest.raises(PermissionDeniedError):
        tools.update_page(admin, "p2", "无权")


def test_rewrite_unique_multi_missing_and_attachment_and_diagram(tmp_path):
    store = make_store(tmp_path)
    docmost = FakeDocmost()
    class FakeDiagram:
        def generate(self, title, source, diagram_type):
            return {"svg": "<svg>图</svg>", "filename": "d.svg"}
    tools = McpTools(store, docmost, diagram_service=FakeDiagram())
    _, raw_admin = issue_login_token(store, "a@example.com", "pw", "u1", "admin")
    admin = store.authenticate(raw_admin)

    tools.rewrite_page_section(admin, "p1", "原文段落一", "改写段一")
    assert "改写段一" in docmost.pages["p1"]["content"]

    docmost.pages["p1"]["content"] = "重复\n\n重复"
    with pytest.raises(ValueError, match="命中 2 处"):
        tools.rewrite_page_section(admin, "p1", "重复", "唯一")
    with pytest.raises(ValueError, match="未找到"):
        tools.rewrite_page_section(admin, "p1", "不存在", "x")
    assert docmost.pages["p1"]["content"] == "重复\n\n重复"

    small = base64.b64encode(b"hello").decode()
    result = tools.upload_attachment(admin, "a.txt", small)
    assert result["id"] == "att1"
    large = base64.b64encode(b"x" * (15 * 1024 * 1024 + 1)).decode()
    with pytest.raises(ValueError, match="15MB"):
        tools.upload_attachment(admin, "big.bin", large)

    docmost.pages["p1"]["content"] = "第一块\n\n锚点块\n\n第三块"
    diag = tools.generate_diagram(
        admin,
        "架构图",
        "<mxfile/>",
        diagram_type="xml",
        page_id="p1",
        anchor_text="锚点块",
        position="after",
    )
    assert diag["inserted"] is True
    blocks = docmost.pages["p1"]["content"].split("\n\n")
    assert "data-type=\"drawio\"" in blocks[2]
    assert "锚点块" in blocks[1]
    with pytest.raises(ValueError, match="不能同时指定"):
        tools.generate_diagram(admin, "t", "x", page_id="p1", anchor_text="锚点块", index=0)
    docmost.pages["p1"]["content"] = "锚点\n\n另一个锚点"
    with pytest.raises(ValueError, match="匹配到 2"):
        tools.generate_diagram(admin, "t", "x", page_id="p1", anchor_text="锚点")
    with pytest.raises(ValueError, match="越界"):
        tools.generate_diagram(admin, "t", "x", page_id="p1", index=99)


def test_middleware_auth(tmp_path):
    import asyncio

    store = make_store(tmp_path)
    _, raw = store.add_token("service", SERVICE)
    called = {"app": 0}

    async def inner(scope, receive, send):
        called["app"] += 1
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})

    middleware = TokenAuthMiddleware(inner, store)
    sent = []

    async def send(message):
        sent.append(message)

    async def receive():
        return {"type": "http.request"}

    def scope(headers):
        return {"type": "http", "path": "/mcp", "headers": headers}

    asyncio.run(middleware(scope([]), receive, send))
    assert sent[0]["status"] == 401 and called["app"] == 0

    sent.clear()
    asyncio.run(
        middleware(
            scope([(b"authorization", f"Bearer {raw}".encode())]),
            receive,
            send,
        )
    )
    assert sent[0]["status"] == 200 and called["app"] == 1


def test_signup_issues_personal_token_and_role(tmp_path):
    from fastapi.testclient import TestClient
    from app.server import create_signup_app

    store = make_store(tmp_path)
    docmost = FakeDocmost()
    docmost.login = lambda email, password: ("sess-signup", {"id": "u9", "email": email, "role": "admin" if email.startswith("admin") else "member"})
    client = TestClient(create_signup_app(store, docmost))
    assert client.get("/signup").status_code == 200
    resp = client.post("/signup", data={"email": "admin@example.com", "password": "pw"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["role"] == "admin" and body["expires_in_days"] == 30
    record = store.authenticate(body["token"])
    assert record.kind == PERSONAL and record.role == "admin"
    assert store.session_token(record) == "sess-signup"
    resp = client.post("/signup", json={"email": "u@example.com", "password": "pw"})
    assert resp.json()["role"] == "user"
    assert client.post("/signup", data={"email": "", "password": ""}).status_code == 400


def test_drawio_compression_ascii_and_chinese_roundtrip():
    from app.diagram import (
        compress_drawio_xml,
        decompress_drawio_xml,
        embed_compressed_xml,
        mermaid_to_mxfile,
    )

    xml = '<mxfile><diagram name="架构"><mxGraphModel><root><mxCell id="1" value="中文节点 ✅"/></root></mxGraphModel></diagram></mxfile>'
    encoded = compress_drawio_xml(xml)
    assert encoded.isascii()
    assert decompress_drawio_xml(encoded) == xml
    svg = '<svg xmlns="http://www.w3.org/2000/svg"><text>中文</text></svg>'
    embedded = embed_compressed_xml(svg, xml, "xml")
    import re
    content = re.search(r'content="([^"]+)"', embedded).group(1)
    assert content.isascii()
    assert "中文节点" in decompress_drawio_xml(content)

    mermaid_svg = embed_compressed_xml(svg, "flowchart TD\nA[开始] --> B{判断}\nB -->|是| C[结束]", "mermaid")
    content = re.search(r'content="([^"]+)"', mermaid_svg).group(1)
    decoded = decompress_drawio_xml(content)
    assert "开始" in decoded and "判断" in decoded and 'edge="1"' in decoded
    mxfile = mermaid_to_mxfile("graph TD\nA --> B")
    assert "<mxfile" in mxfile and 'value="A"' in mxfile


def test_docmost_invitation_client_methods(monkeypatch):
    from app.docmost import DocmostClient

    calls = []

    class FakeResponse:
        def __init__(self, payload, status_code=200):
            self._payload = payload
            self.status_code = status_code

        def json(self):
            return self._payload

    responses = [
        {"data": {"items": [{"id": "u1", "email": "Other@example.com"}, {"id": "u2", "email": "New@Example.com"}]}},
        {"data": {}},
        {"data": {"items": [{"id": "inv1", "email": "NEW@example.com"}]}},
        {"data": {"inviteLink": "http://localhost:3020/invites/inv1?token=tok123"}},
        {"data": {"requiresLogin": False}},
        {"data": {}},
    ]

    def fake_post(url, headers=None, json=None, timeout=None, **kwargs):
        calls.append({"url": url, "headers": headers or {}, "json": json})
        return FakeResponse(responses.pop(0))

    monkeypatch.setattr("app.docmost.httpx.post", fake_post)
    client = DocmostClient(base_url="http://docmost:3000")
    session = "admin-session"

    member = client.find_member_by_email("new@example.com", session_token=session)
    assert member == {"id": "u2", "email": "New@Example.com"}
    assert calls[-1]["url"] == "http://docmost:3000/api/workspace/members"
    assert calls[-1]["json"] == {"query": "new@example.com", "limit": 20}
    assert calls[-1]["headers"]["Authorization"] == f"Bearer {session}"

    client.invite_user("new@example.com", session_token=session)
    assert calls[-1]["url"] == "http://docmost:3000/api/workspace/invites/create"
    assert calls[-1]["json"] == {
        "emails": ["new@example.com"],
        "role": "member",
        "groupIds": [],
    }

    invitation = client.find_invitation_by_email("new@example.com", session_token=session)
    assert invitation == {"id": "inv1", "email": "NEW@example.com"}
    assert calls[-1]["url"] == "http://docmost:3000/api/workspace/invites"
    assert calls[-1]["json"] == {"query": "new@example.com", "limit": 20}

    link = client.get_invite_link("inv1", session_token=session)
    assert link["inviteLink"].endswith("?token=tok123")
    assert calls[-1]["url"] == "http://docmost:3000/api/workspace/invites/link"
    assert calls[-1]["json"] == {"invitationId": "inv1"}

    client.accept_invitation("inv1", "新用户", "password123", "tok123")
    assert calls[-1]["url"] == "http://docmost:3000/api/workspace/invites/accept"
    assert calls[-1]["json"] == {
        "invitationId": "inv1",
        "name": "新用户",
        "password": "password123",
        "token": "tok123",
    }
    assert "Authorization" not in calls[-1]["headers"]

    client.revoke_invitation("inv1", session_token=session)
    assert calls[-1]["url"] == "http://docmost:3000/api/workspace/invites/revoke"
    assert calls[-1]["json"] == {"invitationId": "inv1"}


def _pm_doc(*nodes):
    return {"type": "doc", "content": [{"type": "paragraph", "content": list(nodes)}]}


def _pm_mention(entity_id, slug_id):
    return {
        "type": "mention",
        "attrs": {
            "entityType": "page",
            "entityId": entity_id,
            "slugId": slug_id,
        },
    }


def _pm_link(text, href):
    return {
        "type": "text",
        "text": text,
        "marks": [{"type": "link", "attrs": {"href": href}}],
    }


def test_docmost_get_page_links_classifies_links_and_hierarchy(monkeypatch):
    from app.docmost import DocmostClient

    calls = []

    class FakeResponse:
        def __init__(self, payload, status_code=200):
            self._payload = payload
            self.status_code = status_code

        def json(self):
            return self._payload

    pages = {
        "p1": {
            "id": "p1",
            "title": "入职指南",
            "slugId": "guide",
            "spaceId": "s1",
            "parentPageId": "p0",
            "space": {"id": "s1", "slug": "general", "name": "综合"},
            "content": _pm_doc(
                _pm_mention("p2", "approval"),
                _pm_link("运行手册", "/s/general/p/runbook-ops"),
                _pm_link("外部文档", "https://example.com/x"),
            ),
        },
        "p0": {
            "id": "p0",
            "title": "总览",
            "slugId": "home",
            "spaceId": "s1",
            "space": {"id": "s1", "slug": "general"},
            "content": _pm_doc(),
        },
        "p2": {
            "id": "p2",
            "title": "权限申请",
            "slugId": "approval",
            "spaceId": "s1",
            "content": _pm_doc(_pm_mention("p1", "guide")),
        },
        "p3": {
            "id": "p3",
            "title": "运行手册",
            "slugId": "ops",
            "spaceId": "s1",
            "content": _pm_doc(_pm_link("入职指南", "/s/general/p/guide")),
        },
    }
    incoming_items = [
        {
            "id": "p2",
            "slugId": "approval",
            "title": "权限申请",
            "spaceId": "s1",
            "space": {"slug": "general"},
        },
        {
            "id": "p3",
            "slugId": "ops",
            "title": "运行手册",
            "spaceId": "s1",
            "space": {"slug": "general"},
        },
        {
            "id": "p4",
            "slugId": "gone",
            "title": "已归档",
            "spaceId": "s1",
            "space": {"slug": "general"},
        },
    ]
    outgoing_items = [
        {
            "id": "p2",
            "slugId": "approval",
            "title": "权限申请",
            "spaceId": "s1",
            "space": {"slug": "general"},
        },
        {
            "id": "p3",
            "slugId": "ops",
            "title": "运行手册",
            "spaceId": "s1",
            "space": {"slug": "general"},
        },
        {
            "id": "p5",
            "slugId": "other",
            "title": "其他页面",
            "spaceId": "s1",
            "space": {"slug": "general"},
        },
    ]

    def fake_post(url, headers=None, json=None, timeout=None, **kwargs):
        calls.append({"url": url, "headers": headers or {}, "json": json})
        path = url.replace("http://docmost:3000", "")
        if path == "/api/pages/info":
            page_id = (json or {}).get("pageId")
            if page_id in pages:
                return FakeResponse({"data": pages[page_id]})
            if page_id == "p4":
                return FakeResponse({}, 500)
            return FakeResponse({}, 404)
        if path == "/api/pages/backlinks":
            direction = (json or {}).get("direction")
            items = incoming_items if direction == "incoming" else outgoing_items
            return FakeResponse({"data": {"items": items}})
        if path == "/api/pages/sidebar-pages":
            return FakeResponse(
                {
                    "data": {
                        "items": [
                            {
                                "id": "c1",
                                "title": "子页面",
                                "slugId": "child",
                                "parentPageId": "p1",
                                "spaceId": "s1",
                                "space": {"slug": "general"},
                            }
                        ]
                    }
                }
            )
        raise AssertionError(f"unexpected url {url}")

    monkeypatch.setattr("app.docmost.httpx.post", fake_post)
    client = DocmostClient(base_url="http://docmost:3000")
    result = client.get_page_links("p1", session_token="session-1")

    assert result["page_id"] == "p1"
    assert result["title"] == "入职指南"
    incoming = {item["page_id"]: item for item in result["incoming"]}
    assert incoming["p0"]["kind"] == "hierarchy"
    assert incoming["p0"]["url"] == "/s/general/p/home"
    assert incoming["p2"]["kind"] == "mention"
    assert incoming["p2"]["title"] == "权限申请"
    assert incoming["p2"]["slug_id"] == "approval"
    assert incoming["p2"]["url"] == "/s/general/p/approval"
    assert incoming["p3"]["kind"] == "link_internal"
    assert incoming["p4"]["kind"] == "unknown"
    assert [item["page_id"] for item in result["incoming"]] == [
        "p0",
        "p2",
        "p3",
        "p4",
    ]

    outgoing = result["outgoing"]
    by_id = {item["page_id"]: item for item in outgoing if item["page_id"]}
    assert by_id["c1"]["kind"] == "hierarchy"
    assert by_id["p2"]["kind"] == "mention"
    assert by_id["p3"]["kind"] == "link_internal"
    assert by_id["p5"]["kind"] == "unknown"
    plain = [item for item in outgoing if item["kind"] == "link_plain"]
    assert plain == [
        {
            "page_id": "",
            "title": "外部文档",
            "slug_id": "",
            "url": "https://example.com/x",
            "kind": "link_plain",
        }
    ]
    assert [item["kind"] for item in outgoing] == [
        "hierarchy",
        "mention",
        "link_internal",
        "unknown",
        "link_plain",
    ]
    assert all(call["headers"].get("Authorization") == "Bearer session-1" for call in calls)
    assert all(call["url"].startswith("http://docmost:3000/api/") for call in calls)
    assert not any(
        call["url"].endswith(("/create", "/update", "/delete")) for call in calls
    )
    target_call = next(
        call
        for call in calls
        if call["url"].endswith("/api/pages/info")
        and call["json"].get("pageId") == "p1"
    )
    assert target_call["json"]["format"] == "json"


def test_docmost_get_page_links_errors_and_degraded(monkeypatch):
    from app.docmost import DocmostClient

    class FakeResponse:
        def __init__(self, payload=None, status_code=200):
            self._payload = payload
            self.status_code = status_code

        def json(self):
            return self._payload

    client = DocmostClient(base_url="http://docmost:3000")
    with pytest.raises(ValueError, match="page_id"):
        client.get_page_links("")

    monkeypatch.setattr(
        "app.docmost.httpx.post",
        lambda *args, **kwargs: FakeResponse({}, 404),
    )
    with pytest.raises(DocmostError) as exc:
        client.get_page_links("missing", session_token="session-1")
    assert exc.value.status_code == 404
    assert "页面" not in str(exc.value) or "Page" in str(exc.value)

    monkeypatch.setattr(
        "app.docmost.httpx.post",
        lambda *args, **kwargs: FakeResponse({}, 403),
    )
    with pytest.raises(PermissionDeniedError) as exc:
        client.get_page_links("secret", session_token="session-1")
    assert exc.value.status_code == 403

    pages = {
        "p1": {
            "id": "p1",
            "title": "目标",
            "slugId": "target",
            "spaceId": "s1",
            "parentPageId": "p9",
            "space": {"slug": "general"},
            "content": {"type": "doc", "content": []},
        },
    }

    def degraded_post(url, headers=None, json=None, timeout=None, **kwargs):
        path = url.replace("http://docmost:3000", "")
        if path == "/api/pages/info":
            page_id = (json or {}).get("pageId")
            if page_id in pages:
                return FakeResponse({"data": pages[page_id]})
            return FakeResponse({}, 403)
        if path == "/api/pages/backlinks":
            if (json or {}).get("direction") == "incoming":
                return FakeResponse(
                    {
                        "data": {
                            "items": [
                                {
                                    "id": "p4",
                                    "slugId": "gone",
                                    "title": "隐藏来源",
                                    "spaceId": "s1",
                                }
                            ]
                        }
                    }
                )
            return FakeResponse({"data": {"items": []}})
        if path == "/api/pages/sidebar-pages":
            return FakeResponse({}, 500)
        raise AssertionError(f"unexpected url {url}")

    monkeypatch.setattr("app.docmost.httpx.post", degraded_post)
    result = client.get_page_links("p1", session_token="session-1")
    assert result["incoming"] == [
        {
            "page_id": "p4",
            "title": "隐藏来源",
            "slug_id": "gone",
            "url": "/s/general/p/gone",
            "kind": "unknown",
        }
    ]
    assert result["outgoing"] == []


def test_plugin_docs_match_twelve_tool_list():
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    docs = {
        "skill": root
        / "plugins"
        / "docmost-ai"
        / "skills"
        / "docmost-ai"
        / "SKILL.md",
        "plugin_readme": root / "plugins" / "docmost-ai" / "README.md",
        "service_readme": root / "mcp-service" / "README.md",
    }
    for name, path in docs.items():
        text = path.read_text(encoding="utf-8")
        assert "12" in text, name
        for tool_name in (*READ_TOOL_NAMES, *WRITE_TOOL_NAMES):
            assert tool_name in text, f"{name} missing {tool_name}"
        assert "get_page_links" in text


def test_registration_config_and_code_verification():
    from app.registration import (
        RegistrationError,
        get_registration_config,
        verify_registration_code,
    )

    assert get_registration_config({}) == {"enabled": False, "requiresCode": False}
    assert get_registration_config(
        {"REGISTRATION_ENABLED": "true", "REGISTRATION_CODE": "join-123"}
    ) == {"enabled": True, "requiresCode": True}
    assert get_registration_config({"REGISTRATION_ENABLED": "0"})["enabled"] is False
    assert get_registration_config({"REGISTRATION_ENABLED": "ON"})["enabled"] is True

    verify_registration_code("", {})
    verify_registration_code("join-123", {"REGISTRATION_CODE": "join-123"})
    with pytest.raises(RegistrationError) as exc:
        verify_registration_code("wrong", {"REGISTRATION_CODE": "join-123"})
    assert exc.value.status_code == 403 and exc.value.code == "invalid_code"
    with pytest.raises(RegistrationError):
        verify_registration_code("", {"REGISTRATION_CODE": "join-123"})


def test_registration_payload_validation():
    from app.registration import RegistrationError, validate_registration_payload

    normalized = validate_registration_payload(
        {
            "name": "  张三  ",
            "email": "  User@Example.COM ",
            "password": "密码密码密码12",
            "confirmPassword": "密码密码密码12",
        }
    )
    assert normalized == {
        "name": "张三",
        "email": "user@example.com",
        "password": "密码密码密码12",
    }

    bad_cases = [
        ({"name": "张", "email": "u@example.com", "password": "password1", "confirmPassword": "password1"}, "name"),
        ({"name": "see https://x.test", "email": "u@example.com", "password": "password1", "confirmPassword": "password1"}, "name"),
        ({"name": "foo.com", "email": "u@example.com", "password": "password1", "confirmPassword": "password1"}, "name"),
        ({"name": "张三", "email": "bad-email", "password": "password1", "confirmPassword": "password1"}, "email"),
        ({"name": "张三", "email": "u@example.com", "password": "short", "confirmPassword": "short"}, "password"),
        ({"name": "张三", "email": "u@example.com", "password": "x" * 71, "confirmPassword": "x" * 71}, "password"),
        ({"name": "张三", "email": "u@example.com", "password": "password1", "confirmPassword": "password2"}, "confirmPassword"),
        ({"name": "张三", "email": "u@example.com", "password": "password1"}, "confirmPassword"),
    ]
    for payload, field in bad_cases:
        with pytest.raises(RegistrationError) as exc:
            validate_registration_payload(payload)
        assert exc.value.status_code == 400
        assert exc.value.code == "validation_failed"
        assert exc.value.field == field


class FakeRegistrationDocmost:
    def __init__(self):
        self.members = set()
        self.invitations = {}
        self.calls = []
        self.login_count = 0
        self.accept_error = None
        self.expire_once = False
        self._next_invite = 0

    def login(self, email, password):
        self.login_count += 1
        return f"session-{self.login_count}", {"email": email, "role": "owner"}

    def find_member_by_email(self, email, session_token=""):
        self.calls.append(("member", email, session_token))
        if self.expire_once and self.login_count == 1:
            self.expire_once = False
            raise DocmostError("expired", 401)
        return {"email": email} if email in self.members else None

    def invite_user(self, email, role="member", group_ids=None, session_token=""):
        self.calls.append(("invite", email, role, group_ids, session_token))
        if email not in self.members and email not in self.invitations:
            self._next_invite += 1
            self.invitations[email] = {
                "id": f"inv-{self._next_invite}",
                "email": email,
            }
        return {}

    def find_invitation_by_email(self, email, session_token=""):
        self.calls.append(("find_invitation", email, session_token))
        return self.invitations.get(email)

    def get_invite_link(self, invitation_id, session_token=""):
        self.calls.append(("link", invitation_id, session_token))
        return {
            "inviteLink": f"http://app:3020/invites/{invitation_id}?token=tok-{invitation_id}"
        }

    def accept_invitation(self, invitation_id, name, password, token):
        self.calls.append(("accept", invitation_id, name, password, token))
        if self.accept_error:
            raise self.accept_error
        email = next(
            (
                item_email
                for item_email, inv in self.invitations.items()
                if inv["id"] == invitation_id
            ),
            "",
        )
        if not email or token != f"tok-{invitation_id}":
            raise DocmostError("bad invite", 400)
        self.members.add(email)
        self.invitations.pop(email, None)
        return {"requiresLogin": False}

    def revoke_invitation(self, invitation_id, session_token=""):
        self.calls.append(("revoke", invitation_id, session_token))
        for email, inv in list(self.invitations.items()):
            if inv["id"] == invitation_id:
                self.invitations.pop(email)
        return {}


def _registration_env(**overrides):
    env = {
        "REGISTRATION_ENABLED": "true",
        "DOCMOST_ADMIN_EMAIL": "admin@example.com",
        "DOCMOST_ADMIN_PASSWORD": "admin-secret-pass",
    }
    env.update(overrides)
    return env


def _register_payload(**overrides):
    payload = {
        "name": "新同学",
        "email": "new@example.com",
        "password": "user-password-123",
        "confirmPassword": "user-password-123",
    }
    payload.update(overrides)
    return payload


def test_registration_service_success_and_session_reuse():
    from app.registration import RegistrationService

    env = _registration_env(REGISTRATION_CODE="join-code-9")
    docmost = FakeRegistrationDocmost()
    service = RegistrationService(docmost, env=env)
    assert service.config() == {"enabled": True, "requiresCode": True}

    result = service.register(_register_payload(code="join-code-9"))
    assert result == {"ok": True, "email": "new@example.com", "requiresLogin": False}
    assert docmost.members == {"new@example.com"}
    assert docmost.login_count == 1
    assert docmost.invitations == {}
    invite_call = next(call for call in docmost.calls if call[0] == "invite")
    assert invite_call[1:4] == ("new@example.com", "member", [])
    assert not any(call[0] == "revoke" for call in docmost.calls)

    service.register(
        _register_payload(
            email="second@example.com",
            name="第二位",
            code="join-code-9",
        )
    )
    assert docmost.login_count == 1


def test_registration_service_disabled_and_invalid_code():
    from app.registration import RegistrationError, RegistrationService

    docmost = FakeRegistrationDocmost()
    disabled = RegistrationService(docmost, env={"REGISTRATION_ENABLED": "false"})
    assert disabled.config() == {"enabled": False, "requiresCode": False}
    with pytest.raises(RegistrationError) as exc:
        disabled.register(_register_payload())
    assert exc.value.status_code == 403 and exc.value.code == "registration_disabled"
    assert docmost.calls == [] and docmost.login_count == 0

    coded = RegistrationService(
        docmost, env=_registration_env(REGISTRATION_CODE="join-code-9")
    )
    with pytest.raises(RegistrationError) as exc:
        coded.register(_register_payload(code="wrong"))
    assert exc.value.status_code == 403 and exc.value.code == "invalid_code"
    assert exc.value.field == "code"
    assert docmost.calls == [] and docmost.login_count == 0


def test_registration_service_duplicate_email_conflict():
    from app.registration import RegistrationError, RegistrationService

    docmost = FakeRegistrationDocmost()
    docmost.members.add("dup@example.com")
    service = RegistrationService(docmost, env=_registration_env())
    with pytest.raises(RegistrationError) as exc:
        service.register(_register_payload(email="dup@example.com"))
    assert exc.value.status_code == 409 and exc.value.code == "email_exists"
    assert not any(call[0] == "invite" for call in docmost.calls)
    assert docmost.invitations == {}


def test_registration_service_cleanup_and_sanitized_errors(caplog):
    from app.registration import RegistrationError, RegistrationService

    docmost = FakeRegistrationDocmost()
    docmost.accept_error = DocmostError(
        "internal boom admin-secret-pass user-password-123", 500
    )
    service = RegistrationService(docmost, env=_registration_env())
    with caplog.at_level("WARNING"):
        with pytest.raises(RegistrationError) as exc:
            service.register(_register_payload())
    error = exc.value
    assert error.status_code == 502 and error.code == "registration_unavailable"
    assert "boom" not in error.message
    assert "admin-secret-pass" not in error.message
    assert "user-password-123" not in error.message
    assert "user-password-123" not in caplog.text
    assert "admin-secret-pass" not in caplog.text
    assert docmost.members == set()
    assert docmost.invitations == {}
    revoke_calls = [call for call in docmost.calls if call[0] == "revoke"]
    assert len(revoke_calls) == 1
    assert revoke_calls[0][1] == "inv-1"

    failing_login = FakeRegistrationDocmost()
    failing_login.login = lambda email, password: (_ for _ in ()).throw(
        RuntimeError("login failed admin-secret-pass")
    )
    service = RegistrationService(failing_login, env=_registration_env())
    with pytest.raises(RegistrationError) as exc:
        service.register(_register_payload())
    assert exc.value.status_code == 503 and exc.value.code == "registration_unavailable"
    assert "login failed" not in exc.value.message
    assert "admin-secret-pass" not in exc.value.message


def test_registration_service_relogin_once_on_expired_admin_session():
    from app.registration import RegistrationService

    docmost = FakeRegistrationDocmost()
    docmost.expire_once = True
    service = RegistrationService(docmost, env=_registration_env())
    result = service.register(_register_payload())
    assert result["ok"] is True
    assert docmost.login_count == 2
    assert docmost.members == {"new@example.com"}


def test_registration_routes_config_submit_and_errors():
    from fastapi.testclient import TestClient
    from app.registration import RegistrationService
    from app.server import create_registration_app

    service = RegistrationService(
        FakeRegistrationDocmost(),
        env=_registration_env(REGISTRATION_CODE="join-code-9"),
    )
    client = TestClient(create_registration_app(service))
    assert client.get("/api/register").json() == {
        "enabled": True,
        "requiresCode": True,
    }

    wrong_code = client.post("/api/register", json=_register_payload(code="wrong"))
    assert wrong_code.status_code == 403
    assert wrong_code.json() == {
        "message": "注册邀请码无效",
        "code": "invalid_code",
        "field": "code",
    }

    malformed = client.post(
        "/api/register",
        content=b"{not-json",
        headers={"content-type": "application/json"},
    )
    assert malformed.status_code == 400
    assert malformed.json()["code"] == "validation_failed"

    success = client.post("/api/register", json=_register_payload(code="join-code-9"))
    assert success.status_code == 200
    assert success.json() == {
        "ok": True,
        "email": "new@example.com",
        "requiresLogin": False,
    }

    open_service = RegistrationService(
        FakeRegistrationDocmost(), env=_registration_env()
    )
    open_client = TestClient(create_registration_app(open_service))
    form_success = open_client.post(
        "/api/register",
        data={
            "name": "表单用户",
            "email": "form@example.com",
            "password": "password123",
            "confirmPassword": "password123",
        },
    )
    assert form_success.status_code == 200
    assert form_success.json()["email"] == "form@example.com"
    duplicate = open_client.post(
        "/api/register", json=_register_payload(email="form@example.com")
    )
    assert duplicate.status_code == 409
    assert duplicate.json() == {
        "message": "该邮箱已注册，请直接登录或找回密码",
        "code": "email_exists",
        "field": "email",
    }

    disabled_client = TestClient(
        create_registration_app(
            RegistrationService(FakeRegistrationDocmost(), env={})
        )
    )
    assert disabled_client.get("/api/register").json() == {
        "enabled": False,
        "requiresCode": False,
    }
    disabled = disabled_client.post("/api/register", json=_register_payload())
    assert disabled.status_code == 403
    assert disabled.json()["code"] == "registration_disabled"


def test_runtime_asgi_dispatches_register_publicly(tmp_path):
    from fastapi.testclient import TestClient
    from app.registration import RegistrationService
    from app.server import RuntimeASGI, create_registration_app

    store = make_store(tmp_path)
    called = {"mcp": 0, "signup": 0}

    async def mcp_app(scope, receive, send):
        called["mcp"] += 1

    async def signup_app(scope, receive, send):
        called["signup"] += 1

    runtime = RuntimeASGI(
        mcp_app,
        signup_app,
        store,
        registration_app=create_registration_app(
            RegistrationService(FakeRegistrationDocmost(), env={})
        ),
    )
    client = TestClient(runtime)
    response = client.get("/api/register")
    assert response.status_code == 200
    assert response.json() == {"enabled": False, "requiresCode": False}
    assert called == {"mcp": 0, "signup": 0}
