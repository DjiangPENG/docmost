import copy
import json
import re
import time
from pathlib import Path

import jwt
import psycopg
from fastapi.testclient import TestClient

from app.agent.prompt import (
    SYSTEM_PROMPT,
    build_context_block,
    build_messages,
    compose_answer,
    system_prompt_for_mode,
)
from app.agent.sse import parse_sse_events
from app.config import Settings
from app.links import LinkGraph
from app.main import create_app
from app.rag import DocumentIndex, PageDoc, SearchHit
from app.rag.source import fetch_pages_from_db
from app.sessions import MemorySessionStore
from app.wiki.query import (
    QUERY_MODES,
    WikiIndex,
    WikiQueryService,
    effective_query_mode,
    normalize_query_mode,
)
from app.wiki.service import WikiService
from app.wiki.store import (
    DraftCitation,
    DraftItem,
    MemoryWikiStore,
    WikiPage,
)

SECRET = "test-secret-with-at-least-32-characters"


def make_token(sub="u1", email="u1@example.com"):
    now = int(time.time())
    payload = {
        "sub": sub,
        "email": email,
        "workspaceId": "w1",
        "type": "access",
        "iss": "Docmost",
        "iat": now,
        "exp": now + 3600,
    }
    return jwt.encode(payload, SECRET, algorithm="HS256")


def auth_headers(sub="u1", email="u1@example.com"):
    token = make_token(sub=sub, email=email)
    return {"Authorization": f"Bearer {token}"}


def _settings(**overrides):
    values = {
        "app_secret": SECRET,
        "database_url": "",
        "llm_wiki_enabled": True,
        "llm_wiki_query_mode": "off",
        "llm_wiki_space": "general",
        "llm_wiki_root_title": "Wiki 知识库",
        "docmost_wiki_password": "wiki-secret-password",
    }
    values.update(overrides)
    return Settings(**values)


def _wiki_page(
    *,
    page_id="wiki-pub",
    title="Docker Wiki",
    summary="Docker 整理内容",
    item_text="Docker 使用镜像运行容器",
    quote="Docker 是一个容器化平台",
    page_type="source_summary",
    status="published",
    docmost_page_id="doc-pub",
    docmost_slug_id="slug-pub",
    published_at=100.0,
    updated_at=100.0,
    slug=None,
):
    return WikiPage(
        id=page_id,
        page_type=page_type,
        slug=slug or page_id,
        title=title,
        status=status,
        summary=summary,
        items=[
            DraftItem(
                id="i1",
                section="概述",
                text=item_text,
                side="left",
            )
        ],
        citations=[
            DraftCitation(
                id="c1",
                item_id="i1",
                source_page_id="s1",
                section="概述",
                quote=quote,
                verified=True,
            )
        ],
        source_page_ids=["s1"],
        docmost_page_id=docmost_page_id,
        docmost_slug_id=docmost_slug_id,
        docmost_space_id="space-1",
        published_at=published_at,
        updated_at=updated_at,
        created_at=updated_at,
    )


def _seed_store(store: MemoryWikiStore, pages: list[WikiPage]) -> MemoryWikiStore:
    for page in pages:
        created = store.create_draft(copy.deepcopy(page))
        if page.status == "published":
            store.mark_published(
                created.id,
                page.docmost_page_id or f"doc-{created.id}",
                page.docmost_slug_id or f"slug-{created.id}",
                page.docmost_space_id or "space-1",
                "published-hash",
                now=page.published_at or time.time(),
            )
        elif page.status == "approved":
            store.approve_draft(created.id, "approved-hash", "reviewer")
        elif page.status == "archived":
            store.set_status(created.id, "archived")
    return store


def _source_index(pages: list[PageDoc]) -> DocumentIndex:
    index = DocumentIndex()
    index.rebuild(pages)
    return index


def _source_pages(count: int, prefix="源 Docker", page_prefix="p") -> list[PageDoc]:
    return [
        PageDoc(
            id=f"{page_prefix}{i}",
            title=f"{prefix} {i}",
            content=f"{prefix} 原始文档片段 {i} Docker",
            workspace_id="w1",
            space_id="space-1",
            url=f"/s/general/p/{page_prefix}{i}",
        )
        for i in range(count)
    ]


def _wiki_index(pages: list[WikiPage], **kwargs) -> WikiIndex:
    index = WikiIndex(lambda: pages, space_slug="general", **kwargs)
    index.refresh(force=True, now=100.0)
    return index


def _multi_wiki_pages(count: int) -> list[WikiPage]:
    return [
        _wiki_page(
            page_id=f"wiki-{i}",
            title=f"Docker Wiki {i}",
            summary=f"Docker 整理内容 {i}",
            item_text=f"Docker 整理条目 {i}",
            quote=f"Docker 引用 {i}",
            docmost_page_id=f"w{i}",
            docmost_slug_id=f"slug-w{i}",
            updated_at=100.0 + i,
            published_at=100.0 + i,
        )
        for i in range(count)
    ]


