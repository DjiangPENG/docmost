import copy
import json
import re
import time
from dataclasses import replace

import jwt
import psycopg
import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.wiki import cli
from app.wiki import sources as wiki_sources
from app.wiki.canonical import load_canonical_decisions
from app.wiki.errors import (
    AuditBlockedError,
    BudgetExhaustedError,
    CanonicalSourceError,
    DraftGenerationError,
    DraftValidationError,
    WikiDisabledError,
)
from app.wiki.generator import GenerationBudget, parse_generated_draft
from app.wiki.render import build_index_content, prose_signature
from app.wiki.rules import (
    GENERATION_PAGE_TYPES,
    PAGE_TYPES,
    draft_content_hash,
    parse_draft_payload,
    scan_secrets_in_text,
    validate_draft,
)
from app.wiki.schema import WIKI_SCHEMA_SQL, WIKI_TABLES
from app.wiki.service import WikiService
from app.wiki.sources import (
    SourcePage,
    classify_page,
    content_fingerprint,
    exclude_wiki_subtree,
    extract_sections,
    normalize_ws,
)
from app.wiki.store import (
    DraftCitation,
    DraftItem,
    DraftLink,
    MemoryWikiStore,
    PostgresWikiStore,
    SourceRecord,
    WikiPage,
    WikiRevision,
)

SECRET = "test-secret-with-at-least-32-characters"


def _heading(text, level=2):
    return {
        "type": "heading",
        "attrs": {"level": level},
        "content": [{"type": "text", "text": text}],
    }


def _para(text):
    return {"type": "paragraph", "content": [{"type": "text", "text": text}]}


def _source_content(sections):
    blocks = []
    for name, text in sections:
        blocks.append(_heading(name))
        blocks.append(_para(text))
    return {"type": "doc", "content": blocks}


def _sources():
    return [
        SourcePage(
            id="s1",
            title="Docker 基础",
            slug_id="slug-s1",
            space_id="space1",
            space_slug="general",
            workspace_id="w1",
            content=_source_content(
                [
                    ("概述", "Docker 是一个容器化平台，用于打包和运行应用。"),
                    ("实践", "使用镜像构建可重复的运行环境并隔离依赖。"),
                    ("Key Takeaways", "容器镜像让应用交付保持一致。"),
                ]
            ),
            updated_at=100.0,
        ),
        SourcePage(
            id="s2",
            title="Kubernetes 编排",
            slug_id="slug-s2",
            space_id="space1",
            space_slug="general",
            workspace_id="w1",
            content=_source_content(
                [
                    ("概述", "Kubernetes 用于编排和管理容器化工作负载。"),
                    ("实践", "通过声明式配置实现滚动发布与自动扩缩容。"),
                    ("Key Takeaways", "Kubernetes 提供声明式编排能力。"),
                ]
            ),
            updated_at=200.0,
        ),
        SourcePage(
            id="s3",
            title="归档课程页",
            slug_id="slug-s3",
            space_id="space1",
            space_slug="general",
            workspace_id="w1",
            content=_source_content([("概述", "归档内容不参与生成与引用。")]),
            updated_at=300.0,
        ),
    ]


