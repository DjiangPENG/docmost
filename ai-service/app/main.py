import asyncio
import contextlib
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
from .agent.prompt import NO_RESULT_REPLY, build_messages, system_prompt_for_mode
from .agent.sse import format_sse_event
from .agent.tools import ToolRegistry
from .auth import AuthUser, extract_token_from_request, get_current_user
from .config import Settings
from .links import LinkGraph, fetch_link_pages_from_db
from . import docmost as docmost_api
from .diagram import embed_compressed_xml
from .context import resolve_page_context
from .observability import Observability
from .permissions import allowed_page_ids_for_user
from .rag import DocumentIndex, fetch_pages_from_db
from .rate_limit import IdentitySigner, InvalidIdentityError, RateLimiter
from .sandbox import CodeSandbox
from .wiki.auto_maintenance import (
    WikiAutoMaintenanceScheduler,
    WikiAutoMaintenanceService,
)
from .wiki.canonical import load_canonical_decisions
from .wiki.errors import (
    ApprovalRequiredError,
    BudgetExhaustedError,
    CycleRunningError,
    DocmostWikiError,
    HumanConflictError,
    SuggestionConflictError,
    WikiCredentialsError,
    WikiDisabledError,
    WikiError,
    WikiNotFoundError,
    WikiRootNotFoundError,
    sanitize_error_text,
)
from .wiki.query import (
    WikiIndex,
    WikiQueryService,
    effective_query_mode,
    normalize_query_mode,
    settings_secrets,
)
from .wiki.service import WikiService
from .wiki.store import PostgresWikiStore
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


class WikiGenerateRequest(BaseModel):
    source_page_id: str | None = None
    topic: str | None = None
    page_type: str = "synthesis"
    slug: str | None = None
    title: str | None = None
    source_page_ids: list[str] | None = None


class WikiPublishRequest(BaseModel):
    page_ids: list[str] | None = None
    page_id: str | None = None


class WikiRollbackRequest(BaseModel):
    to_revision: int


class WikiTopRollbackRequest(BaseModel):
    page_id: str
    to_revision: int