def test_query_mode_normalization_and_effective_boundary(monkeypatch):
    assert QUERY_MODES == ("off", "prefer", "wiki_only", "fallback")
    assert normalize_query_mode(" OFF ") == "off"
    assert normalize_query_mode("Prefer") == "prefer"
    assert normalize_query_mode("wiki_only") == "wiki_only"
    assert normalize_query_mode("fallback") == "fallback"
    assert normalize_query_mode("bogus") == "off"
    assert normalize_query_mode(None) == "off"

    assert effective_query_mode(Settings()) == "off"
    assert (
        effective_query_mode(
            Settings(llm_wiki_enabled=False, llm_wiki_query_mode="prefer")
        )
        == "off"
    )
    assert (
        effective_query_mode(
            Settings(llm_wiki_enabled=True, llm_wiki_query_mode=" Prefer ")
        )
        == "prefer"
    )
    assert (
        effective_query_mode(
            Settings(llm_wiki_enabled=True, llm_wiki_query_mode="bad")
        )
        == "off"
    )
    # enabled=true + off is the explicit compatibility boundary
    assert (
        effective_query_mode(
            Settings(llm_wiki_enabled=True, llm_wiki_query_mode="off")
        )
        == "off"
    )

    monkeypatch.setenv("LLM_WIKI_ENABLED", "true")
    monkeypatch.setenv("LLM_WIKI_QUERY_MODE", "fallback")
    parsed = Settings.from_env()
    assert parsed.llm_wiki_enabled is True
    assert parsed.llm_wiki_query_mode == "fallback"
    assert effective_query_mode(parsed) == "fallback"

    disabled = WikiQueryService(
        _settings(llm_wiki_enabled=False, llm_wiki_query_mode="prefer"),
        _source_index([]),
        _wiki_index([]),
    )
    status = disabled.status()
    assert status["configured_mode"] == "prefer"
    assert status["effective_mode"] == "off"
    assert status["experimental"] is False
    assert status["source_excludes_wiki"] is False
    assert set(status["index"]) == {"ready", "pages", "chunks", "error"}


def test_wiki_index_indexes_only_published_and_supports_refresh():
    pages = [
        _wiki_page(),
        _wiki_page(
            page_id="wiki-draft",
            title="秘密草稿",
            summary="秘密草稿术语只存在草稿",
            item_text="秘密草稿术语",
            quote="草稿引用",
            status="draft",
            docmost_page_id="doc-draft",
        ),
        _wiki_page(
            page_id="wiki-approved",
            title="已批准秘密",
            summary="已批准未发布术语",
            item_text="已批准未发布术语",
            quote="批准引用",
            status="approved",
            docmost_page_id="doc-approved",
        ),
        _wiki_page(
            page_id="wiki-archived",
            title="归档秘密",
            summary="归档秘密术语",
            item_text="归档秘密术语",
            quote="归档引用",
            status="archived",
            docmost_page_id="doc-archived",
        ),
    ]
    index = WikiIndex(lambda: pages, space_slug="general")
    assert index.health.ready is False
    assert index.health.page_count == 0

    assert index.refresh(force=True, now=100.0) is True
    assert index.health.ready is True
    assert index.health.page_count == 1
    assert index.health.chunk_count >= 1

    assert index.search("秘密草稿术语") == []
    assert index.search("已批准未发布术语") == []
    assert index.search("归档秘密术语") == []

    hits = index.search("Docker")
    assert hits
    hit = hits[0]
    assert hit.source == "wiki"
    assert hit.page_id == "doc-pub"
    assert hit.page_type == "source_summary"
    assert hit.wiki_page_id == "wiki-pub"
    assert hit.url == "/s/general/p/slug-pub"
    combined_text = "\n".join(item.text for item in hits)
    assert "Docker 使用镜像运行容器" in combined_text
    assert "Docker 是一个容器化平台" in combined_text
    source = hit.to_source()
    assert set(source) == {
        "page_id",
        "title",
        "section_path",
        "url",
        "source",
        "page_type",
        "wiki_page_id",
    }
    assert source["source"] == "wiki"

    # TTL behavior and removal of unpublished pages on refresh
    assert index.refresh(now=150.0) is False
    assert index.refresh(now=230.0) is True
    pages[:] = [pages[1]]  # only draft remains
    assert index.refresh(force=True, now=300.0) is True
    assert index.health.page_count == 0
    assert index.search("Docker") == []


def test_wiki_index_errors_are_isolated_and_sanitized():
    def failing_fetch():
        raise RuntimeError(
            "database down password=topsecret sk-abcdefghijklmnop"
        )

    index = WikiIndex(failing_fetch, secrets=("topsecret",))
    assert index.refresh(force=True, now=100.0) is False
    assert index.health.ready is False
    error = index.health_dict()["error"]
    assert "[REDACTED]" in error
    assert "topsecret" not in error
    assert "sk-abcdefghijklmnop" not in error
    assert index.search("Docker") == []

    working = _wiki_index([_wiki_page()], secrets=("topsecret",))
    assert working.search("Docker")

    def broken_search(*args, **kwargs):
        raise RuntimeError("search failed password=topsecret")

    working._doc_index.search = broken_search
    assert working.search("Docker") == []
    assert working.health.ready is False
    assert "topsecret" not in working.health_dict()["error"]
    assert "[REDACTED]" in working.health_dict()["error"]