def _write_canonical(
    tmp_path,
    canonical=None,
    archived=None,
    pending_cleanup=None,
    space="general",
):
    path = tmp_path / "canonical-decisions.json"
    path.write_text(
        json.dumps(
            {
                "space": space,
                "confirmed_at": "2026-12-25",
                "canonical": ["s1", "s2"] if canonical is None else canonical,
                "archived": ["s3"] if archived is None else archived,
                "pending_cleanup": pending_cleanup or [],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    return path


def _settings(**overrides):
    values = {
        "app_secret": SECRET,
        "database_url": "",
        "llm_base_url": "http://llm.invalid/v1",
        "llm_wiki_enabled": True,
        "llm_wiki_space": "general",
        "llm_wiki_root_title": "Wiki 知识库",
        "llm_wiki_max_calls": 10,
        "llm_wiki_max_tokens": 60000,
        "docmost_url": "http://docmost:3000",
        "docmost_wiki_email": "wiki@example.com",
        "docmost_wiki_password": "wiki-secret-password",
    }
    values.update(overrides)
    return Settings(**values)


class FakeLLM:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def __call__(self, messages, tool_specs, thinking_level):
        self.calls.append(
            {
                "messages": copy.deepcopy(messages),
                "tool_specs": tool_specs,
                "thinking_level": thinking_level,
            }
        )
        if not self.responses:
            raise AssertionError("FakeLLM has no response left")
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        if isinstance(response, dict) and "__content__" in response:
            content = response["__content__"]
            usage = response.get("__usage__", {"total_tokens": 50})
        elif isinstance(response, str):
            content = response
            usage = {"total_tokens": 50}
        else:
            content = json.dumps(response, ensure_ascii=False)
            usage = {"total_tokens": 50}
        return {
            "content": content,
            "reasoning_content": None,
            "tool_calls": [],
            "usage": usage,
        }


def _service(
    tmp_path,
    *,
    sources=None,
    llm=None,
    writer=None,
    enabled=True,
    canonical_path=None,
    store=None,
    **settings_overrides,
):
    canonical = canonical_path or _write_canonical(tmp_path)
    page_sources = list(_sources() if sources is None else sources)
    settings_overrides["llm_wiki_enabled"] = enabled
    settings = _settings(**settings_overrides)
    store = store or MemoryWikiStore()
    service = WikiService(
        settings,
        store=store,
        source_provider=lambda: list(page_sources),
        llm=llm or FakeLLM([]),
        writer=writer,
        canonical_path=str(canonical),
    )
    return service, store, page_sources


def _valid_synthesis_payload(**overrides):
    payload = {
        "title": "Docker 与 Kubernetes",
        "slug": "docker-kubernetes",
        "page_type": "synthesis",
        "summary": "Docker 负责容器化，Kubernetes 负责编排。",
        "items": [
            {
                "id": "i1",
                "section": "概述",
                "text": "Docker 是容器化平台，Kubernetes 负责编排。",
            },
            {
                "id": "i2",
                "section": "实践",
                "text": "两者常配合用于构建与编排应用。",
            },
        ],
        "citations": [
            {
                "item_id": "i1",
                "source_page_id": "s1",
                "section": "概述",
                "quote": "Docker 是一个容器化平台",
            },
            {
                "item_id": "i1",
                "source_page_id": "s2",
                "section": "概述",
                "quote": "Kubernetes 用于编排和管理容器化工作负载",
            },
            {
                "item_id": "i2",
                "source_page_id": "s1",
                "section": "实践",
                "quote": "使用镜像构建可重复的运行环境并隔离依赖",
            },
            {
                "item_id": "i2",
                "source_page_id": "s2",
                "section": "实践",
                "quote": "通过声明式配置实现滚动发布与自动扩缩容",
            },
        ],
        "links": [],
        "meta": {},
    }
    payload.update(overrides)
    return payload


def _valid_source_summary_payload(**overrides):
    payload = {
        "title": "Docker 基础摘要",
        "slug": "docker-basics",
        "page_type": "source_summary",
        "summary": "Docker 来源页摘要。",
        "items": [
            {
                "id": "i1",
                "section": "概述",
                "text": "Docker 是容器化平台。",
            },
            {
                "id": "i2",
                "section": "Key Takeaways",
                "text": "容器镜像让交付保持一致。",
            },
        ],
        "citations": [
            {
                "item_id": "i1",
                "source_page_id": "s1",
                "section": "概述",
                "quote": "Docker 是一个容器化平台",
            },
            {
                "item_id": "i2",
                "source_page_id": "s1",
                "section": "Key Takeaways",
                "quote": "容器镜像让应用交付保持一致",
            },
        ],
        "links": [],
        "meta": {},
    }
    payload.update(overrides)
    return payload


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


# --- Group 1: config, store, health -------------------------------------


def test_settings_defaults_boolean_parsing_and_deploy_example(monkeypatch):
    defaults = Settings()
    assert defaults.llm_wiki_enabled is False
    assert defaults.llm_wiki_query_mode == "off"
    assert defaults.llm_wiki_auto_maintenance is False
    assert defaults.llm_wiki_auto_publish is False
    assert defaults.llm_wiki_organizer_enabled is False
    assert defaults.llm_wiki_auto_backfill_chapters is False
    assert defaults.llm_wiki_auto_topic_discovery is False
    assert defaults.llm_wiki_comments_enabled is False
    assert defaults.llm_wiki_prompt_version == "llm-wiki-v1"
    assert defaults.llm_wiki_max_calls == 10
    assert defaults.llm_wiki_max_tokens == 60000
    assert defaults.docmost_wiki_email == ""
    assert defaults.docmost_wiki_password == ""

    env = {
        "LLM_WIKI_ENABLED": "yes",
        "LLM_WIKI_AUTO_MAINTENANCE": "1",
        "LLM_WIKI_AUTO_PUBLISH": "true",
        "LLM_WIKI_ORGANIZER_ENABLED": "ON",
        "LLM_WIKI_AUTO_BACKFILL_CHAPTERS": "True",
        "LLM_WIKI_AUTO_TOPIC_DISCOVERY": "on",
        "LLM_WIKI_COMMENTS_ENABLED": "1",
        "LLM_WIKI_MAX_CALLS": "3",
        "LLM_WIKI_MAX_TOKENS": "1234",
        "LLM_WIKI_PROMPT_VERSION": "llm-wiki-test",
        "DOCMOST_WIKI_EMAIL": "wiki@example.com",
        "DOCMOST_WIKI_PASSWORD": "fake-password",
    }
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    parsed = Settings.from_env()
    assert parsed.llm_wiki_enabled is True
    assert parsed.llm_wiki_auto_maintenance is True
    assert parsed.llm_wiki_auto_publish is True
    assert parsed.llm_wiki_organizer_enabled is True
    assert parsed.llm_wiki_auto_backfill_chapters is True
    assert parsed.llm_wiki_auto_topic_discovery is True
    assert parsed.llm_wiki_comments_enabled is True
    assert parsed.llm_wiki_max_calls == 3
    assert parsed.llm_wiki_max_tokens == 1234
    assert parsed.llm_wiki_prompt_version == "llm-wiki-test"
    assert parsed.docmost_wiki_email == "wiki@example.com"
    assert parsed.docmost_wiki_password == "fake-password"

    repo = __import__("pathlib").Path(__file__).resolve().parents[2]
    env_example = (repo / "deploy" / ".env.example").read_text(encoding="utf-8")
    compose = (repo / "deploy" / "docker-compose.yml").read_text(encoding="utf-8")
    for flag in (
        "LLM_WIKI_ENABLED=false",
        "LLM_WIKI_AUTO_MAINTENANCE=false",
        "LLM_WIKI_AUTO_PUBLISH=false",
        "LLM_WIKI_ORGANIZER_ENABLED=false",
        "LLM_WIKI_AUTO_BACKFILL_CHAPTERS=false",
        "LLM_WIKI_AUTO_TOPIC_DISCOVERY=false",
        "LLM_WIKI_COMMENTS_ENABLED=false",
        "DOCMOST_WIKI_EMAIL=",
        "DOCMOST_WIKI_PASSWORD=",
    ):
        assert flag in env_example
    for key in (
        "LLM_WIKI_ENABLED",
        "LLM_WIKI_AUTO_PUBLISH",
        "LLM_WIKI_PROMPT_VERSION",
        "LLM_WIKI_MAX_CALLS",
        "LLM_WIKI_MAX_TOKENS",
        "DOCMOST_WIKI_EMAIL",
        "DOCMOST_WIKI_PASSWORD",
    ):
        assert key in compose
    assert "sk-" not in env_example and "ghp_" not in env_example


def test_schema_sql_only_idempotent_create_table_and_postgres_ensure(monkeypatch):
    assert WIKI_TABLES == (
        "wiki_source_pages",
        "wiki_pages",
        "wiki_items",
        "wiki_citations",
        "wiki_links",
        "wiki_revisions",
    )
    statements = [
        statement.strip()
        for statement in WIKI_SCHEMA_SQL.split(";")
        if statement.strip()
    ]
    assert len(statements) == 6
    for statement in statements:
        upper = statement.upper()
        assert upper.startswith("CREATE TABLE IF NOT EXISTS")
        for pattern in (
            r"\bDROP\s+TABLE\b",
            r"\bALTER\s+TABLE\b",
            r"\bDELETE\s+FROM\b",
            r"\bTRUNCATE\b",
            r"\bUPDATE\s+",
            r"\bINSERT\s+INTO\b",
        ):
            assert not re.search(pattern, upper), pattern
    for table in WIKI_TABLES:
        assert f"CREATE TABLE IF NOT EXISTS {table}" in WIKI_SCHEMA_SQL

    executed = []

    class FakeConnection:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def execute(self, sql, params=None):
            executed.append(sql)

        def commit(self):
            executed.append("COMMIT")

    monkeypatch.setattr(psycopg, "connect", lambda url: FakeConnection())
    store = PostgresWikiStore("postgresql://stub")
    assert store.schema_ready is False
    store.ensure_schema()
    store.ensure_schema()
    assert store.schema_ready is True
    ddl_calls = [sql for sql in executed if "CREATE TABLE" in sql]
    assert len(ddl_calls) == 2
    assert all("CREATE TABLE IF NOT EXISTS" in sql for sql in ddl_calls)


def test_memory_store_draft_lifecycle_and_revisions():
    store = MemoryWikiStore()
    store.ensure_schema()
    now = time.time()
    store.upsert_sources(
        [
            SourceRecord(
                page_id="p1",
                title="One",
                content_hash="h1",
                category="canonical",
                synced_at=now,
            )
        ]
    )
    store.mark_sources_processed(["p1"], now=now + 1)
    sources = store.list_sources()
    assert sources[0].processed_hash == "h1"
    store.upsert_sources(
        [
            SourceRecord(
                page_id="p1",
                title="One changed",
                content_hash="h2",
                category="canonical",
                synced_at=now + 2,
            )
        ]
    )
    source = store.list_sources()[0]
    assert source.processed_hash == "h1"
    assert source.content_hash == "h2"
    assert source.created_at == now

    page = WikiPage(
        id="",
        page_type="synthesis",
        slug="p1",
        title="Draft",
        summary="summary",
        items=[DraftItem(id="i1", section="概述", text="text")],
        citations=[
            DraftCitation(
                item_id="i1",
                source_page_id="p1",
                section="概述",
                quote="quote long enough",
            )
        ],
        links=[DraftLink(kind="wiki", target_slug="other", label="Other")],
        meta={"k": "v"},
        source_page_ids=["p1"],
        prompt_version="llm-wiki-v1",
    )
    created = store.create_draft(page)
    assert created.id and created.revision == 1 and created.status == "draft"
    assert created.citations[0].id and created.links[0].id

    edited = copy.deepcopy(created)
    edited.title = "Draft 2"
    edited.items.append(DraftItem(id="i2", section="实践", text="text2"))
    updated = store.update_draft(created.id, edited)
    assert updated.revision == 2
    assert updated.title == "Draft 2"
    assert len(updated.items) == 2
    assert updated.approved_content_hash == ""

    store.set_citations_validation(
        created.id,
        [
            DraftCitation(
                id=updated.citations[0].id,
                item_id="i1",
                source_page_id="p1",
                section="概述",
                quote="quote long enough",
                verified=True,
                error=None,
            )
        ],
    )
    store.set_links_resolution(
        created.id,
        [
            DraftLink(
                id=updated.links[0].id,
                kind="wiki",
                target_slug="other",
                label="Other",
                resolved=True,
                error=None,
            )
        ],
    )
    checked = store.get_page(created.id)
    assert checked.citations[0].verified is True
    assert checked.links[0].resolved is True

    approved = store.approve_draft(created.id, "hash-1", "admin", now=now + 3)
    assert approved.status == "approved"
    assert approved.approved_by == "admin"
    assert approved.approved_content_hash == "hash-1"

    published = store.mark_published(
        created.id, "doc-1", "slug-doc-1", "space-1", "sig-1", now=now + 4
    )
    assert published.status == "published"
    assert published.docmost_page_id == "doc-1"
    assert published.published_content_hash == "sig-1"

    store.set_human_conflict(created.id, True, True)
    conflicted = store.get_page(created.id)
    assert conflicted.human_edited and conflicted.human_conflict
    counts = store.counts()
    assert counts["source_pages"] == 1
    assert counts["published_pages"] == 1
    assert counts["items"] == 2
    assert counts["citations"] == 1
    assert counts["links"] == 1

    rev1 = store.add_revision(
        WikiRevision(
            id="",
            wiki_page_id=created.id,
            event="publish",
            content_revision=2,
            status="succeeded",
            before_snapshot={"exists": False},
            draft_snapshot={"title": "Draft 2"},
            after_snapshot={"id": "doc-1"},
        )
    )
    store.add_revision(
        WikiRevision(
            id="",
            wiki_page_id=created.id,
            event="publish",
            content_revision=1,
            status="failed",
            error="boom",
        )
    )
    assert store.list_revisions(created.id)[0].id == rev1.id
    found = store.find_revision(created.id, 2)
    assert found is not None and found.id == rev1.id
    assert store.find_revision(created.id, 1) is None

    restored = copy.deepcopy(updated)
    restored.status = "approved"
    restored.revision = 3
    store.restore_page(restored)
    result = store.get_page(created.id)
    assert result.status == "approved" and result.revision == 3

    draft_page = WikiPage(
        id="",
        page_type="entity",
        slug="entity-x",
        title="Entity",
        items=[],
        citations=[],
        links=[],
    )
    store.create_draft(draft_page)
    assert len(store.list_pages(status="draft")) == 1
    assert store.list_pages(page_type="synthesis")[0].id == created.id


def test_healthz_llm_wiki_section_and_legacy_fields(tmp_path):
    store = MemoryWikiStore()
    draft = parse_draft_payload(_valid_synthesis_payload())
    draft.title = "SECRET_DRAFT_TITLE_SHOULD_NOT_APPEAR"
    draft.items[0].text = "草稿正文不应出现在健康接口"
    store.create_draft(draft)
    canonical = _write_canonical(tmp_path)
    service = WikiService(
        _settings(
            llm_wiki_enabled=True,
            docmost_wiki_email="wiki@example.com",
            docmost_wiki_password="wiki-password-value",
        ),
        store=store,
        canonical_path=str(canonical),
        source_provider=lambda: list(_sources()),
        llm=FakeLLM([]),
    )
    app = create_app(
        settings=service.settings,
        role_resolver=lambda uid, wid: "owner",
        session_store=__import__("app.sessions", fromlist=["MemorySessionStore"]).MemorySessionStore(),
        canonical_path=str(canonical),
        wiki_service=service,
        wiki_canonical_path=str(canonical),
    )
    client = TestClient(app)
    resp = client.get("/ai/healthz")
    assert resp.status_code == 200
    body = resp.json()
    llm_wiki = body["llm_wiki"]
    assert set(llm_wiki) == {
        "enabled",
        "prompt_version",
        "schema_ready",
        "counts",
        "human_conflict",
        "credentials_configured",
        "last_error",
    }
    assert llm_wiki["enabled"] is True
    assert llm_wiki["prompt_version"] == "llm-wiki-v1"
    assert llm_wiki["schema_ready"] is True
    assert llm_wiki["credentials_configured"] is True
    assert llm_wiki["counts"]["draft_pages"] == 1
    assert llm_wiki["last_error"] is None
    serialized = json.dumps(body, ensure_ascii=False)
    assert "SECRET_DRAFT_TITLE_SHOULD_NOT_APPEAR" not in serialized
    assert "草稿正文不应出现在健康接口" not in serialized
    assert "wiki-password-value" not in serialized
    assert "llm_wiki" not in client.get("/health").json()
    assert set(client.get("/ai/health").json()) == {
        "status",
        "service",
        "observability",
        "index",
    }


def test_healthz_schema_failure_does_not_block_and_sanitizes_error(tmp_path):
    class FailingStore(PostgresWikiStore):
        def __init__(self):
            super().__init__("postgresql://user:super-secret-db-pass@db/docmost")

        def ensure_schema(self):
            raise RuntimeError(
                "schema failed password=super-secret-db-pass token=abc123secret"
            )

        def counts(self):
            return {
                "source_pages": 0,
                "canonical_sources": 0,
                "draft_pages": 0,
                "approved_pages": 0,
                "published_pages": 0,
                "items": 0,
                "citations": 0,
                "links": 0,
                "revisions": 0,
            }

        def list_pages(self, status=None, page_type=None):
            return []

    canonical = _write_canonical(tmp_path)
    app = create_app(
        settings=_settings(
            llm_wiki_enabled=False,
            docmost_wiki_email="",
            docmost_wiki_password="dedicated-secret-password",
        ),
        role_resolver=lambda uid, wid: "owner",
        session_store=__import__("app.sessions", fromlist=["MemorySessionStore"]).MemorySessionStore(),
        canonical_path=str(canonical),
        wiki_store=FailingStore(),
        wiki_canonical_path=str(canonical),
    )
    with TestClient(app) as client:
        resp = client.get("/ai/healthz")
        assert resp.status_code == 200
        body = resp.json()
        wiki = body["llm_wiki"]
        assert wiki["schema_ready"] is False
        assert wiki["enabled"] is False
        assert wiki["last_error"]
        assert "super-secret-db-pass" not in wiki["last_error"]
        assert "abc123secret" not in wiki["last_error"]
        assert "dedicated-secret-password" not in json.dumps(body)
        assert client.get("/health").status_code == 200
        assert client.get("/ai/health").status_code == 200


# --- Group 2: sources and sync -----------------------------------------


def test_extract_sections_headings_mentions_and_fallbacks():
    content = {
        "type": "doc",
        "content": [
            _para("前言文本"),
            {
                "type": "heading",
                "attrs": {"level": 2},
                "content": [
                    {"type": "text", "text": "概述"},
                    {
                        "type": "mention",
                        "attrs": {
                            "entityType": "page",
                            "entityId": "p9",
                            "slugId": "s9",
                            "label": "引用页",
                        },
                    },
                ],
            },
            _para("正文第一段"),
            _para("正文第二段"),
            _heading("实践", 3),
            _para("实践文本"),
        ],
    }
    sections = extract_sections(content)
    assert sections["概述"] == "前言文本"
    assert sections["概述引用页"] == "正文第一段\n正文第二段"
    assert sections["实践"] == "实践文本"

    mention_only = {
        "type": "doc",
        "content": [
            {
                "type": "paragraph",
                "content": [
                    {
                        "type": "mention",
                        "attrs": {"entityType": "page", "label": "被提及页面"},
                    }
                ],
            }
        ],
    }
    assert extract_sections(mention_only) == {"概述": "被提及页面"}
    assert extract_sections("纯文本内容") == {"概述": "纯文本内容"}
    assert extract_sections(None) == {"概述": ""}
    assert extract_sections({"type": "doc", "content": []}) == {"概述": ""}
    assert normalize_ws("  a \n\t b  ") == "a b"


def test_fetch_source_pages_from_db_is_read_only(monkeypatch):
    rows = [
        (
            "p1",
            "标题",
            "slug-1",
            "",
            "space1",
            "general",
            "w1",
            json.dumps(_source_content([("概述", "内容")])),
            123.0,
        )
    ]
    executed = []

    class FakeCursor:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def execute(self, sql, params=None):
            executed.append(sql)

        def fetchall(self):
            return list(rows)

    class FakeConnection:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def cursor(self):
            return FakeCursor()

    monkeypatch.setattr(psycopg, "connect", lambda url: FakeConnection())
    pages = wiki_sources.fetch_source_pages_from_db("postgresql://stub")
    assert len(pages) == 1
    assert pages[0].id == "p1"
    assert pages[0].slug_id == "slug-1"
    assert pages[0].space_slug == "general"
    assert pages[0].updated_at == 123.0
    assert pages[0].sections == {"概述": "内容"}
    assert len(executed) == 1
    sql = executed[0].upper()
    assert sql.strip().startswith("SELECT")
    assert not re.search(r"\b(INSERT|UPDATE|DELETE|DROP|ALTER)\b", sql)


def test_classification_priority_wiki_subtree_and_fingerprint():
    from app.wiki.canonical import CanonicalDecisions

    decisions = CanonicalDecisions(
        canonical=["p1", "slug-2"],
        archived=["p1", "p2"],
        pending_cleanup=["p3"],
        loaded=True,
    )
    page = SourcePage(id="p1", title="A", slug_id="slug-1")
    assert classify_page(page, decisions) == "canonical"
    assert classify_page(SourcePage(id="x", title="B", slug_id="slug-2"), decisions) == "canonical"
    assert classify_page(SourcePage(id="p2", title="C"), decisions) == "archived"
    assert classify_page(SourcePage(id="p3", title="D"), decisions) == "pending_cleanup"
    assert classify_page(SourcePage(id="p9", title="E"), decisions) == "uncategorized"

    pages = [
        SourcePage(id="root", title="Wiki 知识库", space_slug="general"),
        SourcePage(id="child", title="子页", parent_page_id="root", space_slug="general"),
        SourcePage(id="grand", title="孙页", parent_page_id="child", space_slug="general"),
        SourcePage(id="other-root", title="Wiki 知识库", space_slug="other"),
        SourcePage(id="source", title="源页", space_slug="general"),
    ]
    filtered = exclude_wiki_subtree(pages, "Wiki 知识库", "general")
    assert {page.id for page in filtered} == {"other-root", "source"}

    p = SourcePage(id="p1", title="T", content=_source_content([("概述", "hello")]), updated_at=1)
    fp1 = content_fingerprint(p)
    p.updated_at = 2
    assert content_fingerprint(p) == fp1
    p.content = _source_content([("概述", "hello changed")])
    assert content_fingerprint(p) != fp1


def test_sync_sources_watermark_and_decision_errors(tmp_path):
    sources = _sources()
    llm = FakeLLM([_valid_source_summary_payload()])
    service, store, _ = _service(tmp_path, sources=sources, llm=llm)

    result = service.sync_sources()
    assert result["synced"] == 3
    assert result["categories"] == {
        "canonical": 2,
        "archived": 1,
        "pending_cleanup": 0,
        "uncategorized": 0,
    }
    assert "s1" in result["pending"] and "s2" in result["pending"]
    records = {record.page_id: record for record in store.list_sources()}
    assert records["s1"].category == "canonical"
    assert records["s3"].category == "archived"
    assert records["s1"].content_hash == content_fingerprint(sources[0])

    generated = service.generate_source_summary("s1")
    assert generated["id"]
    records = {record.page_id: record for record in store.list_sources()}
    assert records["s1"].processed_hash == records["s1"].content_hash
    assert records["s1"].processed_at is not None
    assert records["s2"].processed_hash == ""

    sources[1].content = _source_content(
        [("概述", "Kubernetes 用于编排和管理容器化工作负载，已更新。")]
    )
    sources[1].updated_at = 250.0
    sync2 = service.sync_sources()
    records = {record.page_id: record for record in store.list_sources()}
    assert records["s1"].processed_hash == records["s1"].content_hash
    assert records["s2"].processed_hash == ""
    assert "s2" in sync2["pending"]
    assert records["s2"].source_updated_at == 250.0

    missing = tmp_path / "missing.json"
    missing_service = WikiService(
        _settings(),
        store=MemoryWikiStore(),
        source_provider=lambda: list(sources),
        llm=FakeLLM([]),
        canonical_path=str(missing),
    )
    with pytest.raises(CanonicalSourceError):
        missing_service.sync_sources()

    invalid = tmp_path / "invalid.json"
    invalid.write_text("{bad", encoding="utf-8")
    invalid_service = WikiService(
        _settings(),
        store=MemoryWikiStore(),
        source_provider=lambda: list(sources),
        llm=FakeLLM([]),
        canonical_path=str(invalid),
    )
    with pytest.raises(CanonicalSourceError):
        invalid_service.sync_sources()

    empty_canonical = _write_canonical(tmp_path, canonical=[])
    empty_service = WikiService(
        _settings(),
        store=MemoryWikiStore(),
        source_provider=lambda: list(sources),
        llm=FakeLLM([]),
        canonical_path=str(empty_canonical),
    )
    sync_empty = empty_service.sync_sources()
    assert sync_empty["categories"]["canonical"] == 0
    with pytest.raises(CanonicalSourceError):
        empty_service.generate_source_summary("s1")


# --- Group 3: rules and deterministic validation -----------------------


def test_page_type_whitelist_parse_and_source_count():
    assert set(PAGE_TYPES) == {
        "source_summary",
        "entity",
        "concept",
        "comparison",
        "synthesis",
        "index",
    }
    assert set(GENERATION_PAGE_TYPES) == {
        "source_summary",
        "entity",
        "concept",
        "comparison",
        "synthesis",
    }
    for bad_type in ("log", "unknown", "index"):
        payload = _valid_synthesis_payload(page_type=bad_type)
        with pytest.raises(DraftValidationError):
            parse_draft_payload(payload)
    for bad_payload in (
        "not-object",
        {"title": "x"},
        _valid_synthesis_payload(items="not-list"),
        _valid_synthesis_payload(citations=[{"item_id": "missing", "source_page_id": "s1", "section": "概述", "quote": "long enough quote"}]),
        _valid_synthesis_payload(links=[{"kind": "bad"}]),
        _valid_synthesis_payload(meta=[]),
    ):
        with pytest.raises(DraftValidationError):
            parse_draft_payload(bad_payload)

    parsed = parse_draft_payload(_valid_synthesis_payload())
    sources = {page.id: page for page in _sources()[:2]}
    result = validate_draft(parsed, sources)
    assert result["ok"] is True
    assert result["rules"]["source_count"]["ok"] is True
    assert result["rules"]["page_type"]["ok"] is True

    one_source = _valid_synthesis_payload(
        citations=[
            {
                "item_id": "i1",
                "source_page_id": "s1",
                "section": "概述",
                "quote": "Docker 是一个容器化平台",
            },
            {
                "item_id": "i2",
                "source_page_id": "s1",
                "section": "实践",
                "quote": "使用镜像构建可重复的运行环境并隔离依赖",
            },
        ]
    )
    single = validate_draft(parse_draft_payload(one_source), sources)
    assert single["ok"] is False
    assert single["rules"]["source_count"]["ok"] is False
    assert any(error["code"] == "source_count" for error in single["errors"])

    for page_type in ("entity", "concept", "comparison", "synthesis"):
        payload = _valid_synthesis_payload(page_type=page_type)
        if page_type == "comparison":
            continue
        assert parse_draft_payload(payload).page_type == page_type

    index_page = WikiPage(
        id="idx",
        page_type="index",
        slug="index",
        title="Index",
        items=[],
        citations=[],
        links=[],
    )
    index_result = validate_draft(index_page, sources)
    assert index_result["rules"]["page_type"]["ok"] is False
    unknown_page = WikiPage(
        id="u",
        page_type="log",
        slug="log",
        title="Log",
        items=[],
        citations=[],
        links=[],
    )
    assert validate_draft(unknown_page, sources)["rules"]["page_type"]["ok"] is False


def test_source_summary_structure_and_conflict_rules():
    sources = {page.id: page for page in _sources()[:2]}
    summary = parse_draft_payload(_valid_source_summary_payload())
    good = validate_draft(summary, sources)
    assert good["rules"]["source_summary_structure"]["ok"] is True
    assert good["ok"] is True

    missing_takeaways = _valid_source_summary_payload(
        items=[
            {"id": "i1", "section": "概述", "text": "Docker 是容器化平台。"}
        ],
        citations=[
            {
                "item_id": "i1",
                "source_page_id": "s1",
                "section": "概述",
                "quote": "Docker 是一个容器化平台",
            }
        ],
    )
    res = validate_draft(parse_draft_payload(missing_takeaways), sources)
    assert res["rules"]["source_summary_structure"]["ok"] is False

    not_last = _valid_source_summary_payload(
        items=[
            {"id": "i1", "section": "Key Takeaways", "text": "先写要点。"},
            {"id": "i2", "section": "概述", "text": "再写概述。"},
        ],
        citations=[
            {
                "item_id": "i1",
                "source_page_id": "s1",
                "section": "Key Takeaways",
                "quote": "容器镜像让应用交付保持一致",
            },
            {
                "item_id": "i2",
                "source_page_id": "s1",
                "section": "概述",
                "quote": "Docker 是一个容器化平台",
            },
        ],
    )
    res = validate_draft(parse_draft_payload(not_last), sources)
    assert res["rules"]["source_summary_structure"]["ok"] is False
    assert any(
        error["code"] == "key_takeaways_not_last"
        for error in res["rules"]["source_summary_structure"]["errors"]
    )

    multiple_sources = _valid_source_summary_payload(
        citations=[
            {
                "item_id": "i1",
                "source_page_id": "s1",
                "section": "概述",
                "quote": "Docker 是一个容器化平台",
            },
            {
                "item_id": "i2",
                "source_page_id": "s2",
                "section": "概述",
                "quote": "Kubernetes 用于编排和管理容器化工作负载",
            },
        ]
    )
    res = validate_draft(parse_draft_payload(multiple_sources), sources)
    assert res["rules"]["source_summary_structure"]["ok"] is True
    assert res["rules"]["source_count"]["ok"] is False

    base_conflict = _valid_synthesis_payload(
        items=[
            {
                "id": "i1",
                "section": "冲突",
                "text": "关于定位存在两种说法。",
                "conflict_group": "g1",
            },
            {
                "id": "i2",
                "section": "冲突",
                "text": "另一种来源提出不同定位。",
                "conflict_group": "g1",
            },
        ],
        citations=[
            {
                "item_id": "i1",
                "source_page_id": "s1",
                "section": "概述",
                "quote": "Docker 是一个容器化平台",
            },
            {
                "item_id": "i2",
                "source_page_id": "s2",
                "section": "概述",
                "quote": "Kubernetes 用于编排和管理容器化工作负载",
            },
        ],
    )
    res = validate_draft(parse_draft_payload(base_conflict), sources)
    assert res["rules"]["conflicts"]["ok"] is False
    assert any(
        error["code"] == "missing_contradictions_section"
        for error in res["rules"]["conflicts"]["errors"]
    )

    with_section = copy.deepcopy(base_conflict)
    for item in with_section["items"]:
        item["section"] = "Contradictions / Updates"
    res = validate_draft(parse_draft_payload(with_section), sources)
    assert res["rules"]["conflicts"]["ok"] is True

    one_source_group = copy.deepcopy(with_section)
    one_source_group["citations"][1]["source_page_id"] = "s1"
    one_source_group["citations"][1]["section"] = "概述"
    one_source_group["citations"][1]["quote"] = "Docker 是一个容器化平台"
    res = validate_draft(parse_draft_payload(one_source_group), sources)
    assert res["rules"]["conflicts"]["ok"] is False
    assert any(
        error["code"] == "conflict_sources_insufficient"
        for error in res["rules"]["conflicts"]["errors"]
    )


def test_citation_validation_failures_and_audit_persistence(tmp_path):
    sources = {page.id: page for page in _sources()[:2]}

    def check(citations, items=None):
        payload = _valid_synthesis_payload(
            citations=citations,
            items=items or _valid_synthesis_payload()["items"],
        )
        return validate_draft(parse_draft_payload(payload), sources)

    base = _valid_synthesis_payload()["citations"]
    assert check(base)["rules"]["citations"]["ok"] is True

    rewritten = copy.deepcopy(base)
    rewritten[0]["quote"] = "Docker 是一个改写的平台"
    res = check(rewritten)
    assert res["rules"]["citations"]["ok"] is False
    assert res["citations"][0]["verified"] is False
    assert res["citations"][0]["error"] == "quote_not_verbatim"

    wrong_section = copy.deepcopy(base)
    wrong_section[0]["section"] = "不存在的小节"
    res = check(wrong_section)
    assert res["citations"][0]["error"] == "section_missing"

    wrong_section_quote = copy.deepcopy(base)
    wrong_section_quote[0]["section"] = "实践"
    res = check(wrong_section_quote)
    assert res["citations"][0]["error"] == "quote_not_verbatim"

    too_short = copy.deepcopy(base)
    too_short[0]["quote"] = "Docker"
    res = check(too_short)
    assert res["citations"][0]["error"] == "quote_too_short"

    whitespace = copy.deepcopy(base)
    whitespace[0]["section"] = "概述"
    whitespace[0]["quote"] = "Docker   是一个容器化平台"
    res = check(whitespace)
    assert res["citations"][0]["verified"] is True

    noncanonical = copy.deepcopy(base)
    noncanonical[0]["source_page_id"] = "s3"
    res = check(noncanonical)
    assert res["citations"][0]["error"] == "source_not_canonical"

    missing_item = copy.deepcopy(base)
    missing_item = [c for c in missing_item if c["item_id"] != "i2"]
    res = check(missing_item)
    assert res["rules"]["citations"]["ok"] is False
    assert any(
        error["code"] == "missing_citation"
        for error in res["rules"]["citations"]["errors"]
    )

    llm = FakeLLM([])
    service, store, _ = _service(tmp_path, llm=llm)
    imported = service.import_draft(
        _valid_synthesis_payload(
            citations=[{**base[0], "quote": "Docker 是一个改写的平台"}]
        )
    )
    audit = service.audit_draft(imported["id"])
    assert audit["ok"] is False
    stored = store.get_page(imported["id"])
    assert stored.citations[0].verified is False
    assert stored.citations[0].error == "quote_not_verbatim"
    assert llm.calls == []


def test_comparison_dimensions_and_citation_ratio_boundaries():
    sources = {page.id: page for page in _sources()[:2]}

    def comparison_payload(items):
        citations = []
        for item in items:
            source_id = "s1" if item["side"] == "left" else "s2"
            if source_id == "s1":
                quote = "Docker 是一个容器化平台"
                section = "概述"
            else:
                quote = "Kubernetes 用于编排和管理容器化工作负载"
                section = "概述"
            citations.append(
                {
                    "item_id": item["id"],
                    "source_page_id": source_id,
                    "section": section,
                    "quote": quote,
                }
            )
        return parse_draft_payload(
            _valid_synthesis_payload(
                page_type="comparison",
                items=items,
                citations=citations,
            )
        )

    dimensions = ["定义与定位", "核心机制", "适用场景", "优点"]
    good_items = []
    idx = 0
    for dimension in dimensions:
        idx += 1
        good_items.append(
            {
                "id": f"l{idx}",
                "section": dimension,
                "side": "left",
                "text": "左侧条目文本内容较长一些。",
            }
        )
        good_items.append(
            {
                "id": f"r{idx}",
                "section": dimension,
                "side": "right",
                "text": "右侧条目文本内容较长一些。",
            }
        )
    res = validate_draft(comparison_payload(good_items), sources)
    assert res["rules"]["comparison_dimensions"]["ok"] is True

    non_fixed = copy.deepcopy(good_items)
    non_fixed[0]["section"] = "其他维度"
    res = validate_draft(comparison_payload(non_fixed), sources)
    assert res["rules"]["comparison_dimensions"]["ok"] is False

    missing_side = copy.deepcopy(good_items)
    missing_side = [item for item in missing_side if item["id"] != "r1"]
    res = validate_draft(comparison_payload(missing_side), sources)
    assert any(
        error["code"] == "comparison_side_missing"
        for error in res["rules"]["comparison_dimensions"]["errors"]
    )

    too_few_dims = [item for item in good_items if item["section"] in dimensions[:3]]
    res = validate_draft(comparison_payload(too_few_dims), sources)
    assert any(
        error["code"] == "comparison_dimensions_insufficient"
        for error in res["rules"]["comparison_dimensions"]["errors"]
    )

    asymmetric = [
        {"id": "l1", "section": "定义与定位", "side": "left", "text": "左侧条目较长的文本内容。"},
        {"id": "r1", "section": "定义与定位", "side": "right", "text": "右侧条目较长的文本内容。"},
        {"id": "r2", "section": "核心机制", "side": "right", "text": "右侧条目较长的文本内容。"},
        {"id": "r3", "section": "适用场景", "side": "right", "text": "右侧条目较长的文本内容。"},
        {"id": "r4", "section": "优点", "side": "right", "text": "右侧条目较长的文本内容。"},
    ]
    res = validate_draft(comparison_payload(asymmetric), sources)
    assert any(
        error["code"] == "comparison_left_insufficient"
        for error in res["rules"]["comparison_dimensions"]["errors"]
    )
    assert any(
        error["code"] == "comparison_side_missing"
        for error in res["rules"]["comparison_dimensions"]["errors"]
    )

    def ratio_page(ratio):
        total = 1000
        cited_len = int(round(total * ratio))
        items = [
            {"id": "a", "section": "定义与定位", "side": "left", "text": "x" * cited_len},
            {"id": "b", "section": "核心机制", "side": "right", "text": "y" * (total - cited_len)},
        ]
        citations = [
            {
                "item_id": "a",
                "source_page_id": "s1",
                "section": "概述",
                "quote": "Docker 是一个容器化平台",
            },
            {
                "item_id": "b",
                "source_page_id": "s2",
                "section": "概述",
                "quote": "短",
            },
        ]
        return compare_result(items, citations)

    def compare_result(items, citations):
        page = WikiPage(
            id="",
            page_type="comparison",
            slug="cmp",
            title="Compare",
            items=[
                DraftItem(
                    id=item["id"],
                    section=item["section"],
                    text=item["text"],
                    side=item["side"],
                )
                for item in items
            ],
            citations=[
                DraftCitation(
                    item_id=c["item_id"],
                    source_page_id=c["source_page_id"],
                    section=c["section"],
                    quote=c["quote"],
                )
                for c in citations
            ],
        )
        return validate_draft(page, sources)

    assert ratio_page(0.09)["rules"]["citation_ratio"]["ok"] is False
    assert ratio_page(0.10)["rules"]["citation_ratio"]["ok"] is True
    assert ratio_page(0.60)["rules"]["citation_ratio"]["ok"] is True
    assert ratio_page(0.61)["rules"]["citation_ratio"]["ok"] is False


def test_secret_scan_redaction_links_and_index_builder(tmp_path):
    secret_values = [
        "sk-abcdefghijklmnop",
        "AKIAABCDEFGHIJKLMNOP",
        "ghp_abcdefghijklmnopqrstuvwx",
        "xoxb-abcdefghijkl",
        "-----BEGIN RSA PRIVATE KEY-----",
        "Bearer abcdefghijkl",
        "password=hunter2pass",
    ]
    for value in secret_values:
        findings = scan_secrets_in_text(f"x {value} y")
        assert findings, value
    assert scan_secrets_in_text("普通文本没有密钥") == []

    payload = _valid_synthesis_payload(
        summary="泄露 " + " ".join(secret_values),
        meta={"nested": {"api_key": "sk-abcdefghijklmnop"}},
    )
    page = parse_draft_payload(payload)
    result = validate_draft(page, {p.id: p for p in _sources()[:2]})
    assert result["rules"]["secrets"]["ok"] is False
    serialized = json.dumps(result, ensure_ascii=False)
    for value in secret_values:
        assert value.replace("password=", "") not in serialized
        assert value not in serialized
    assert "[REDACTED]" in serialized
    assert any(
        error["location"] == "summary"
        for error in result["rules"]["secrets"]["errors"]
    )

    sources = {p.id: p for p in _sources()[:2]}
    approved_target = WikiPage(
        id="w-approved",
        page_type="concept",
        slug="approved-target",
        title="Approved Target",
        status="approved",
    )
    published_target = WikiPage(
        id="w-published",
        page_type="concept",
        slug="published-target",
        title="Published Target",
        status="published",
    )
    draft_target = WikiPage(
        id="w-draft",
        page_type="concept",
        slug="draft-target",
        title="Draft Target",
        status="draft",
    )
    wiki_pages = [approved_target, published_target, draft_target]
    links_payload = _valid_synthesis_payload(
        links=[
            {"kind": "wiki", "target_slug": "approved-target", "label": "A"},
            {"kind": "wiki", "target_slug": "published-target", "label": "P"},
            {"kind": "source", "target_page_id": "s1", "label": "S"},
        ]
    )
    links_result = validate_draft(
        parse_draft_payload(links_payload), sources, wiki_pages=wiki_pages
    )
    assert links_result["rules"]["links"]["ok"] is True
    assert all(link["resolved"] for link in links_result["links"])

    dangling_payload = _valid_synthesis_payload(
        links=[
            {"kind": "wiki", "target_slug": "draft-target"},
            {"kind": "wiki", "target_slug": "missing-page"},
            {"kind": "source", "target_page_id": "s3"},
        ]
    )
    dangling = validate_draft(
        parse_draft_payload(dangling_payload), sources, wiki_pages=wiki_pages
    )
    assert dangling["rules"]["links"]["ok"] is False
    assert not any(link["resolved"] for link in dangling["links"])

    same_batch = validate_draft(
        parse_draft_payload(
            _valid_synthesis_payload(
                links=[{"kind": "wiki", "target_slug": "batch-peer", "label": "B"}]
            )
        ),
        sources,
        wiki_pages=wiki_pages,
        same_batch_slugs={"batch-peer"},
    )
    assert same_batch["rules"]["links"]["ok"] is True

    service, store, _ = _service(tmp_path, llm=FakeLLM([]))
    imported = service.import_draft(dangling_payload)
    service.audit_draft(imported["id"])
    stored = store.get_page(imported["id"])
    assert all(not link.resolved for link in stored.links)
    assert all(link.error for link in stored.links)

    index_pages = [
        WikiPage(
            id="b",
            page_type="concept",
            slug="beta",
            title="Beta",
            status="published",
            docmost_page_id="doc-b",
            docmost_slug_id="slug-b",
        ),
        WikiPage(
            id="a",
            page_type="entity",
            slug="alpha",
            title="Alpha",
            status="published",
            docmost_page_id="doc-a",
            docmost_slug_id="slug-a",
        ),
        WikiPage(
            id="idx",
            page_type="index",
            slug="index",
            title="Index",
            status="published",
            docmost_page_id="doc-idx",
            docmost_slug_id="slug-idx",
        ),
        WikiPage(
            id="draft",
            page_type="concept",
            slug="draft",
            title="Draft",
            status="draft",
            docmost_page_id="doc-draft",
            docmost_slug_id="slug-draft",
        ),
    ]
    idx1 = build_index_content(index_pages, creator_id="wiki-user")
    idx2 = build_index_content(list(reversed(index_pages)), creator_id="wiki-user")
    assert prose_signature(idx1) == prose_signature(idx2)
    assert idx1 == idx2
    mentions = []

    def walk(node):
        if isinstance(node, dict):
            if node.get("type") == "mention":
                mentions.append(node["attrs"])
            for child in node.get("content") or []:
                walk(child)
        elif isinstance(node, list):
            for child in node:
                walk(child)

    walk(idx1)
    assert [m["label"] for m in mentions] == ["Alpha", "Beta"]
    assert [m["entityId"] for m in mentions] == ["doc-a", "doc-b"]
    assert all(m["entityType"] == "page" for m in mentions)
    assert all(m["creatorId"] == "wiki-user" for m in mentions)
    assert all(m["slugId"] for m in mentions)
    assert "Index" not in json.dumps(idx1, ensure_ascii=False)
    assert "Draft" not in json.dumps(idx1, ensure_ascii=False)


# --- Group 4: generation, budget, review -------------------------------


def test_generate_source_summary_and_topic_success(tmp_path):
    llm = FakeLLM([_valid_source_summary_payload(), _valid_synthesis_payload()])
    service, store, sources = _service(tmp_path, llm=llm)
    result = service.generate_source_summary("s1")
    assert result["page_type"] == "source_summary"
    assert result["status"] == "draft"
    assert result["prompt_version"] == "llm-wiki-v1"
    assert result["source_page_ids"] == ["s1"]
    page = store.get_page(result["id"])
    assert page is not None
    assert len(page.items) == 2
    assert len(page.citations) == 2
    assert page.citations[0].source_page_id == "s1"
    assert "llm-wiki-v1" in llm.calls[0]["messages"][0]["content"]
    assert "Docker 基础" in llm.calls[0]["messages"][1]["content"]
    assert "Docker 是一个容器化平台" in llm.calls[0]["messages"][1]["content"]

    topic_result = service.generate_topic("容器平台对比", page_type="synthesis")
    assert topic_result["page_type"] == "synthesis"
    assert set(topic_result["source_page_ids"]) == {"s1", "s2"}
    topic_page = store.get_page(topic_result["id"])
    assert topic_page.prompt_version == "llm-wiki-v1"
    assert len(topic_page.citations) == 4
    assert "容器平台对比" in llm.calls[1]["messages"][1]["content"]
    assert "Kubernetes 编排" in llm.calls[1]["messages"][1]["content"]

    source_records = {record.page_id: record for record in store.list_sources()}
    assert not source_records  # sync not called; no source rows created implicitly
    for source in sources:
        assert source.title and source.content["type"] == "doc"


def test_generate_invalid_model_outputs_leave_no_partial_draft(tmp_path):
    invalid_outputs = [
        "这不是 JSON",
        {"title": "Missing fields"},
        _valid_synthesis_payload(
            citations=[
                {
                    "item_id": "missing-item",
                    "source_page_id": "s1",
                    "section": "概述",
                    "quote": "Docker 是一个容器化平台",
                }
            ]
        ),
        _valid_synthesis_payload(page_type="log"),
        _valid_synthesis_payload(page_type="index"),
        _valid_source_summary_payload(
            citations=[
                {
                    "item_id": "i1",
                    "source_page_id": "s2",
                    "section": "概述",
                    "quote": "Kubernetes 用于编排和管理容器化工作负载",
                },
                {
                    "item_id": "i2",
                    "source_page_id": "s2",
                    "section": "Key Takeaways",
                    "quote": "Kubernetes 提供声明式编排能力",
                },
            ]
        ),
    ]
    for output in invalid_outputs:
        llm = FakeLLM([output])
        service, store, _ = _service(tmp_path, llm=llm)
        with pytest.raises(DraftGenerationError):
            if isinstance(output, dict) and output.get("page_type") == "source_summary":
                service.generate_source_summary("s1")
            else:
                service.generate_source_summary("s1")
        assert store.list_pages() == []
        assert store.counts()["items"] == 0
        assert store.counts()["citations"] == 0

    mismatch_llm = FakeLLM([_valid_synthesis_payload(page_type="entity")])
    mismatch_service, mismatch_store, _ = _service(tmp_path, llm=mismatch_llm)
    with pytest.raises(DraftGenerationError):
        mismatch_service.generate_topic("主题", page_type="concept")
    assert mismatch_store.list_pages() == []

    llm = FakeLLM([])
    service, store, _ = _service(tmp_path, llm=llm)
    with pytest.raises(DraftGenerationError):
        service.generate_topic("主题", page_type="index")
    with pytest.raises(DraftGenerationError):
        service.generate_topic("主题", page_type="log")
    assert llm.calls == []

    with pytest.raises(DraftGenerationError):
        parse_generated_draft("```json\n{\"title\": \"x\"}\n```")


def test_disabled_defaults_and_generation_budget(tmp_path):
    llm = FakeLLM([_valid_source_summary_payload()])
    service, store, _ = _service(tmp_path, enabled=False, llm=llm)
    draft = store.create_draft(parse_draft_payload(_valid_source_summary_payload()))
    disabled_calls = [
        lambda: service.sync_sources(),
        lambda: service.generate_source_summary("s1"),
        lambda: service.generate_topic("主题"),
        lambda: service.import_draft(_valid_synthesis_payload()),
        lambda: service.revise_draft(draft.id, _valid_source_summary_payload()),
        lambda: service.approve_draft(draft.id, actor="admin"),
        lambda: service.publish([draft.id], actor="admin"),
        lambda: service.rollback(draft.id, 1, actor="admin"),
    ]
    assert service.health()["enabled"] is False
    # sync-sources is a read-only source classification operation; only enabled-gated calls reject
    assert disabled_calls[0]()["synced"] == 3
    for call in disabled_calls[1:]:
        with pytest.raises(WikiDisabledError):
            call()
    assert llm.calls == []

    llm2 = FakeLLM(
        [
            _valid_source_summary_payload(),
            _valid_source_summary_payload(),
        ]
    )
    enabled_service, enabled_store, _ = _service(tmp_path, llm=llm2)
    budget = GenerationBudget(max_calls=1, max_tokens=10000)
    first = enabled_service.generate_source_summary("s1", budget=budget)
    assert first["id"]
    assert budget.used_calls == 1
    assert budget.used_tokens == 50
    with pytest.raises(BudgetExhaustedError):
        enabled_service.generate_source_summary("s1", budget=budget)
    assert len(llm2.calls) == 1
    assert len(enabled_store.list_pages()) == 1

    token_budget = GenerationBudget(max_calls=10, max_tokens=50)
    llm3 = FakeLLM(
        [
            {"__content__": json.dumps(_valid_source_summary_payload(), ensure_ascii=False), "__usage__": {"total_tokens": 100}},
            _valid_source_summary_payload(),
        ]
    )
    service3, store3, _ = _service(tmp_path, llm=llm3)
    service3.generate_source_summary("s1", budget=token_budget)
    with pytest.raises(BudgetExhaustedError):
        service3.generate_source_summary("s1", budget=token_budget)
    assert len(llm3.calls) == 1
    assert len(store3.list_pages()) == 1

    estimated = GenerationBudget(max_calls=1, max_tokens=1000)
    estimated.record_response({"content": "x" * 40}, request_text="p" * 40)
    assert estimated.used_tokens > 0
    assert estimated.exhausted is False or estimated.used_calls == 1


def test_export_revise_import_approve_hash_workflow(tmp_path):
    service, store, _ = _service(tmp_path, llm=FakeLLM([]))

    imported = service.import_draft(_valid_synthesis_payload())
    page_id = imported["id"]
    original = store.get_page(page_id)
    assert original.prompt_version == "manual"
    assert set(original.source_page_ids) == {"s1", "s2"}

    exported_json = service.export_draft(page_id, "json")
    exported_md = service.export_draft(page_id, "markdown")
    assert exported_json["title"] == "Docker 与 Kubernetes"
    assert exported_json["content_hash"] == draft_content_hash(original)
    assert len(exported_json["items"]) == 2
    assert len(exported_json["citations"]) == 4
    assert "## 概述" in exported_md
    assert "Docker 是容器化平台" in exported_md
    assert "Docker 是一个容器化平台" in exported_md
    after_export = store.get_page(page_id)
    assert after_export.status == "draft"
    assert after_export.revision == original.revision
    assert after_export.updated_at == original.updated_at

    approved = service.approve_draft(page_id, actor="reviewer@example.com")
    assert approved["status"] == "approved"
    assert approved["approved_by"] == "reviewer@example.com"
    assert approved["approved_content_hash"] == draft_content_hash(after_export)

    revised_payload = _valid_synthesis_payload(
        title="Docker 与 Kubernetes v2",
        items=[
            {"id": "i1", "section": "概述", "text": "修订后的综合说明。"},
            {"id": "i2", "section": "实践", "text": "修订后的实践说明。"},
        ],
    )
    revised = service.revise_draft(page_id, revised_payload)
    assert revised["revision"] == 2
    assert revised["status"] == "draft"
    revised_page = store.get_page(page_id)
    assert revised_page.approved_content_hash == ""
    assert revised_page.approved_by == ""
    assert revised_page.title == "Docker 与 Kubernetes v2"
    assert revised_page.revision == 2

    snapshot = copy.deepcopy(revised_page)
    for bad_payload in (
        _valid_synthesis_payload(citations=[{"item_id": "i1"}]),
        _valid_synthesis_payload(
            citations=[
                {
                    "item_id": "missing",
                    "source_page_id": "s1",
                    "section": "概述",
                    "quote": "Docker 是一个容器化平台",
                }
            ]
        ),
        _valid_synthesis_payload(page_type="index"),
    ):
        with pytest.raises(DraftValidationError):
            service.revise_draft(page_id, bad_payload)
        current = store.get_page(page_id)
        assert current.title == snapshot.title
        assert current.revision == snapshot.revision
        assert current.status == snapshot.status
        assert current.updated_at == snapshot.updated_at

    approved_v2 = service.approve_draft(page_id, actor="reviewer")
    assert approved_v2["status"] == "approved"
    assert approved_v2["approved_content_hash"] != approved["approved_content_hash"]

    bad_import = _valid_synthesis_payload(
        citations=[
            {
                "item_id": "i1",
                "source_page_id": "s1",
                "section": "概述",
                "quote": "Docker 是一个改写的平台",
            }
        ]
    )
    imported_bad = service.import_draft(bad_import)
    with pytest.raises(AuditBlockedError):
        service.approve_draft(imported_bad["id"], actor="reviewer")
    assert store.get_page(imported_bad["id"]).status == "draft"


# --- Group 5: CLI and admin API ----------------------------------------


def test_cli_workflow_and_error_exit_codes(tmp_path, capsys):
    canonical = _write_canonical(tmp_path)
    llm = FakeLLM([_valid_source_summary_payload()])
    store = MemoryWikiStore()
    settings = _settings()
    argv_base = ["--canonical-file", str(canonical)]

    def run(args):
        capsys.readouterr()
        code = cli.main(
            argv_base + args,
            store=store,
            llm=llm,
            settings=settings,
            source_provider=lambda: list(_sources()),
        )
        captured = capsys.readouterr()
        return code, captured.out, captured.err

    code, out, err = run(["schema"])
    assert code == 0
    assert json.loads(out)["schema_ready"] is True

    code, out, err = run(["sync-sources"])
    assert code == 0
    assert json.loads(out)["synced"] == 3

    code, out, err = run(["status"])
    assert code == 0 and json.loads(out)["enabled"] is True

    code, out, err = run(["generate", "--source-page-id", "s1"])
    assert code == 0
    page_id = json.loads(out)["id"]

    code, out, err = run(["list-drafts"])
    assert code == 0 and json.loads(out)["drafts"][0]["id"] == page_id

    code, out, err = run(["audit", page_id])
    assert code == 0 and json.loads(out)["ok"] is True

    code, out, err = run(["approve", page_id, "--actor", "cli-test"])
    assert code == 0 and json.loads(out)["status"] == "approved"

    code, out, err = run(["export", page_id, "--format", "json"])
    assert code == 0 and json.loads(out)["id"] == page_id
    code, out, err = run(["export", page_id, "--format", "markdown"])
    assert code == 0 and out.startswith("# Docker 基础摘要")

    draft_file = tmp_path / "draft.json"
    draft_file.write_text(
        json.dumps(_valid_synthesis_payload(), ensure_ascii=False), encoding="utf-8"
    )
    code, out, err = run(["import", str(draft_file)])
    assert code == 0 and json.loads(out)["slug"] == "docker-kubernetes"

    code, out, err = run(["audit", "missing-page"])
    assert code == 1
    assert "error" in json.loads(err)

    code, out, err = run(["import", str(tmp_path / "missing.json")])
    assert code == 1

    revise_file = tmp_path / "revise.json"
    revise_file.write_text(
        json.dumps(
            _valid_source_summary_payload(title="Docker 基础摘要 v2"),
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    code, out, err = run(["revise", page_id, str(revise_file)])
    assert code == 0 and json.loads(out)["revision"] == 2

    code, out, err = run(["generate"])
    assert code == 2

    disabled_service = WikiService(
        replace(settings, llm_wiki_enabled=False),
        store=MemoryWikiStore(),
        canonical_path=str(canonical),
        source_provider=lambda: list(_sources()),
        llm=FakeLLM([]),
    )
    code = cli.main(
        argv_base + ["generate", "--source-page-id", "s1"],
        store=disabled_service.store,
        llm=None,
        settings=disabled_service.settings,
        source_provider=lambda: list(_sources()),
    )
    assert code == 1


def _api_app(tmp_path, *, llm=None, writer=None, enabled=True):
    canonical = _write_canonical(tmp_path)
    store = MemoryWikiStore()
    service = WikiService(
        _settings(llm_wiki_enabled=enabled),
        store=store,
        source_provider=lambda: list(_sources()),
        llm=llm or FakeLLM([]),
        writer=writer,
        canonical_path=str(canonical),
    )
    app = create_app(
        settings=service.settings,
        role_resolver=lambda uid, wid: "owner" if uid == "u1" else "member",
        session_store=__import__("app.sessions", fromlist=["MemorySessionStore"]).MemorySessionStore(),
        canonical_path=str(canonical),
        wiki_service=service,
        wiki_canonical_path=str(canonical),
    )
    return app, service, store


def test_admin_api_endpoints_auth_and_review_flow(tmp_path):
    llm = FakeLLM([_valid_source_summary_payload()])
    app, service, store = _api_app(tmp_path, llm=llm)
    client = TestClient(app)
    admin_token = make_token(sub="u1", email="admin@example.com")
    user_token = make_token(sub="u2", email="user@example.com")
    admin_headers = {"Authorization": f"Bearer {admin_token}"}
    user_headers = {"Authorization": f"Bearer {user_token}"}

    # Unauthenticated -> 401
    assert client.get("/ai/wiki/drafts").status_code == 401
    assert (
        client.post("/ai/wiki/sync-sources", headers={}).status_code == 401
    )
    assert (
        client.post(
            "/ai/wiki/generate", json={"source_page_id": "s1"}
        ).status_code
        == 401
    )

    # Non-admin -> 403 for every wiki endpoint
    user_checks = [
        ("get", "/ai/wiki/status", None),
        ("get", "/ai/wiki/drafts", None),
        ("get", "/ai/wiki/drafts/missing/export", None),
        ("post", "/ai/wiki/sync-sources", None),
        ("post", "/ai/wiki/sync", None),
        ("post", "/ai/wiki/generate", {"source_page_id": "s1"}),
        ("post", "/ai/wiki/import", _valid_synthesis_payload()),
        ("post", "/ai/wiki/drafts/missing/revise", _valid_synthesis_payload()),
        ("post", "/ai/wiki/drafts/missing/audit", None),
        ("post", "/ai/wiki/drafts/missing/approve", None),
        ("post", "/ai/wiki/publish", {"page_ids": ["missing"]}),
        ("post", "/ai/wiki/drafts/missing/rollback", {"to_revision": 1}),
        ("post", "/ai/wiki/rollback", {"page_id": "missing", "to_revision": 1}),
    ]
    for method, path, body in user_checks:
        func = getattr(client, method)
        kwargs = {"headers": user_headers}
        if body is not None:
            kwargs["json"] = body
        assert func(path, **kwargs).status_code == 403, path

    assert client.post("/ai/wiki/sync-sources", headers=admin_headers).status_code == 200
    assert client.post("/ai/wiki/sync", headers=admin_headers).json()["synced"] == 3
    generate_resp = client.post(
        "/ai/wiki/generate",
        json={"source_page_id": "s1"},
        headers=admin_headers,
    )
    assert generate_resp.status_code == 200
    page_id = generate_resp.json()["id"]
    assert generate_resp.json()["status"] == "draft"

    drafts_resp = client.get("/ai/wiki/drafts", headers=admin_headers)
    assert drafts_resp.status_code == 200
    assert drafts_resp.json()["drafts"][0]["id"] == page_id

    export_resp = client.get(
        f"/ai/wiki/drafts/{page_id}/export", headers=admin_headers
    )
    assert export_resp.status_code == 200
    assert export_resp.json()["draft"]["title"] == "Docker 基础摘要"
    md_resp = client.get(
        f"/ai/wiki/drafts/{page_id}/export?format=markdown",
        headers=admin_headers,
    )
    assert md_resp.status_code == 200
    assert md_resp.json()["content"].startswith("# Docker 基础摘要")

    revise_resp = client.post(
        f"/ai/wiki/drafts/{page_id}/revise",
        json=_valid_source_summary_payload(
            title="Docker 基础摘要 v2",
        ),
        headers=admin_headers,
    )
    assert revise_resp.status_code == 200
    assert revise_resp.json()["revision"] == 2

    import_resp = client.post(
        "/ai/wiki/import",
        json={"draft": _valid_synthesis_payload()},
        headers=admin_headers,
    )
    assert import_resp.status_code == 200
    imported_id = import_resp.json()["id"]

    audit_resp = client.post(
        f"/ai/wiki/drafts/{page_id}/audit", headers=admin_headers
    )
    assert audit_resp.status_code == 200
    assert audit_resp.json()["ok"] is True

    approve_resp = client.post(
        f"/ai/wiki/drafts/{page_id}/approve", headers=admin_headers
    )
    assert approve_resp.status_code == 200
    assert approve_resp.json()["status"] == "approved"
    assert approve_resp.json()["approved_by"] == "admin@example.com"

    # Invalid API inputs return 4xx rather than changing state
    assert (
        client.post(
            "/ai/wiki/generate", json={}, headers=admin_headers
        ).status_code
        == 400
    )
    assert (
        client.post(
            f"/ai/wiki/drafts/{page_id}/revise",
            json={"title": "broken"},
            headers=admin_headers,
        ).status_code
        == 400
    )
    assert client.get(
        "/ai/wiki/drafts/missing/export", headers=admin_headers
    ).status_code == 404
    assert client.get("/ai/wiki/status", headers=admin_headers).json()["enabled"] is True
    assert store.get_page(imported_id) is not None
    assert service.export_draft(page_id, "json")["revision"] == 2
