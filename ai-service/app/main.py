import asyncio
import os
from urllib.parse import quote
import queue
import threading
from contextlib import asynccontextmanager
from typing import Callable

import httpx
from fastapi import Depends, FastAPI, HTTPException, Request, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from .agent.graph import AgentGraph
from .agent.llm import build_chat_request, normalize_thinking_level
from .agent.prompt import NO_RESULT_REPLY, build_messages
from .agent.sse import format_sse_event
from .agent.tools import ToolRegistry
from .auth import AuthUser, extract_token_from_request, get_current_user
from .config import Settings
from . import docmost as docmost_api
from .diagram import embed_compressed_xml
from .context import resolve_page_context
from .observability import Observability
from .permissions import allowed_page_ids_for_user
from .rag import DocumentIndex, fetch_pages_from_db
from .rate_limit import IdentitySigner, InvalidIdentityError, RateLimiter
from .sandbox import CodeSandbox
from .sessions import (
    MemorySessionStore,
    PostgresSessionStore,
    SessionAccessError,
    SessionConflictError,
    SessionLockManager,
    SessionNotFound,
    round_contains_write,
)


class ChatRequest(BaseModel):
    message: str = ""
    session_id: str | None = None
    thinking_level: str = "high"
    page_id: str | None = None
    regenerate: bool = False


class CreateSessionRequest(BaseModel):
    title: str = ""


class FeedbackRequest(BaseModel):
    message_id: str
    value: str


def _default_llm(settings: Settings) -> Callable[[list[dict], list[dict], str], dict]:
    def call(messages: list[dict], tool_specs: list[dict], thinking_level: str = "high") -> dict:
        if not settings.llm_base_url:
            raise RuntimeError("LLM_BASE_URL is not configured")
        url = settings.llm_base_url.rstrip("/") + "/chat/completions"
        payload = build_chat_request(
            settings.llm_model,
            messages,
            thinking_level=thinking_level,
            max_tokens=settings.max_output_tokens,
        )
        if tool_specs:
            payload["tools"] = tool_specs
        headers = {"Authorization": f"Bearer {settings.llm_api_key}"}
        try:
            response = httpx.post(url, json=payload, headers=headers, timeout=120)
            response.raise_for_status()
        except httpx.HTTPError as exc:
            raise RuntimeError(f"LLM request failed: {exc}") from exc
        data = response.json()
        message = data["choices"][0]["message"]
        calls = []
        for call_item in message.get("tool_calls") or []:
            function = call_item.get("function", {})
            calls.append(
                {
                    "id": call_item.get("id"),
                    "name": function.get("name", ""),
                    "arguments": function.get("arguments", "{}"),
                }
            )
        return {
            "content": message.get("content") or "",
            "reasoning_content": message.get("reasoning_content"),
            "tool_calls": calls,
        }

    return call