def test_router_off_wiki_only_and_fallback_modes():
    wiki_index = _wiki_index([_wiki_page()])
    source = _source_index(_source_pages(2))
    off_settings = _settings(llm_wiki_query_mode="off")
    off_service = WikiQueryService(off_settings, source, wiki_index)
    off_hits = off_service.search("Docker")
    assert off_hits
    assert all(hit.source != "wiki" for hit in off_hits)
    assert {hit.page_id for hit in off_hits} == {"p0", "p1"}
    assert off_service.status()["experimental"] is False
    assert off_service.status()["source_excludes_wiki"] is False

    called = {"wiki": 0}
    original_off_wiki_search = wiki_index.search

    def counting_wiki_search(*args, **kwargs):
        called["wiki"] += 1
        return original_off_wiki_search(*args, **kwargs)

    wiki_index.search = counting_wiki_search
    off_hits = off_service.search("Docker")
    assert called["wiki"] == 0
    assert off_hits

    # wiki_only never consults the source index
    wiki_only_service = WikiQueryService(
        _settings(llm_wiki_query_mode="wiki_only"), source, wiki_index
    )
    source_calls = {"count": 0}
    original_source_search = source.search

    def counting_source_search(*args, **kwargs):
        source_calls["count"] += 1
        return original_source_search(*args, **kwargs)

    source.search = counting_source_search
    wiki_only_hits = wiki_only_service.search("Docker")
    assert wiki_only_hits
    assert all(hit.source == "wiki" for hit in wiki_only_hits)
    assert source_calls["count"] == 0
    assert wiki_only_service.status()["experimental"] is True
    assert wiki_only_service.status()["source_excludes_wiki"] is True
    assert wiki_only_service.search("完全不存在词") == []
    assert source_calls["count"] == 0

    # fallback uses wiki hit first; source only on wiki miss
    source.search = original_source_search
    source_calls["count"] = 0
    source.search = counting_source_search
    fallback_service = WikiQueryService(
        _settings(llm_wiki_query_mode="fallback"), source, wiki_index
    )
    fallback_hit = fallback_service.search("Docker")
    assert fallback_hit and all(hit.source == "wiki" for hit in fallback_hit)
    assert source_calls["count"] == 0

    fallback_miss = fallback_service.search("原始文档片段")
    assert source_calls["count"] == 1
    assert fallback_miss and all(hit.source != "wiki" for hit in fallback_miss)


def test_router_prefer_order_quota_fill_and_permissions():
    wiki_pages = _multi_wiki_pages(10)
    source_pages = _source_pages(10)
    wiki_index = _wiki_index(wiki_pages)
    source_index = _source_index(source_pages)
    service = WikiQueryService(
        _settings(llm_wiki_query_mode="prefer"), source_index, wiki_index
    )

    hits = service.search("Docker", top_k=8)
    assert len(hits) == 8
    wikis = [hit for hit in hits if hit.source == "wiki"]
    sources = [hit for hit in hits if hit.source != "wiki"]
    assert len(wikis) == 4
    assert len(sources) == 4
    assert [hit.source for hit in hits[:4]] == ["wiki"] * 4
    assert all(hit.source != "wiki" for hit in hits[4:])
    assert {hit.page_id for hit in sources} <= {f"p{i}" for i in range(10)}
    assert {hit.page_id for hit in wikis} <= {f"w{i}" for i in range(10)}

    # Side fills remaining capacity when the other side is empty
    wiki_only_source = WikiQueryService(
        _settings(llm_wiki_query_mode="prefer"),
        _source_index([]),
        wiki_index,
    )
    filled = wiki_only_source.search("Docker", top_k=8)
    assert len(filled) == 8
    assert all(hit.source == "wiki" for hit in filled)

    sparse_wiki = WikiQueryService(
        _settings(llm_wiki_query_mode="prefer"),
        source_index,
        _wiki_index(
            [
                _wiki_page(
                    summary="",
                    item_text="Docker 单块整理条目",
                    quote="Docker 单块引用",
                )
            ]
        ),
    )
    sparse = sparse_wiki.search("Docker", top_k=8)
    assert len(sparse) == 8
    assert sparse[0].source == "wiki"
    assert len([hit for hit in sparse if hit.source == "wiki"]) == 1
    assert len([hit for hit in sparse if hit.source != "wiki"]) == 7

    # Both sides represented and total capacity filled when one side is sparse
    limited_source = WikiQueryService(
        _settings(llm_wiki_query_mode="prefer"),
        _source_index(source_pages[:2]),
        wiki_index,
    )
    limited = limited_source.search("Docker", top_k=8)
    assert len(limited) == 8
    assert limited[0].source == "wiki"
    assert any(hit.source != "wiki" for hit in limited)
    assert [hit.source for hit in limited[:6]] == ["wiki"] * 6

    # Permission filter applies to both indexes
    allowed = service.search("Docker", top_k=8, allowed_page_ids={"w1", "p2"})
    assert allowed
    assert {hit.page_id for hit in allowed} == {"w1", "p2"}
    assert allowed[0].source == "wiki"
    assert any(hit.source != "wiki" for hit in allowed)
    assert all(hit.page_id not in {"w0", "p0", "w2"} for hit in allowed)

    only_source_allowed = service.search(
        "Docker", top_k=8, allowed_page_ids={"p3"}
    )
    assert only_source_allowed
    assert {hit.page_id for hit in only_source_allowed} == {"p3"}
    assert all(hit.source != "wiki" for hit in only_source_allowed)

    only_wiki_allowed = service.search(
        "Docker", top_k=8, allowed_page_ids={"w2"}
    )
    assert only_wiki_allowed
    assert {hit.page_id for hit in only_wiki_allowed} == {"w2"}
    assert all(hit.source == "wiki" for hit in only_wiki_allowed)


