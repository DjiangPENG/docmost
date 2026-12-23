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

    def read_page(self, page_id, session_token=""):
        if page_id not in self.pages:
            raise DocmostError("not found", 404)
        return self.pages[page_id]

    def search_pages(self, query, session_token=""):
        return [{"id": "p1", "title": query}]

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


def test_eleven_tools_registered(tmp_path):
    store = make_store(tmp_path)
    server = create_mcp_server(store, McpTools(store, FakeDocmost()))
    tools = server._tool_manager.list_tools()
    names = {t.name for t in tools}
    assert len(names) == 11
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
    with pytest.raises(PermissionError) as exc:
        tools.create_page(record, "标题", "s1", "内容")
    assert exc.value.status_code == 401
    assert "/signup" in str(exc.value)
    assert "p2" not in docmost.pages

    _, raw_team = store.add_token("team", TEAM_READONLY)
    with pytest.raises(PermissionError) as exc:
        tools.append_to_page(store.authenticate(raw_team), "p1", "新增")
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