def create_app(
    settings: Settings | None = None,
    role_resolver: Callable[[str, str], str] | None = None,
    index: DocumentIndex | None = None,
    session_store=None,
    limiter: RateLimiter | None = None,
    lock_manager: SessionLockManager | None = None,
    page_reader: Callable[[str], dict | None] | None = None,
    permission_checker: Callable[[str, dict], bool] | None = None,
    llm: Callable[[list[dict], list[dict], str], dict] | None = None,
    observability: Observability | None = None,
) -> FastAPI:
    def refresh_index(force: bool = True) -> bool:
        if not app.state.settings.database_url:
            return False
        try:
            return app.state.index.refresh(
                lambda: fetch_pages_from_db(app.state.settings.database_url),
                force=force,
            )
        except Exception as exc:
            app.state.index.health.last_error = str(exc)
            return False

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if app.state.index is None:
            app.state.index = DocumentIndex(
                cache_ttl=app.state.settings.index_cache_ttl
            )
        try:
            await asyncio.to_thread(refresh_index, True)
        except Exception:
            pass
        store = app.state.session_store
        if isinstance(store, PostgresSessionStore):
            try:
                store.ensure_schema()
            except Exception as exc:
                app.state.store_error = str(exc)

        async def cleanup_loop():
            while True:
                try:
                    await asyncio.to_thread(store.cleanup_expired)
                except Exception:
                    pass
                await asyncio.sleep(86400)

        cleanup_task = asyncio.create_task(cleanup_loop())
        try:
            yield
        finally:
            cleanup_task.cancel()

    os.environ.setdefault("OTEL_SDK_DISABLED", "true")
    app = FastAPI(
        title="Docmost AI Service",
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
    )
    app.state.settings = settings or Settings.from_env()
    app.state.role_resolver = role_resolver
    app.state.index = index or DocumentIndex(
        cache_ttl=app.state.settings.index_cache_ttl
    )
    if session_store is None:
        if app.state.settings.database_url:
            session_store = PostgresSessionStore(app.state.settings.database_url)
        else:
            session_store = MemorySessionStore()
    app.state.session_store = session_store
    app.state.limiter = limiter or RateLimiter()
    app.state.signer = IdentitySigner(app.state.settings.app_secret or "dev-identity-secret")
    app.state.session_locks = lock_manager or SessionLockManager()
    app.state.sandbox = CodeSandbox()
    app.state.page_reader = page_reader
    app.state.permission_checker = permission_checker
    app.state.llm = llm or _default_llm(app.state.settings)
    app.state.observability = observability or Observability.from_env()

    def health_payload(request: Request) -> dict:
        idx: DocumentIndex = request.app.state.index
        return {
            "status": "ok",
            "service": "ai-service",
            "observability": request.app.state.observability.health(),
            "index": {
                "ready": idx.health.ready,
                "error": idx.health.last_error,
                "pages": idx.health.page_count,
                "chunks": idx.health.chunk_count,
            },
        }

    def check_rate_limit(request: Request, user: AuthUser) -> None:
        identity = f"{user.workspace_id}:{user.user_id}"
        supplied = request.headers.get("x-ai-identity")
        if supplied:
            try:
                verified = request.app.state.signer.verify(supplied)
            except InvalidIdentityError as exc:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail=str(exc),
                ) from exc
            if verified != identity:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Identity credential does not match authenticated user",
                )
        if not request.app.state.limiter.allow(identity):
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Rate limit exceeded",
            )

    def load_session(request: Request, session_id: str, user: AuthUser):
        try:
            return request.app.state.session_store.get_session(session_id, user.user_id)
        except SessionNotFound as exc:
            raise HTTPException(status_code=404, detail="Session not found") from exc
        except SessionAccessError as exc:
            raise HTTPException(status_code=403, detail="Session access denied") from exc

    @app.get("/health")
    async def health(request: Request):
        return health_payload(request)

    @app.get("/ai/health")
    async def ai_health(request: Request):
        return health_payload(request)

    @app.get("/ai/me")
    async def me(request: Request, user: AuthUser = Depends(get_current_user)):
        identity = f"{user.workspace_id}:{user.user_id}"
        return {
            "user_id": user.user_id,
            "email": user.email,
            "workspace_id": user.workspace_id,
            "role": user.role,
            "rate_limit_token": request.app.state.signer.sign(identity),
        }

    @app.post("/ai/index/refresh")
    async def refresh_index_endpoint(request: Request, user: AuthUser = Depends(get_current_user)):
        if not user.is_admin:
            raise HTTPException(status_code=403, detail="Admin role required")
        refreshed = await asyncio.to_thread(refresh_index, True)
        idx: DocumentIndex = request.app.state.index
        return {
            "refreshed": refreshed,
            "pages": idx.health.page_count,
            "chunks": idx.health.chunk_count,
            "error": idx.health.last_error,
        }

    @app.post("/ai/sessions")
    async def create_session(
        body: CreateSessionRequest, request: Request, user: AuthUser = Depends(get_current_user)
    ):
        record = request.app.state.session_store.create_session(
            user.user_id, user.workspace_id, body.title
        )
        return {
            "id": record.id,
            "title": record.title,
            "created_at": record.created_at,
            "updated_at": record.updated_at,
        }

    @app.get("/ai/sessions")
    async def list_sessions(request: Request, user: AuthUser = Depends(get_current_user)):
        sessions = request.app.state.session_store.list_sessions(user.user_id)
        return {
            "sessions": [
                {"id": s.id, "title": s.title, "updated_at": s.updated_at}
                for s in sessions
            ]
        }

    @app.get("/ai/sessions/{session_id}/messages")
    async def session_messages(
        session_id: str, request: Request, user: AuthUser = Depends(get_current_user)
    ):
        load_session(request, session_id, user)
        store = request.app.state.session_store
        messages = store.get_messages(session_id, user.user_id, include_meta=True)
        for message in messages:
            if message.get("role") == "assistant" and message.get("id"):
                message["feedback"] = store.get_feedback(user.user_id, message["id"])
        return {"messages": messages}

    @app.post("/ai/sessions/{session_id}/feedback")
    async def submit_feedback(
        session_id: str,
        body: FeedbackRequest,
        request: Request,
        user: AuthUser = Depends(get_current_user),
    ):
        if body.value not in ("up", "down"):
            raise HTTPException(status_code=400, detail="Feedback must be 'up' or 'down'")
        load_session(request, session_id, user)
        request.app.state.session_store.set_feedback(user.user_id, body.message_id, body.value)
        return {"ok": True, "message_id": body.message_id, "value": body.value}

    @app.post("/ai/chat")
    async def chat(
        body: ChatRequest,
        request: Request,
        user: AuthUser = Depends(get_current_user),
    ):
        if not body.message.strip() and not body.regenerate:
            raise HTTPException(status_code=400, detail="Message is required")
        check_rate_limit(request, user)
        store = request.app.state.session_store
        if body.session_id:
            session = load_session(request, body.session_id, user)
        else:
            session = store.create_session(
                user.user_id, user.workspace_id, body.message.strip()[:40]
            )
        session_id = session.id
        history = store.get_messages(session_id, user.user_id)
        query = body.message.strip()
        if body.regenerate:
            if round_contains_write(history):
                raise HTTPException(
                    status_code=400,
                    detail="Cannot regenerate a round that performed write operations",
                )
            last_user_index = -1
            for index, message in enumerate(history):
                if message.get("role") == "user":
                    last_user_index = index
            if last_user_index == -1:
                raise HTTPException(
                    status_code=400,
                    detail="No previous user question to regenerate",
                )
            if not query:
                query = history[last_user_index].get("content", "")
            history = history[:last_user_index]
        locks: SessionLockManager = request.app.state.session_locks
        try:
            locks.acquire(session_id)
        except SessionConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

        user_token = extract_token_from_request(request) or ""
        settings = request.app.state.settings
        allowed_page_ids = allowed_page_ids_for_user(
            settings.database_url, user.user_id, user.workspace_id, user.role
        )

        def live_page_reader(pid: str):
            if request.app.state.page_reader is not None:
                return request.app.state.page_reader(pid)
            try:
                return docmost_api.read_page(settings.docmost_url, user_token, pid)
            except Exception:
                return None

        page_context = resolve_page_context(
            body.page_id,
            {"id": user.user_id, "workspace_id": user.workspace_id, "role": user.role},
            live_page_reader,
            request.app.state.permission_checker,
        )
        thinking_level = normalize_thinking_level(body.thinking_level)
        await asyncio.to_thread(refresh_index, False)
        hits = (
            request.app.state.index.search(query, allowed_page_ids=allowed_page_ids)
            if query
            else []
        )
        if not hits:
            base_messages = [
                {"role": "system", "content": "你是 Docmost 团队文档平台的 AI 助教。"}
            ]
            initial_messages = base_messages + [{"role": "user", "content": query}]
        else:
            initial_messages = build_messages(query, hits, page_context, history)
        # Keep context even when only the current page is available.
        if not hits and page_context:
            initial_messages = [
                {"role": "system", "content": "你是 Docmost 团队文档平台的 AI 助教。"},
                {
                    "role": "user",
                    "content": f"{query}\n\n当前页面内容:\n{page_context}",
                },
            ]

        identity = f"{user.workspace_id}:{user.user_id}"
        result_queue: queue.Queue = queue.Queue()
        recorded_events: list[dict] = []

        def emit(event: str, data: dict) -> None:
            recorded_events.append({"event": event, **data})
            result_queue.put(("event", event, data))

        def worker() -> None:
            answer_text = ""
            try:
                emit(
                    "meta",
                    {
                        "session_id": session_id,
                        "user_id": user.user_id,
                        "role": user.role,
                        "rate_limit_token": request.app.state.signer.sign(identity),
                    },
                )
                if not query:
                    emit("text_delta", {"delta": ""})
                    emit("done", {"session_id": session_id, "finish_reason": "empty"})
                    return
                if not hits and not page_context:
                    emit("text_delta", {"delta": NO_RESULT_REPLY})
                    if not body.regenerate:
                        store.add_message(session_id, {"role": "user", "content": query})
                    stored = store.add_message(
                        session_id, {"role": "assistant", "content": NO_RESULT_REPLY}
                    )
                    request.app.state.observability.trace_chat(
                        session_id=session_id,
                        user_id=user.user_id,
                        question=query,
                        page_id=body.page_id,
                        thinking_level=thinking_level.value,
                        answer=NO_RESULT_REPLY,
                        events=recorded_events,
                        regenerate=body.regenerate,
                    )
                    emit(
                        "done",
                        {
                            "session_id": session_id,
                            "message_id": stored.id,
                            "finish_reason": "no_result",
                        },
                    )
                    return

                def editing_proxy_call(path: str, payload: dict, timeout: float = 25.0):
                    if not settings.editing_proxy_url or not settings.editing_proxy_token:
                        raise RuntimeError("编辑代理未配置")
                    response = httpx.post(
                        f"{settings.editing_proxy_url.rstrip('/')}{path}",
                        headers={
                            "content-type": "application/json",
                            "x-internal-token": settings.editing_proxy_token,
                            "x-user-id": user.user_id,
                            "x-user-email": user.email,
                            "x-user-role": user.role,
                        },
                        json=payload,
                        timeout=timeout,
                    )
                    try:
                        data = response.json()
                    except Exception:
                        data = {"error": response.text[:200]}
                    if response.status_code >= 400:
                        raise RuntimeError(data.get("error") or f"编辑代理返回 HTTP {response.status_code}")
                    return data

                def require_admin_tool():
                    if user.role != "admin":
                        raise ValueError("无权限：写工具仅管理员可用")

                def tool_create_page(**kwargs):
                    require_admin_tool()
                    space_id = kwargs.get("space_id", "")
                    title = kwargs.get("title", "")
                    markdown = kwargs.get("markdown") or kwargs.get("content") or ""
                    if not space_id or not title:
                        raise ValueError("space_id 与 title 必填")
                    result = editing_proxy_call(
                        "/markdown/new",
                        {"spaceId": space_id, "title": title, "markdown": markdown},
                    )
                    refresh_index(True)
                    return result

                def tool_append_page(**kwargs):
                    require_admin_tool()
                    page_id = kwargs.get("page_id", "")
                    markdown = kwargs.get("markdown") or kwargs.get("content") or ""
                    if not page_id:
                        raise ValueError("page_id 必填")
                    result = editing_proxy_call(
                        "/markdown/append",
                        {"pageId": page_id, "markdown": markdown},
                    )
                    refresh_index(True)
                    return result

                def tool_rewrite_block(**kwargs):
                    require_admin_tool()
                    page_id = kwargs.get("page_id", "")
                    old_text = kwargs.get("old_text", "")
                    new_text = kwargs.get("new_text", "")
                    if not page_id or not old_text:
                        raise ValueError("page_id 与 old_text 必填")
                    result = editing_proxy_call(
                        "/docmost/rewrite",
                        {"pageId": page_id, "oldText": old_text, "newText": new_text},
                    )
                    refresh_index(True)
                    return result

                def tool_generate_diagram(**kwargs):
                    require_admin_tool()
                    title = kwargs.get("title", "")
                    source = kwargs.get("source", "")
                    diagram_type = kwargs.get("diagram_type", "xml")
                    page_id = kwargs.get("page_id", "")
                    anchor_text = kwargs.get("anchor_text", "")
                    position = kwargs.get("position", "")
                    index = kwargs.get("index")
                    if not title or not source:
                        raise ValueError("title 与 source 必填")
                    if not settings.drawio_render_url:
                        raise RuntimeError("图表渲染服务未配置")
                    if diagram_type not in ("xml", "mermaid"):
                        raise ValueError("diagram_type 只能是 xml 或 mermaid")
                    if anchor_text and index is not None:
                        raise ValueError("anchor_text 与 index 不能同时指定")
                    if position and not anchor_text:
                        raise ValueError("position 仅能与 anchor_text 一起使用")
                    if position and position not in ("before", "after"):
                        raise ValueError("position 只能是 before 或 after")
                    render = httpx.post(
                        f"{settings.drawio_render_url.rstrip('/')}/render",
                        json={"source": source, "diagram_type": diagram_type},
                        timeout=180,
                    )
                    render.raise_for_status()
                    svg = render.json().get("svg") or ""
                    if not svg:
                        raise RuntimeError("图表渲染未返回 SVG")
                    svg = embed_compressed_xml(svg, source, diagram_type)
                    filename = f"{title}.svg"
                    upload = docmost_api.upload_attachment(
                        settings.docmost_url,
                        user_token,
                        filename,
                        svg.encode("utf-8"),
                        page_id,
                        attachment_type="drawio",
                    )
                    attachment_id = upload.get("id") or upload.get("attachmentId")
                    node = (
                        f'<div data-type="drawio" data-attachment-id="{attachment_id}" '
                        f'data-src="/api/files/{attachment_id}/{quote(filename)}" data-title="{title}"></div>'
                    )
                    if page_id:
                        page = docmost_api.read_page(settings.docmost_url, user_token, page_id)
                        content = page.get("content") or ""
                        blocks = [b for b in str(content).split("\n\n") if b.strip()]
                        if anchor_text:
                            matches = [i for i, b in enumerate(blocks) if anchor_text in b]
                            if len(matches) == 0:
                                raise ValueError("未找到匹配的文本锚点")
                            if len(matches) > 1:
                                raise ValueError("文本锚点匹配到多个块，请提供更精确的锚点")
                            insert_at = matches[0] + (1 if position == "after" else 0)
                            blocks.insert(insert_at, node)
                        elif index is not None:
                            if index < 0 or index > len(blocks):
                                raise ValueError(f"序号越界，合法范围 0..{len(blocks)}")
                            blocks.insert(index, node)
                        else:
                            blocks.append(node)
                        docmost_api.update_page(
                            settings.docmost_url,
                            user_token,
                            page_id,
                            "\n\n".join(blocks),
                        )
                        refresh_index(True)
                    return {
                        "attachment_id": attachment_id,
                        "url": f"/api/files/{attachment_id}/{quote(filename)}",
                        "inserted": bool(page_id),
                    }

                def tool_read_block_tree(**kwargs):
                    pid = kwargs.get("page_id") or body.page_id or ""
                    if not pid:
                        raise ValueError("page_id 必填")
                    page = docmost_api.read_page(settings.docmost_url, user_token, pid)
                    blocks = [
                        {"path": str(i), "type": "block", "preview": block[:80]}
                        for i, block in enumerate(
                            [b.strip() for b in str(page.get("content") or "").split("\n\n") if b.strip()]
                        )
                    ]
                    return {"pageId": pid, "blocks": blocks}

                handlers = {
                    "search_docs": lambda query="", q="", **_: [
                        hit.to_source()
                        for hit in request.app.state.index.search(
                            query or q or body.message.strip(),
                            allowed_page_ids=allowed_page_ids,
                        )
                    ],
                    "read_page": lambda page_id="", **_: {
                        "page": live_page_reader(page_id)
                    },
                    "read_current_page": lambda **_: {
                        "page": live_page_reader(body.page_id or "")
                    },
                    "read_block_tree": tool_read_block_tree,
                    "web_search": lambda query="", **_: {
                        "ok": False,
                        "error": "联网搜索未配置",
                    },
                    "run_python": lambda code="", **_: vars(
                        request.app.state.sandbox.run(code)
                    ),
                    "create_page": tool_create_page,
                    "append_page": tool_append_page,
                    "rewrite_block": tool_rewrite_block,
                    "generate_diagram": tool_generate_diagram,
                }

                def llm_adapter(messages, tool_specs):
                    return request.app.state.llm(
                        messages, tool_specs, thinking_level.value
                    )

                graph = AgentGraph(
                    llm_adapter,
                    ToolRegistry(user.role, handlers),
                    event_callback=emit,
                )
                state = graph.invoke(initial_messages)
                answer = state.get("final_answer") or ""
                if not answer:
                    answer = "资料不足以回答该问题，请补充更多背景。"
                if not body.regenerate:
                    store.add_message(session_id, {"role": "user", "content": query})
                stored = None
                for message in state.get("messages", [])[len(initial_messages) :]:
                    stored = store.add_message(session_id, message)
                if stored is None:
                    stored = store.add_message(
                        session_id, {"role": "assistant", "content": answer}
                    )
                answer_text = answer
                request.app.state.observability.trace_chat(
                    session_id=session_id,
                    user_id=user.user_id,
                    question=query,
                    page_id=body.page_id,
                    thinking_level=thinking_level.value,
                    answer=answer_text,
                    events=recorded_events,
                    regenerate=body.regenerate,
                )
                emit(
                    "done",
                    {
                        "session_id": session_id,
                        "message_id": stored.id,
                        "finish_reason": state.get("stopped_reason") or "completed",
                    },
                )
            except Exception as exc:
                request.app.state.observability.trace_chat(
                    session_id=session_id,
                    user_id=user.user_id,
                    question=query,
                    page_id=body.page_id,
                    thinking_level=thinking_level.value,
                    answer="",
                    events=recorded_events + [{"event": "error", "message": str(exc)}],
                    regenerate=body.regenerate,
                )
                emit("error", {"message": str(exc)})
            finally:
                locks.release(session_id)
                result_queue.put(("end", None, None))

        threading.Thread(target=worker, daemon=True).start()

        def event_stream():
            while True:
                kind, event, data = result_queue.get()
                if kind == "end":
                    break
                yield format_sse_event(event, data)

        return StreamingResponse(
            event_stream(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "X-Accel-Buffering": "no",
            },
        )

    return app


app = create_app()