def test_router_degrades_when_wiki_index_fails():
    source = _source_index(_source_pages(2))
    wiki_index = _wiki_index([_wiki_page()], secrets=("topsecret",))

    def broken_search(*args, **kwargs):
        raise RuntimeError("wiki search broken password=topsecret")

    wiki_index.search = broken_search
    prefer = WikiQueryService(
        _settings(llm_wiki_query_mode="prefer"), source, wiki_index
    )
    hits = prefer.search("Docker")
    assert hits and all(hit.source != "wiki" for hit in hits)
    assert wiki_index.health.ready is False
    assert "topsecret" not in wiki_index.health_dict()["error"]
    assert "[REDACTED]" in wiki_index.health_dict()["error"]

    fallback = WikiQueryService(
        _settings(llm_wiki_query_mode="fallback"), source, wiki_index
    )
    hits = fallback.search("Docker")
    assert hits and all(hit.source != "wiki" for hit in hits)

    wiki_only = WikiQueryService(
        _settings(llm_wiki_query_mode="wiki_only"), source, wiki_index
    )
    assert wiki_only.search("Docker") == []


def test_prompt_sections_sources_and_off_compatibility():
    local_hit = SearchHit(
        page_id="p1",
        title="入职指南",
        section_path="入职指南 › 概述",
        url="/s/general/p/p1",
        text="原始文档片段",
        score=1.0,
        source="local",
    )
    wiki_hit = SearchHit(
        page_id="doc-wiki",
        title="Docker Wiki",
        section_path="Docker Wiki › 概述",
        url="/s/general/p/slug-wiki",
        text="Wiki 整理内容",
        score=2.0,
        source="wiki",
        page_type="source_summary",
        wiki_page_id="wiki-1",
    )

    off_block = build_context_block([local_hit])
    assert off_block == (
        "检索到的文档片段:\n"
        "[1] 入职指南 › 概述 (/s/general/p/p1)\n原始文档片段"
    )
    off_messages = build_messages("问题", [local_hit])
    assert off_messages[0]["content"] == SYSTEM_PROMPT
    assert off_messages[-1]["content"].endswith(off_block)
    assert local_hit.to_source() == {
        "page_id": "p1",
        "title": "入职指南",
        "section_path": "入职指南 › 概述",
        "url": "/s/general/p/p1",
    }

    prefer_block = build_context_block([local_hit, wiki_hit], query_mode="prefer")
    assert prefer_block.index("Wiki 整理内容（优先参考）:") < prefer_block.index(
        "原始文档片段:"
    )
    assert "[W1] Docker Wiki › 概述" in prefer_block
    assert "[D1] 入职指南 › 概述" in prefer_block
    assert "Wiki 元数据：" in prefer_block
    assert "type=source_summary" in prefer_block
    assert "wiki_page_id=wiki-1" in prefer_block

    prefer_messages = build_messages(
        "问题", [local_hit, wiki_hit], query_mode="prefer"
    )
    assert prefer_messages[0]["content"].startswith(SYSTEM_PROMPT)
    assert "Wiki 整理内容" in prefer_messages[0]["content"]
    assert "wiki_only" in system_prompt_for_mode("wiki_only")
    assert "实验" in system_prompt_for_mode("wiki_only")
    assert system_prompt_for_mode("off") == SYSTEM_PROMPT

    wiki_only_block = build_context_block([wiki_hit], query_mode="wiki_only")
    assert "Wiki 整理内容（优先参考）:" in wiki_only_block
    assert "原始文档片段:" not in wiki_only_block

    captured = {}

    def generate(messages):
        captured["messages"] = messages
        return "答案"

    result = compose_answer(
        "问题",
        [wiki_hit, local_hit],
        generate,
        query_mode="prefer",
    )
    assert result.status == "answered"
    assert result.sources[0]["source"] == "wiki"
    assert result.sources[0]["page_type"] == "source_summary"
    assert result.sources[0]["wiki_page_id"] == "wiki-1"
    assert "source" not in result.sources[1]
    assert "Wiki 整理内容（优先参考）:" in captured["messages"][-1]["content"]
    assert "原始文档片段:" in captured["messages"][-1]["content"]


