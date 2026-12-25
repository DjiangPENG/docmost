import contextvars
import json
import os

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse
from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError

from .docmost import DocmostClient
from .registration import RegistrationError, RegistrationService
from .tokens import McpConfigError, TokenRecord, TokenStore, issue_login_token
from .tools_impl import McpTools

_current_token: contextvars.ContextVar[TokenRecord | None] = contextvars.ContextVar(
    "mcp_current_token", default=None
)


def current_token() -> TokenRecord | None:
    return _current_token.get()


def _require_token() -> TokenRecord | None:
    return _current_token.get()


def _run(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except Exception as exc:
        raise ToolError(str(exc)) from exc


class TokenAuthMiddleware:
    def __init__(self, app, store: TokenStore):
        self.app = app
        self.store = store

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = {
            key.decode("latin-1").lower(): value.decode("latin-1")
            for key, value in scope.get("headers", [])
        }
        if scope.get("path", "") in ("/health", "/signup"):
            await self.app(scope, receive, send)
            return
        auth = headers.get("authorization", "")
        raw = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
        record = self.store.authenticate(raw)
        if record is None:
            body = json.dumps(
                {"error": "unauthorized", "message": "Valid MCP token required", "login": "/signup"}
            ).encode()
            await send(
                {
                    "type": "http.response.start",
                    "status": 401,
                    "headers": [
                        (b"content-type", b"application/json"),
                        (b"content-length", str(len(body)).encode()),
                    ],
                }
            )
            await send({"type": "http.response.body", "body": body})
            return
        token = _current_token.set(record)
        try:
            await self.app(scope, receive, send)
        finally:
            _current_token.reset(token)


def create_mcp_server(
    store: TokenStore,
    tools: McpTools,
    host: str = "0.0.0.0",
    port: int = 3060,
) -> FastMCP:
    mcp = FastMCP(
        "docmost-ai-mcp",
        instructions="Docmost 团队文档 MCP：读工具需任意有效令牌，写工具需管理员个人令牌。",
        host=host,
        port=port,
        streamable_http_path="/mcp",
        json_response=False,
    )

    @mcp.tool(name="whoami", description="获取当前令牌身份与 Docmost 用户信息（只读）")
    def whoami() -> dict:
        return _run(tools.whoami, _require_token())

    @mcp.tool(name="list_spaces", description="列出可访问的 Docmost 空间（只读）")
    def list_spaces() -> list:
        return _run(tools.list_spaces, _require_token())

    @mcp.tool(name="list_pages", description="列出空间内页面，可选 space_id（只读）")
    def list_pages(space_id: str = "") -> list:
        return _run(tools.list_pages, _require_token(), space_id=space_id)

    @mcp.tool(name="read_page", description="读取指定页面的内容与属性（只读）")
    def read_page(page_id: str) -> dict:
        return _run(tools.read_page, _require_token(), page_id=page_id)

    @mcp.tool(name="search_pages", description="按关键词搜索团队页面（只读）")
    def search_pages(query: str) -> list:
        return _run(tools.search_pages, _require_token(), query=query)

    @mcp.tool(name="get_page_links", description="查询指定页面的入链、出链与层级父子页（只读）")
    def get_page_links(page_id: str) -> dict:
        return _run(tools.get_page_links, _require_token(), page_id=page_id)

    @mcp.tool(name="create_page", description="创建页面（需管理员个人令牌）")
    def create_page(title: str, space_id: str, content: str = "", parent_page_id: str = "") -> dict:
        return _run(
            tools.create_page,
            _require_token(),
            title=title,
            space_id=space_id,
            content=content,
            parent_page_id=parent_page_id,
        )

    @mcp.tool(name="update_page", description="更新页面内容/标题（需管理员个人令牌）")
    def update_page(page_id: str, content: str, title: str | None = None) -> dict:
        return _run(
            tools.update_page,
            _require_token(),
            page_id=page_id,
            content=content,
            title=title,
        )

    @mcp.tool(name="append_to_page", description="向页面末尾追加内容（需管理员个人令牌）")
    def append_to_page(page_id: str, content: str) -> dict:
        return _run(tools.append_to_page, _require_token(), page_id=page_id, content=content)

    @mcp.tool(name="rewrite_page_section", description="按原文唯一匹配局部改写页面段落（需管理员个人令牌）")
    def rewrite_page_section(page_id: str, old_text: str, new_text: str) -> dict:
        return _run(
            tools.rewrite_page_section,
            _require_token(),
            page_id=page_id,
            old_text=old_text,
            new_text=new_text,
        )

    @mcp.tool(name="upload_attachment", description="上传附件，≤15MB 直接上传，大文件需登录后表单上传（需管理员个人令牌）")
    def upload_attachment(filename: str, content_base64: str) -> dict:
        return _run(
            tools.upload_attachment,
            _require_token(),
            filename=filename,
            content_base64=content_base64,
        )

    @mcp.tool(name="generate_diagram", description="生成 Draw.io 图表并插入页面（需管理员个人令牌）")
    def generate_diagram(
        title: str,
        source: str,
        diagram_type: str = "xml",
        page_id: str = "",
        anchor_text: str = "",
        position: str = "",
        index: int | None = None,
    ) -> dict:
        return _run(
            tools.generate_diagram,
            _require_token(),
            title=title,
            source=source,
            diagram_type=diagram_type,
            page_id=page_id,
            anchor_text=anchor_text,
            position=position,
            index=index,
        )

    return mcp


def map_docmost_role(role: str | None) -> str:
    return "admin" if role in ("owner", "admin") else "user"


def issue_personal_token_from_login(
    store: TokenStore,
    docmost,
    email: str,
    password: str,
) -> tuple[TokenRecord, str]:
    session_token, user = docmost.login(email, password)
    identity = dict(user or {})
    if not identity.get("role"):
        try:
            fetched = docmost.get_identity(session_token)
            if isinstance(fetched, dict):
                if isinstance(fetched.get("user"), dict):
                    fetched = fetched["user"]
                identity = {**identity, **fetched}
        except Exception:
            pass
    role = map_docmost_role(identity.get("role"))
    user_id = str(identity.get("id") or identity.get("userId") or email)
    record, raw = issue_login_token(
        store, email, password, user_id=user_id, role=role
    )
    store.set_session_token(record, session_token)
    return record, raw


def create_signup_app(store: TokenStore, docmost) -> FastAPI:
    signup = FastAPI()

    @signup.get("/signup", response_class=HTMLResponse)
    async def signup_page():
        return HTMLResponse(
            """<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<title>Docmost AI 登录</title>
<body><h1>Docmost AI 助手登录</h1>
<p>使用 Docmost 工作区账号登录，签发 30 天滑动续期的个人 MCP 令牌（写工具仅管理员可用）。</p>
<form method="post" action="/signup">
<label>邮箱 <input name="email" type="email" required></label><br>
<label>密码 <input name="password" type="password" required></label><br>
<button type="submit">登录并签发个人令牌</button>
</form></body></html>"""
        )

    @signup.post("/signup")
    async def signup_submit(request: Request):
        content_type = request.headers.get("content-type", "")
        if "application/json" in content_type:
            payload = await request.json()
            email = payload.get("email", "")
            password = payload.get("password", "")
        else:
            from urllib.parse import parse_qs

            body = (await request.body()).decode("utf-8")
            form = parse_qs(body)
            email = (form.get("email") or [""])[0]
            password = (form.get("password") or [""])[0]
        if not email or not password:
            return JSONResponse({"error": "email and password required"}, status_code=400)
        try:
            record, raw = issue_personal_token_from_login(
                store, docmost, email, password
            )
        except Exception as exc:
            return JSONResponse({"error": f"login failed: {exc}"}, status_code=401)
        return {
            "token_id": record.token_id,
            "token": raw,
            "kind": record.kind,
            "role": record.role,
            "expires_in_days": 30,
            "mcp_url": "/mcp",
            "instruction": "请立即保存该令牌并写入客户端环境变量 DOCMOST_MCP_TOKEN；服务端不保存明文。",
        }

    return signup


def _registration_error_response(error: RegistrationError) -> JSONResponse:
    payload = {"message": error.message, "code": error.code}
    if error.field:
        payload["field"] = error.field
    return JSONResponse(payload, status_code=error.status_code)


def create_registration_app(registration_service: RegistrationService) -> FastAPI:
    app = FastAPI()

    @app.get("/api/register")
    async def registration_config():
        return registration_service.config()

    @app.post("/api/register")
    async def register_submit(request: Request):
        content_type = request.headers.get("content-type", "")
        try:
            if "application/json" in content_type:
                payload = await request.json()
            else:
                from urllib.parse import parse_qs

                body = (await request.body()).decode("utf-8")
                form = parse_qs(body)
                payload = {
                    key: (values[0] if values else "")
                    for key, values in form.items()
                }
        except Exception:
            return JSONResponse(
                {"message": "注册信息格式不正确", "code": "validation_failed"},
                status_code=400,
            )
        try:
            return registration_service.register(payload)
        except RegistrationError as exc:
            return _registration_error_response(exc)
        except Exception:
            return JSONResponse(
                {"message": "注册失败，请稍后重试", "code": "registration_failed"},
                status_code=500,
            )

    return app


class RuntimeASGI:
    def __init__(
        self,
        mcp_app,
        signup_app: FastAPI,
        store: TokenStore,
        registration_app: FastAPI | None = None,
    ):
        self.mcp_app = TokenAuthMiddleware(mcp_app, store)
        self.signup_app = signup_app
        self.registration_app = registration_app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope.get("path") == "/health":
            body = b'{"status":"ok","service":"mcp-service"}'
            await send(
                {
                    "type": "http.response.start",
                    "status": 200,
                    "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())],
                }
            )
            await send({"type": "http.response.body", "body": body})
            return
        path = scope.get("path", "")
        if path.startswith("/signup"):
            await self.signup_app(scope, receive, send)
            return
        if path == "/api/register" and self.registration_app is not None:
            await self.registration_app(scope, receive, send)
            return
        await self.mcp_app(scope, receive, send)


def build_runtime() -> tuple[FastMCP, TokenStore]:
    service_token = os.getenv("MCP_SERVICE_TOKEN", "")
    if not service_token:
        raise McpConfigError(
            "MCP_SERVICE_TOKEN is required; refuse to start without service token"
        )
    store = TokenStore(
        os.getenv("MCP_TOKEN_FILE", "data/tokens.json"),
        secret=os.getenv("MCP_TOKEN_SECRET", ""),
    )
    store.ensure_service_token(service_token)
    docmost = DocmostClient(
        base_url=os.getenv("DOCMOST_URL", "http://docmost:3000"),
        service_session_token=os.getenv("MCP_DOCMOST_SESSION_TOKEN", ""),
    )
    diagram_service = None
    render_url = os.getenv("DRAWIO_RENDER_URL", "")
    if render_url:
        from .diagram import RenderDiagramService

        diagram_service = RenderDiagramService(render_url)
    tools = McpTools(store, docmost, diagram_service=diagram_service)
    return create_mcp_server(store, tools), store


def asgi_app():
    mcp, store = build_runtime()
    docmost = DocmostClient(
        base_url=os.getenv("DOCMOST_URL", "http://docmost:3000"),
        service_session_token=os.getenv("MCP_DOCMOST_SESSION_TOKEN", ""),
    )
    registration_service = RegistrationService(docmost)
    return RuntimeASGI(
        mcp.streamable_http_app(),
        create_signup_app(store, docmost),
        store,
        registration_app=create_registration_app(registration_service),
    )


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(asgi_app(), host="0.0.0.0", port=int(os.getenv("PORT", "3060")))