class WikiAutoOrganizerApplyRequest(BaseModel):
    approved: bool = False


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
            "usage": data.get("usage") or {},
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
    link_graph: LinkGraph | None = None,
    canonical_path: str | None = None,
    wiki_store=None,
    wiki_service: WikiService | None = None,
    wiki_writer=None,
    wiki_source_provider=None,
    wiki_canonical_path: str | None = None,
    wiki_index: WikiIndex | None = None,
    wiki_query_service: WikiQueryService | None = None,
    wiki_auto_service: WikiAutoMaintenanceService | None = None,
    start_auto_maintenance_scheduler: bool | None = None,
) -> FastAPI:
    def refresh_wiki_query_index(force: bool = False) -> bool:
        query_service = app.state.wiki_query
        if query_service.mode == "off":
            return False
        wiki_idx = getattr(query_service, "wiki_index", None)
        if wiki_idx is None:
            return False
        try:
            return wiki_idx.refresh(force=force)
        except Exception as exc:
            wiki_idx.record_error(exc)
            return False

    def refresh_index(force: bool = True) -> bool:
        settings = app.state.settings
        index_refreshed = False
        if settings.database_url:
            mode = app.state.wiki_query.mode
            try:
                if mode == "off":
                    index_refreshed = app.state.index.refresh(
                        lambda: fetch_pages_from_db(settings.database_url),
                        force=force,
                    )
                else:
                    index_refreshed = app.state.index.refresh(
                        lambda: fetch_pages_from_db(
                            settings.database_url,
                            exclude_wiki=(
                                settings.llm_wiki_root_title,
                                settings.llm_wiki_space,
                            ),
                        ),
                        force=force,
                    )
            except Exception as exc:
                app.state.index.health.last_error = str(exc)
            try:
                app.state.link_graph.refresh(
                    lambda: fetch_link_pages_from_db(settings.database_url),
                    force=force,
                )
            except Exception as exc:
                app.state.link_graph.health.error = str(exc)
        refresh_wiki_query_index(force=force)
        return index_refreshed

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if app.state.index is None:
            app.state.index = DocumentIndex(
                cache_ttl=app.state.settings.index_cache_ttl
            )
        store = app.state.session_store
        if isinstance(store, PostgresSessionStore):
            try:
                store.ensure_schema()
            except Exception as exc:
                app.state.store_error = str(exc)
        wiki_store = app.state.wiki_service.store
        if isinstance(wiki_store, PostgresWikiStore):
            try:
                await asyncio.to_thread(wiki_store.ensure_schema)
            except Exception as exc:
                app.state.wiki_service.record_error(exc)
        auto_scheduler = None
        auto_service = getattr(app.state, "wiki_auto_service", None)
        if (
            auto_service is not None
            and auto_service.config.effective
            and start_auto_maintenance_scheduler is not False
        ):
            try:
                await asyncio.to_thread(auto_service.ensure_schema)
            except Exception as exc:
                auto_service.record_error(exc)
            if auto_service.schema_ready:
                auto_scheduler = WikiAutoMaintenanceScheduler(auto_service)
                auto_scheduler.start()
        try:
            await asyncio.to_thread(refresh_index, True)
        except Exception:
            pass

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
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await cleanup_task
            if auto_scheduler is not None:
                await auto_scheduler.stop()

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
    app.state.link_graph = link_graph or LinkGraph(
        cache_ttl=app.state.settings.index_cache_ttl
    )
    app.state.canonical_path = canonical_path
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
    if wiki_service is None:
        wiki_service = WikiService(
            app.state.settings,
            store=wiki_store,
            source_provider=wiki_source_provider,
            llm=llm,
            writer=wiki_writer,
            canonical_path=(
                wiki_canonical_path
                if wiki_canonical_path is not None
                else canonical_path
            ),
        )
    app.state.wiki_service = wiki_service
    app.state.wiki_store = wiki_service.store
    if wiki_query_service is not None:
        app.state.wiki_index = wiki_query_service.wiki_index
        app.state.wiki_query = wiki_query_service
    else:
        def fetch_published_wiki_pages():
            return app.state.wiki_service.store.list_pages(status="published")

        app.state.wiki_index = wiki_index or WikiIndex(
            fetch_published_wiki_pages,
            cache_ttl=app.state.settings.index_cache_ttl,
            space_slug=app.state.settings.llm_wiki_space,
            secrets=settings_secrets(app.state.settings),
        )
        app.state.wiki_query = WikiQueryService(
            app.state.settings, app.state.index, app.state.wiki_index
        )
    app.state.wiki_query_service = app.state.wiki_query
    if wiki_auto_service is None:
        wiki_auto_service = WikiAutoMaintenanceService(
            app.state.settings,
            wiki_service,
            on_publish=lambda: refresh_wiki_query_index(True),
        )
    app.state.wiki_auto_service = wiki_auto_service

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

    def healthz_payload(request: Request) -> dict:
        idx: DocumentIndex = request.app.state.index
        links: LinkGraph = request.app.state.link_graph
        decisions = load_canonical_decisions(request.app.state.canonical_path)
        try:
            llm_wiki = request.app.state.wiki_service.health()
        except Exception as exc:
            llm_wiki = {
                "enabled": bool(request.app.state.settings.llm_wiki_enabled),
                "prompt_version": request.app.state.settings.llm_wiki_prompt_version,
                "schema_ready": False,
                "counts": {},
                "human_conflict": 0,
                "credentials_configured": False,
                "last_error": sanitize_error_text(exc),
            }
        return {
            "ok": True,
            "built": idx.health.last_success_at,
            "chunks": idx.health.chunk_count,
            "index": {
                "ready": idx.health.ready,
                "pages": idx.health.page_count,
                "chunks": idx.health.chunk_count,
                "error": idx.health.last_error,
            },
            "links": links.health_dict(),
            "wiki": decisions.to_health_dict(),
            "llm_wiki": llm_wiki,
            "wiki_query": wiki_query_health(request),
            "wiki_auto_maintenance": wiki_auto_health(request),
            "langfuse": request.app.state.observability.health(),
        }

    def wiki_auto_health(request: Request) -> dict:
        settings = request.app.state.settings
        service = getattr(request.app.state, "wiki_auto_service", None)
        if service is not None:
            try:
                return service.health_status()
            except Exception as exc:
                error = sanitize_error_text(exc)
                settings_auto = bool(settings.llm_wiki_auto_maintenance)
                effective = bool(
                    settings.llm_wiki_enabled and settings.llm_wiki_auto_maintenance
                )
                return {
                    "configured": settings_auto,
                    "enabled": effective,
                    "effective": effective,
                    "scheduler_running": False,
                    "status": "error" if effective else "disabled",
                    "schema_ready": False,
                    "current_cycle": None,
                    "latest_cycle_report": None,
                    "queue": {
                        "pending": 0,
                        "applying": 0,
                        "failed": 0,
                        "paused": 0,
                        "done": 0,
                        "paused_reasons": {},
                    },
                    "retries": 0,
                    "timeouts": 0,
                    "deferred": 0,
                    "llm": {
                        "calls": 0,
                        "tokens": 0,
                        "budget_max_calls": settings.llm_wiki_max_calls,
                        "budget_max_tokens": settings.llm_wiki_max_tokens,
                        "budget_exhausted": False,
                    },
                    "auto_publish": {
                        "enabled": bool(settings.llm_wiki_auto_publish),
                        "published": 0,
                        "skipped": 0,
                        "rolled_back": 0,
                    },
                    "comments_soft_edge": "not_implemented",
                    "last_error": error,
                }
        return {
            "configured": bool(settings.llm_wiki_auto_maintenance),
            "enabled": False,
            "effective": False,
            "scheduler_running": False,
            "status": "disabled",
            "schema_ready": False,
            "current_cycle": None,
            "latest_cycle_report": None,
            "queue": {
                "pending": 0,
                "applying": 0,
                "failed": 0,
                "paused": 0,
                "done": 0,
                "paused_reasons": {},
            },
            "retries": 0,
            "timeouts": 0,
            "deferred": 0,
            "llm": {
                "calls": 0,
                "tokens": 0,
                "budget_max_calls": settings.llm_wiki_max_calls,
                "budget_max_tokens": settings.llm_wiki_max_tokens,
                "budget_exhausted": False,
            },
            "auto_publish": {
                "enabled": bool(settings.llm_wiki_auto_publish),
                "published": 0,
                "skipped": 0,
                "rolled_back": 0,
            },
            "comments_soft_edge": "not_implemented",
            "last_error": "",
        }

    def wiki_query_health(request: Request) -> dict:
        try:
            return request.app.state.wiki_query.status()
        except Exception as exc:
            settings = request.app.state.settings
            mode = effective_query_mode(settings)
            return {
                "configured_mode": normalize_query_mode(
                    settings.llm_wiki_query_mode
                ),
                "effective_mode": mode,
                "experimental": mode == "wiki_only",
                "source_excludes_wiki": mode != "off",
                "index": {
                    "ready": False,
                    "pages": 0,
                    "chunks": 0,
                    "error": request.app.state.wiki_service._safe(exc),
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

    @app.get("/ai/healthz")
    async def ai_healthz(request: Request):
        return healthz_payload(request)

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
            "links": request.app.state.link_graph.health_dict(),
            "wiki_query": wiki_query_health(request),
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
        query_service = request.app.state.wiki_query
        query_mode = query_service.mode
        allowed_page_ids = allowed_page_ids_for_user(
            settings.database_url, user.user_id, user.workspace_id, user.role
        )

        def related_provider(page_id: str):
            try:
                return request.app.state.link_graph.related(page_id, allowed_page_ids)
            except Exception:
                return []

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
            query_service.search(
                query,
                allowed_page_ids=allowed_page_ids,
                related_provider=related_provider,
            )
            if query
            else []
        )
        base_system_prompt = "你是 Docmost 团队文档平台的 AI 助教。"
        if query_mode != "off":
            base_system_prompt = system_prompt_for_mode(query_mode)
        if not hits:
            base_messages = [{"role": "system", "content": base_system_prompt}]
            initial_messages = base_messages + [{"role": "user", "content": query}]
        else:
            initial_messages = build_messages(
                query, hits, page_context, history, query_mode=query_mode
            )
        # Keep context even when only the current page is available.
        if not hits and page_context:
            initial_messages = [
                {"role": "system", "content": base_system_prompt},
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
                        for hit in query_service.search(
                            query or q or body.message.strip(),
                            allowed_page_ids=allowed_page_ids,
                            related_provider=related_provider,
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

    def require_wiki_admin(user: AuthUser) -> None:
        if not user.is_admin:
            raise HTTPException(status_code=403, detail="Admin role required")

    def wiki_error_status(exc: WikiError) -> int:
        if isinstance(exc, WikiNotFoundError):
            return 404
        if isinstance(exc, WikiRootNotFoundError):
            return 409
        if isinstance(exc, HumanConflictError):
            return 409
        if isinstance(exc, CycleRunningError):
            return 409
        if isinstance(exc, SuggestionConflictError):
            return 409
        if isinstance(exc, WikiDisabledError):
            return 409
        if isinstance(exc, WikiCredentialsError):
            return 409
        if isinstance(exc, BudgetExhaustedError):
            return 429
        if isinstance(exc, DocmostWikiError):
            return 502
        if isinstance(exc, ApprovalRequiredError):
            return 400
        return 400

    async def run_wiki(request: Request, func, *args, **kwargs):
        try:
            return await asyncio.to_thread(func, *args, **kwargs)
        except WikiError as exc:
            detail = request_safe_error(request, exc)
            raise HTTPException(
                status_code=wiki_error_status(exc), detail=detail
            ) from exc

    def request_safe_error(request: Request, exc: Exception) -> str:
        service = request.app.state.wiki_service
        return service._safe(exc)

    @app.get("/ai/wiki/status")
    async def wiki_status(
        request: Request, user: AuthUser = Depends(get_current_user)
    ):
        require_wiki_admin(user)
        return await run_wiki(request,request.app.state.wiki_service.health)

    @app.get("/ai/wiki/auto-maintenance/status")
    async def wiki_auto_status(
        request: Request, user: AuthUser = Depends(get_current_user)
    ):
        require_wiki_admin(user)
        return await run_wiki(
            request, request.app.state.wiki_auto_service.admin_status
        )

    @app.get("/ai/wiki/auto-maintenance/cycles")
    async def wiki_auto_cycles(
        request: Request,
        limit: int = 20,
        user: AuthUser = Depends(get_current_user),
    ):
        require_wiki_admin(user)
        cycles = await run_wiki(
            request, request.app.state.wiki_auto_service.list_cycles, limit
        )
        return {"cycles": cycles}

    @app.get("/ai/wiki/auto-maintenance/queue")
    async def wiki_auto_queue(
        request: Request,
        status: str | None = None,
        user: AuthUser = Depends(get_current_user),
    ):
        require_wiki_admin(user)
        return await run_wiki(
            request, request.app.state.wiki_auto_service.list_queue, status=status
        )

    @app.get("/ai/wiki/auto-maintenance/topics")
    async def wiki_auto_topics(
        request: Request,
        limit: int = 100,
        user: AuthUser = Depends(get_current_user),
    ):
        require_wiki_admin(user)
        topics = await run_wiki(
            request, request.app.state.wiki_auto_service.list_topics, limit
        )
        return {"topics": topics}

    @app.get("/ai/wiki/auto-maintenance/organizer/suggestions")
    async def wiki_auto_organizer_suggestions(
        request: Request, user: AuthUser = Depends(get_current_user)
    ):
        require_wiki_admin(user)
        suggestions = await run_wiki(
            request,
            request.app.state.wiki_auto_service.list_organizer_suggestions,
        )
        return {"suggestions": suggestions}

    @app.post("/ai/wiki/auto-maintenance/run")
    async def wiki_auto_run(
        request: Request, user: AuthUser = Depends(get_current_user)
    ):
        require_wiki_admin(user)
        actor = user.email or user.user_id
        auto = request.app.state.wiki_auto_service
        try:
            result = await asyncio.to_thread(
                auto.run_cycle,
                trigger="manual",
                actor=actor,
                raise_if_busy=True,
            )
        except WikiError as exc:
            raise HTTPException(
                status_code=wiki_error_status(exc),
                detail=request_safe_error(request, exc),
            ) from exc
        if (result.get("auto_publish") or {}).get("published"):
            await asyncio.to_thread(refresh_wiki_query_index, True)
        return result

    @app.post("/ai/wiki/auto-maintenance/organizer/suggestions/{suggestion_id}/apply")
    async def wiki_auto_organizer_apply(
        suggestion_id: str,
        request: Request,
        body: dict | None = None,
        user: AuthUser = Depends(get_current_user),
    ):
        require_wiki_admin(user)
        if not isinstance(body, dict) or body.get("approved") is not True:
            raise HTTPException(
                status_code=400,
                detail="explicit approval required: approved=true",
            )
        actor = user.email or user.user_id
        auto = request.app.state.wiki_auto_service
        try:
            result = await asyncio.to_thread(
                auto.apply_organizer_suggestion,
                suggestion_id,
                approved=True,
                actor=actor,
            )
        except WikiError as exc:
            raise HTTPException(
                status_code=wiki_error_status(exc),
                detail=request_safe_error(request, exc),
            ) from exc
        if (
            result.get("type") == "index_consistency"
            and result.get("status") == "applied"
        ):
            await asyncio.to_thread(refresh_wiki_query_index, True)
        return result

    @app.post("/ai/wiki/sync-sources")
    @app.post("/ai/wiki/sync")
    async def wiki_sync_sources(
        request: Request, user: AuthUser = Depends(get_current_user)
    ):
        require_wiki_admin(user)
        return await run_wiki(request,request.app.state.wiki_service.sync_sources)

    @app.get("/ai/wiki/drafts")
    async def wiki_list_drafts(
        request: Request,
        status: str | None = None,
        user: AuthUser = Depends(get_current_user),
    ):
        require_wiki_admin(user)
        drafts = await run_wiki(request,
            request.app.state.wiki_service.list_drafts, status=status
        )
        return {"drafts": drafts}

    @app.post("/ai/wiki/generate")
    async def wiki_generate(
        body: WikiGenerateRequest,
        request: Request,
        user: AuthUser = Depends(get_current_user),
    ):
        require_wiki_admin(user)
        service = request.app.state.wiki_service
        if body.source_page_id and not body.topic:
            return await run_wiki(request,
                service.generate_source_summary,
                body.source_page_id,
                slug=body.slug,
                title=body.title,
            )
        if body.topic and not body.source_page_id:
            return await run_wiki(request,
                service.generate_topic,
                body.topic,
                page_type=body.page_type,
                slug=body.slug,
                title=body.title,
                source_page_ids=body.source_page_ids,
            )
        raise HTTPException(
            status_code=400,
            detail="source_page_id 与 topic 必须且只能指定一个",
        )

    @app.get("/ai/wiki/drafts/{page_id}/export")
    async def wiki_export_draft(
        page_id: str,
        request: Request,
        format: str = "json",
        user: AuthUser = Depends(get_current_user),
    ):
        require_wiki_admin(user)
        result = await run_wiki(request,
            request.app.state.wiki_service.export_draft, page_id, format
        )
        if format == "markdown":
            return {"format": "markdown", "content": result}
        return {"format": "json", "draft": result}

    @app.post("/ai/wiki/import")
    async def wiki_import_draft(
        body: dict,
        request: Request,
        user: AuthUser = Depends(get_current_user),
    ):
        require_wiki_admin(user)
        payload = body
        if isinstance(body.get("draft"), dict):
            payload = body["draft"]
        elif isinstance(body.get("payload"), dict):
            payload = body["payload"]
        actor = user.email or user.user_id
        summary = await run_wiki(request,
            request.app.state.wiki_service.import_draft, payload, actor=actor
        )
        return summary

    @app.post("/ai/wiki/drafts/{page_id}/revise")
    async def wiki_revise_draft(
        page_id: str,
        body: dict,
        request: Request,
        user: AuthUser = Depends(get_current_user),
    ):
        require_wiki_admin(user)
        payload = body
        if isinstance(body.get("draft"), dict):
            payload = body["draft"]
        elif isinstance(body.get("payload"), dict):
            payload = body["payload"]
        actor = user.email or user.user_id
        summary = await run_wiki(request,
            request.app.state.wiki_service.revise_draft,
            page_id,
            payload,
            actor=actor,
        )
        return summary

    @app.post("/ai/wiki/drafts/{page_id}/audit")
    async def wiki_audit_draft(
        page_id: str,
        request: Request,
        user: AuthUser = Depends(get_current_user),
    ):
        require_wiki_admin(user)
        return await run_wiki(request,
            request.app.state.wiki_service.audit_draft, page_id
        )

    @app.post("/ai/wiki/drafts/{page_id}/approve")
    async def wiki_approve_draft(
        page_id: str,
        request: Request,
        user: AuthUser = Depends(get_current_user),
    ):
        require_wiki_admin(user)
        actor = user.email or user.user_id
        return await run_wiki(request,
            request.app.state.wiki_service.approve_draft,
            page_id,
            actor=actor,
        )

    @app.post("/ai/wiki/publish")
    async def wiki_publish(
        body: WikiPublishRequest,
        request: Request,
        user: AuthUser = Depends(get_current_user),
    ):
        require_wiki_admin(user)
        page_ids = list(body.page_ids or [])
        if body.page_id and body.page_id not in page_ids:
            page_ids.append(body.page_id)
        actor = user.email or user.user_id
        result = await run_wiki(request,
            request.app.state.wiki_service.publish,
            page_ids,
            actor=actor,
        )
        await asyncio.to_thread(refresh_wiki_query_index, True)
        return result

    @app.post("/ai/wiki/drafts/{page_id}/rollback")
    async def wiki_rollback_draft(
        page_id: str,
        body: WikiRollbackRequest,
        request: Request,
        user: AuthUser = Depends(get_current_user),
    ):
        require_wiki_admin(user)
        actor = user.email or user.user_id
        result = await run_wiki(request,
            request.app.state.wiki_service.rollback,
            page_id,
            body.to_revision,
            actor=actor,
        )
        await asyncio.to_thread(refresh_wiki_query_index, True)
        return result

    @app.post("/ai/wiki/rollback")
    async def wiki_rollback_top(
        body: WikiTopRollbackRequest,
        request: Request,
        user: AuthUser = Depends(get_current_user),
    ):
        require_wiki_admin(user)
        actor = user.email or user.user_id
        result = await run_wiki(request,
            request.app.state.wiki_service.rollback,
            body.page_id,
            body.to_revision,
            actor=actor,
        )
        await asyncio.to_thread(refresh_wiki_query_index, True)
        return result

    return app


app = create_app()