def test_fetch_pages_from_db_excludes_wiki_subtree_and_is_read_only(monkeypatch):
    executed = []
    rows = [
        ("root", "Wiki 知识库", "root body", None, "w1", "sp1", "general", "root-slug", 100.0, ""),
        ("child", "子页", "child body", None, "w1", "sp1", "general", "child-slug", 101.0, "root"),
        ("grand", "孙页", "grand body", None, "w1", "sp1", "general", "grand-slug", 102.0, "child"),
        ("other", "普通文档", "other body", None, "w1", "sp1", "general", "other-slug", 103.0, ""),
        ("other-root", "Wiki 知识库", "other space root", None, "w1", "sp2", "other", "or-slug", 104.0, ""),
        ("other-child", "其他子页", "other child", None, "w1", "sp2", "other", "oc-slug", 105.0, "other-root"),
    ]

    class FakeCursor:
        def __init__(self):
            self.sql = ""

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def execute(self, sql, params=None):
            self.sql = sql
            executed.append(sql)

        def fetchall(self):
            if "parent_page_id" in self.sql:
                return list(rows)
            return [row[:9] for row in rows]

    class FakeConnection:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def cursor(self):
            return FakeCursor()

    monkeypatch.setattr(psycopg, "connect", lambda url: FakeConnection())

    pages = fetch_pages_from_db("postgresql://stub", exclude_wiki=("Wiki 知识库", "general"))
    assert [page.id for page in pages] == ["other", "other-root", "other-child"]
    assert pages[0].url == "/s/general/p/other-slug"
    assert pages[0].content == "other body"
    assert len(executed) == 1
    sql = executed[0].strip().upper()
    assert sql.startswith("SELECT")
    for keyword in ("INSERT", "UPDATE", "DELETE", "CREATE", "DROP", "ALTER"):
        assert not re.search(rf"\b{keyword}\b", sql)

    # Swapped tuple order is tolerated as well
    swapped = fetch_pages_from_db("postgresql://stub", exclude_wiki=("general", "Wiki 知识库"))
    assert [page.id for page in swapped] == ["other", "other-root", "other-child"]

    executed.clear()
    unfiltered = fetch_pages_from_db("postgresql://stub")
    assert [page.id for page in unfiltered] == [row[0] for row in rows]
    assert len(executed) == 1
    assert "parent_page_id" not in executed[0]
    old_sql = executed[0].strip().upper()
    assert old_sql.startswith("SELECT")
    for keyword in ("INSERT", "UPDATE", "DELETE", "CREATE", "DROP", "ALTER"):
        assert not re.search(rf"\b{keyword}\b", old_sql)


def test_app_chat_prefer_context_and_search_docs_consistency():
    store = _seed_store(MemoryWikiStore(), [_wiki_page()])
    source = _source_index(
        [
            PageDoc(
                id="p1",
                title="原始 Docker 文档",
                content="Docker 原始文档片段",
                workspace_id="w1",
                space_id="space-1",
                url="/s/general/p/p1",
            )
        ]
    )
    captured = []

    def llm(messages, tool_specs, thinking_level):
        captured.append(copy.deepcopy(messages))
        if not any(message.get("role") == "tool" for message in messages):
            return {
                "content": "",
                "tool_calls": [
                    {
                        "id": "c1",
                        "name": "search_docs",
                        "arguments": {"query": "Docker"},
                    }
                ],
            }
        return {"content": "基于 Wiki 整理内容与原始文档回答"}

    settings = _settings(llm_wiki_query_mode="prefer")
    app = create_app(
        settings=settings,
        role_resolver=lambda uid, wid: "owner",
        index=source,
        session_store=MemorySessionStore(),
        llm=llm,
        wiki_store=store,
        link_graph=LinkGraph(),
    )
    with TestClient(app) as client:
        resp = client.post(
            "/ai/chat",
            json={"message": "Docker 是什么"},
            headers=auth_headers(),
        )
        assert resp.status_code == 200
        events = parse_sse_events(resp.text)
        assert events[0][0] == "meta"
        assert events[-1][0] == "done"
        assert any(event == "tool_result" for event, _ in events)

    assert len(captured) >= 2
    initial = captured[0]
    assert "Wiki 整理内容" in initial[0]["content"]
    user_context = initial[-1]["content"]
    assert "Wiki 整理内容（优先参考）:" in user_context
    assert "原始文档片段:" in user_context
    assert "[W1]" in user_context
    assert "[D1]" in user_context
    assert user_context.index("Wiki 整理内容（优先参考）:") < user_context.index(
        "原始文档片段:"
    )
    assert "Docker Wiki" in user_context
    assert "原始 Docker 文档" in user_context

    tool_messages = [m for m in captured[1] if m.get("role") == "tool"]
    assert tool_messages
    payload = json.loads(tool_messages[-1]["content"])
    assert payload["ok"] is True
    sources = payload["result"]
    assert sources[0]["source"] == "wiki"
    assert sources[0]["page_type"] == "source_summary"
    assert sources[0]["wiki_page_id"] == "wiki-pub"
    assert sources[0]["page_id"] == "doc-pub"
    local_sources = [s for s in sources if s.get("source") != "wiki"]
    assert local_sources and "source" not in local_sources[0]
    assert sources[0]["title"] == "Docker Wiki"


def test_app_chat_prefer_permission_filters_both_indexes(monkeypatch):
    store = _seed_store(MemoryWikiStore(), [_wiki_page()])
    source = _source_index(
        [
            PageDoc(
                id="p1",
                title="原始 Docker 文档",
                content="Docker 原始文档片段",
                workspace_id="w1",
                space_id="space-1",
                url="/s/general/p/p1",
            )
        ]
    )
    allowed = {"p1"}
    monkeypatch.setattr(
        "app.main.allowed_page_ids_for_user",
        lambda database_url, user_id, workspace_id, role: set(allowed),
    )
    seen = []

    def llm(messages, tool_specs, thinking_level):
        seen.append(copy.deepcopy(messages))
        return {"content": "回答"}

    app = create_app(
        settings=_settings(llm_wiki_query_mode="prefer"),
        role_resolver=lambda uid, wid: "owner",
        index=source,
        session_store=MemorySessionStore(),
        llm=llm,
        wiki_store=store,
        link_graph=LinkGraph(),
    )
    with TestClient(app) as client:
        resp = client.post(
            "/ai/chat", json={"message": "Docker 是什么"}, headers=auth_headers()
        )
        assert resp.status_code == 200
        assert parse_sse_events(resp.text)[-1][0] == "done"
        user_context = seen[0][-1]["content"]
        assert "原始文档片段:" in user_context
        assert "Wiki 整理内容" not in user_context
        assert "Docker Wiki" not in user_context

        allowed.clear()
        allowed.add("doc-pub")
        resp = client.post(
            "/ai/chat", json={"message": "Docker 是什么"}, headers=auth_headers()
        )
        assert resp.status_code == 200
        user_context = seen[-1][-1]["content"]
        assert "Wiki 整理内容（优先参考）:" in user_context
        assert "原始文档片段:" not in user_context
        assert "原始 Docker 文档" not in user_context


def test_app_off_compatibility_health_and_wiki_only_experimental():
    wiki_store = _seed_store(MemoryWikiStore(), [_wiki_page()])
    source = _source_index(
        [
            PageDoc(
                id="p1",
                title="原始 Docker 文档",
                content="Docker 原始文档片段",
                workspace_id="w1",
                space_id="space-1",
                url="/s/general/p/p1",
            )
        ]
    )
    seen = []

    def llm(messages, tool_specs, thinking_level):
        seen.append(copy.deepcopy(messages))
        return {"content": "回答"}

    off_app = create_app(
        settings=_settings(llm_wiki_enabled=True, llm_wiki_query_mode="off"),
        role_resolver=lambda uid, wid: "owner",
        index=source,
        session_store=MemorySessionStore(),
        llm=llm,
        wiki_store=wiki_store,
        link_graph=LinkGraph(),
    )
    with TestClient(off_app) as client:
        resp = client.post(
            "/ai/chat", json={"message": "Docker 是什么"}, headers=auth_headers()
        )
        assert resp.status_code == 200
        assert seen
        assert seen[-1][0]["content"] == SYSTEM_PROMPT
        user_context = seen[-1][-1]["content"]
        assert "检索到的文档片段:" in user_context
        assert "Wiki 整理内容" not in user_context
        assert "Docker Wiki" not in user_context

        health = client.get("/ai/healthz").json()
        assert set(health["wiki_query"]) == {
            "configured_mode",
            "effective_mode",
            "experimental",
            "source_excludes_wiki",
            "index",
        }
        assert health["wiki_query"]["configured_mode"] == "off"
        assert health["wiki_query"]["effective_mode"] == "off"
        assert health["wiki_query"]["experimental"] is False
        assert health["wiki_query"]["source_excludes_wiki"] is False
        assert health["wiki_query"]["index"] == {
            "ready": False,
            "pages": 0,
            "chunks": 0,
            "error": "",
        }
        assert set(health["llm_wiki"]) == {
            "enabled",
            "prompt_version",
            "schema_ready",
            "counts",
            "human_conflict",
            "credentials_configured",
            "last_error",
        }
        for path in ("/health", "/ai/health"):
            legacy = client.get(path).json()
            assert set(legacy) == {"status", "service", "observability", "index"}

    seen.clear()
    wiki_only_app = create_app(
        settings=_settings(llm_wiki_enabled=True, llm_wiki_query_mode="wiki_only"),
        role_resolver=lambda uid, wid: "owner",
        index=source,
        session_store=MemorySessionStore(),
        llm=llm,
        wiki_store=wiki_store,
        link_graph=LinkGraph(),
    )
    with TestClient(wiki_only_app) as client:
        resp = client.post(
            "/ai/chat", json={"message": "Docker 是什么"}, headers=auth_headers()
        )
        assert resp.status_code == 200
        assert seen
        assert "wiki_only" in seen[-1][0]["content"]
        assert "实验" in seen[-1][0]["content"]
        user_context = seen[-1][-1]["content"]
        assert "Wiki 整理内容（优先参考）:" in user_context
        assert "原始文档片段:" not in user_context
        assert "原始 Docker 文档" not in user_context

        health = client.get("/ai/healthz").json()["wiki_query"]
        assert health["effective_mode"] == "wiki_only"
        assert health["experimental"] is True
        assert health["source_excludes_wiki"] is True
        assert health["index"]["ready"] is True
        assert health["index"]["pages"] == 1
        assert health["index"]["chunks"] >= 1
        assert health["index"]["error"] == ""


def test_app_healthz_wiki_query_error_sanitized_and_no_draft_content():
    class FailingStore(MemoryWikiStore):
        def list_pages(self, status=None, page_type=None):
            raise RuntimeError(
                "wiki db down password=super-secret-password sk-abcdefghijklmnop"
            )

    store = FailingStore()
    store.create_draft(
        _wiki_page(
            page_id="draft-secret",
            title="草稿私密标题",
            summary="草稿私密正文",
            item_text="草稿私密正文",
            quote="秘密引用原文",
            status="draft",
            docmost_page_id="",
        )
    )
    settings = _settings(
        llm_wiki_query_mode="prefer",
        docmost_wiki_password="super-secret-password",
    )
    service = WikiService(
        settings,
        store=store,
        source_provider=lambda: [],
        llm=lambda messages, specs, level: {"content": ""},
    )
    app = create_app(
        settings=settings,
        role_resolver=lambda uid, wid: "owner",
        session_store=MemorySessionStore(),
        wiki_service=service,
    )
    with TestClient(app) as client:
        resp = client.get("/ai/healthz")
        assert resp.status_code == 200
        body = resp.json()
        wiki_query = body["wiki_query"]
        assert wiki_query["effective_mode"] == "prefer"
        assert wiki_query["index"]["ready"] is False
        error = wiki_query["index"]["error"]
        assert "[REDACTED]" in error
        assert "super-secret-password" not in error
        assert "sk-abcdefghijklmnop" not in error
        serialized = json.dumps(body, ensure_ascii=False)
        assert "草稿私密正文" not in serialized
        assert "秘密引用原文" not in serialized
        assert "草稿私密标题" not in serialized
        assert set(body["llm_wiki"]) == {
            "enabled",
            "prompt_version",
            "schema_ready",
            "counts",
            "human_conflict",
            "credentials_configured",
            "last_error",
        }


def test_app_publish_and_rollback_refresh_wiki_index():
    store = MemoryWikiStore()
    created = store.create_draft(
        _wiki_page(
            page_id="draft-publish",
            title="Docker Wiki",
            summary="Docker 整理内容",
            item_text="Docker 使用镜像运行容器",
            quote="Docker 是一个容器化平台",
            status="draft",
            docmost_page_id="",
            docmost_slug_id="",
        )
    )
    settings = _settings(llm_wiki_query_mode="prefer")
    service = WikiService(
        settings,
        store=store,
        source_provider=lambda: [],
        llm=lambda messages, specs, level: {"content": ""},
    )

    def fake_publish(page_ids, *, actor=""):
        ids = [page_ids] if isinstance(page_ids, str) else list(page_ids)
        for page_id in ids:
            store.mark_published(
                page_id,
                "doc-pub",
                "slug-pub",
                "space-1",
                "published-hash",
                now=100.0,
            )
        return {
            "status": "published",
            "published": [
                {"page_id": page_id, "docmost_page_id": "doc-pub"}
                for page_id in ids
            ],
        }

    def fake_rollback(page_id, to_revision, *, actor=""):
        return {
            "status": "published",
            "to_revision": to_revision,
            "page_id": page_id,
        }

    service.publish = fake_publish
    service.rollback = fake_rollback
    app = create_app(
        settings=settings,
        role_resolver=lambda uid, wid: "owner",
        session_store=MemorySessionStore(),
        wiki_service=service,
    )
    with TestClient(app) as client:
        assert app.state.wiki_index.health.page_count == 0
        resp = client.post(
            "/ai/wiki/publish",
            json={"page_ids": [created.id]},
            headers=auth_headers(email="admin@example.com"),
        )
        assert resp.status_code == 200
        assert resp.json()["status"] == "published"
        assert app.state.wiki_index.health.page_count == 1
        assert app.state.wiki_index.search("Docker")
        health = client.get("/ai/healthz").json()["wiki_query"]
        assert health["configured_mode"] == "prefer"
        assert health["effective_mode"] == "prefer"
        assert health["experimental"] is False
        assert health["source_excludes_wiki"] is True
        assert health["index"]["ready"] is True
        assert health["index"]["pages"] == 1

        # Change stored content directly; rollback route must refresh index.
        page = store.get_page(created.id)
        assert page is not None
        page.summary = "回滚后的新术语"
        page.items = [
            DraftItem(id="i1", section="概述", text="回滚术语内容", side="")
        ]
        store.restore_page(page)
        assert app.state.wiki_index.search("回滚术语") == []

        resp = client.post(
            "/ai/wiki/drafts/draft-publish/rollback",
            json={"to_revision": 1},
            headers=auth_headers(email="admin@example.com"),
        )
        assert resp.status_code == 200
        assert resp.json()["status"] == "published"
        assert app.state.wiki_index.search("回滚术语")


def test_refresh_index_excludes_wiki_subtree_only_in_non_off_mode(monkeypatch):
    calls = []

    def fake_fetch_pages(database_url, *args, **kwargs):
        calls.append((database_url, args, kwargs))
        if kwargs.get("exclude_wiki"):
            return [
                PageDoc(
                    id="p1",
                    title="普通文档",
                    content="Docker 源内容",
                    workspace_id="w1",
                    space_id="space-1",
                    url="/s/general/p/p1",
                )
            ]
        return [
            PageDoc(
                id="p1",
                title="普通文档",
                content="Docker 源内容",
                workspace_id="w1",
                space_id="space-1",
                url="/s/general/p/p1",
            ),
            PageDoc(
                id="wiki-root",
                title="Wiki 知识库",
                content="Docker Wiki 子树",
                workspace_id="w1",
                space_id="space-1",
                url="/s/general/p/wiki-root",
            ),
        ]

    monkeypatch.setattr("app.main.fetch_pages_from_db", fake_fetch_pages)
    monkeypatch.setattr("app.main.fetch_link_pages_from_db", lambda url: [])

    prefer_app = create_app(
        settings=_settings(llm_wiki_query_mode="prefer", database_url="postgresql://stub"),
        role_resolver=lambda uid, wid: "owner",
        index=DocumentIndex(),
        link_graph=LinkGraph(),
        session_store=MemorySessionStore(),
    )
    with TestClient(prefer_app) as client:
        refresh_resp = client.post(
            "/ai/index/refresh", headers=auth_headers(email="admin@example.com")
        )
        assert refresh_resp.status_code == 200
        refresh_body = refresh_resp.json()
        assert {
            "refreshed",
            "pages",
            "chunks",
            "error",
            "links",
            "wiki_query",
        } <= set(refresh_body)
        assert refresh_body["wiki_query"]["effective_mode"] == "prefer"
        assert refresh_body["wiki_query"]["source_excludes_wiki"] is True
        assert client.get("/ai/healthz").status_code == 200
    assert calls
    assert calls[0][2]["exclude_wiki"] == ("Wiki 知识库", "general")
    assert prefer_app.state.index.health.page_count == 1

    calls.clear()
    off_app = create_app(
        settings=_settings(llm_wiki_query_mode="off", database_url="postgresql://stub"),
        role_resolver=lambda uid, wid: "owner",
        index=DocumentIndex(),
        link_graph=LinkGraph(),
        session_store=MemorySessionStore(),
    )
    with TestClient(off_app) as client:
        assert client.get("/ai/healthz").status_code == 200
    assert calls
    assert calls[0][1] == () and calls[0][2] == {}
    assert off_app.state.index.health.page_count == 2


def test_deploy_docs_describe_query_modes_without_stale_wording():
    deploy = Path(__file__).resolve().parents[2] / "deploy"
    env_example = (deploy / ".env.example").read_text(encoding="utf-8")
    compose = (deploy / "docker-compose.yml").read_text(encoding="utf-8")
    readme = (deploy / "README.md").read_text(encoding="utf-8")
    ops = (deploy / "OPS.md").read_text(encoding="utf-8")

    assert "LLM_WIKI_ENABLED=false" in env_example
    assert "LLM_WIKI_QUERY_MODE=off" in env_example
    assert "prefer" in env_example and "wiki_only" in env_example
    assert "fallback" in env_example
    assert "实验" in env_example
    assert "LLM_WIKI_QUERY_MODE: ${LLM_WIKI_QUERY_MODE:-off}" in compose
    for mode in ("off", "prefer", "wiki_only", "fallback"):
        assert mode in readme
        assert mode in ops
    assert "实验" in readme
    assert "实验" in ops
    assert "wiki_query" in readme
    assert "wiki_query" in ops
    assert "预留查询模式" not in readme
    assert "预留查询模式" not in ops
