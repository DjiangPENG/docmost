import asyncio
import copy
import json
import re
import sys
import threading
import time
from dataclasses import replace
from pathlib import Path

import psycopg
import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).parent))

from test_wiki_phase2 import (  # noqa: E402
    FakeLLM,
    _settings,
    _source_content,
    _sources,
    _valid_source_summary_payload,
    _valid_synthesis_payload,
    _write_canonical,
    make_token,
)
from test_wiki_publish import FakeDocmostWikiWriter  # noqa: E402

from app.config import Settings  # noqa: E402
from app.main import create_app  # noqa: E402
from app.sessions import MemorySessionStore  # noqa: E402
from app.wiki import cli  # noqa: E402
from app.wiki.auto_maintenance import (  # noqa: E402
    AutoMaintenanceConfig,
    COMMENTS_SOFT_EDGE_STATUS,
    WikiAutoMaintenanceScheduler,
    WikiAutoMaintenanceService,
    chapter_title_matches,
    normalize_topic_text,
    topic_identity,
)
from app.wiki.errors import (  # noqa: E402
    ApprovalRequiredError,
    AutoMaintenanceDisabledError,
    CycleRunningError,
    SuggestionConflictError,
    WikiNotFoundError,
)
from app.wiki.rules import draft_content_hash, parse_draft_payload  # noqa: E402
from app.wiki.schema import (  # noqa: E402
    WIKI_AUTO_MAINTENANCE_SCHEMA_SQL,
    WIKI_AUTO_MAINTENANCE_TABLES,
)
from app.wiki.service import WikiService  # noqa: E402
from app.wiki.sources import SourcePage  # noqa: E402
from app.wiki.store import (  # noqa: E402
    AutoMaintenanceJob,
    MemoryWikiStore,
    PostgresWikiStore,
    StaleJobLeaseError,
    WikiPage,
    WikiTopic,
)


class Clock:
    def __init__(self, now=1000.0):
        self.now = float(now)

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += float(seconds)


def _chapter_sources():
    base = _sources()
    return [
        SourcePage(
            id=base[0].id,
            title="第 1 章 Docker 基础",
            slug_id=base[0].slug_id,
            space_id=base[0].space_id,
            space_slug=base[0].space_slug,
            workspace_id=base[0].workspace_id,
            content=copy.deepcopy(base[0].content),
            updated_at=base[0].updated_at,
        ),
        SourcePage(
            id=base[1].id,
            title="第 2 章 Kubernetes 编排",
            slug_id=base[1].slug_id,
            space_id=base[1].space_id,
            space_slug=base[1].space_slug,
            workspace_id=base[1].workspace_id,
            content=copy.deepcopy(base[1].content),
            updated_at=base[1].updated_at,
        ),
        SourcePage(
            id=base[2].id,
            title="归档课程页",
            slug_id=base[2].slug_id,
            space_id=base[2].space_id,
            space_slug=base[2].space_slug,
            workspace_id=base[2].workspace_id,
            content=copy.deepcopy(base[2].content),
            updated_at=base[2].updated_at,
        ),
        SourcePage(
            id="s4",
            title="普通课程",
            slug_id="slug-s4",
            space_id="space1",
            space_slug="general",
            workspace_id="w1",
            content=_source_content(
                [
                    ("概述", "普通课程用于说明非章节内容。"),
                    ("Key Takeaways", "普通内容不参与章节自动补齐。"),
                ]
            ),
            updated_at=400.0,
        ),
    ]


def _summary_payload_s2(**overrides):
    payload = {
        "title": "Kubernetes 编排摘要",
        "slug": "kubernetes-summary",
        "page_type": "source_summary",
        "summary": "Kubernetes 来源页摘要。",
        "items": [
            {
                "id": "i1",
                "section": "概述",
                "text": "Kubernetes 用于编排容器化工作负载。",
            },
            {
                "id": "i2",
                "section": "Key Takeaways",
                "text": "Kubernetes 提供声明式编排能力。",
            },
        ],
        "citations": [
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
        ],
        "links": [],
        "meta": {},
    }
    payload.update(overrides)
    return payload


def _comparison_payload(**overrides):
    dimensions = ["定义与定位", "核心机制", "适用场景", "优点"]
    items = []
    citations = []
    index = 0
    for dimension in dimensions:
        for side in ("left", "right"):
            index += 1
            item_id = f"{side[0]}{index}"
            items.append(
                {
                    "id": item_id,
                    "section": dimension,
                    "side": side,
                    "text": f"{dimension} 的 {side} 侧对比说明文本。",
                }
            )
            if side == "left":
                citations.append(
                    {
                        "item_id": item_id,
                        "source_page_id": "s1",
                        "section": "概述",
                        "quote": "Docker 是一个容器化平台",
                    }
                )
            else:
                citations.append(
                    {
                        "item_id": item_id,
                        "source_page_id": "s2",
                        "section": "概述",
                        "quote": "Kubernetes 用于编排和管理容器化工作负载",
                    }
                )
    payload = {
        "title": "Docker vs Kubernetes",
        "slug": "docker-vs-kubernetes",
        "page_type": "comparison",
        "summary": "Docker 与 Kubernetes 对比。",
        "items": items,
        "citations": citations,
        "links": [],
        "meta": {},
    }
    payload.update(overrides)
    return payload


def _make_auto(
    tmp_path,
    *,
    sources=None,
    llm=None,
    writer=None,
    canonical=None,
    archived=None,
    clock=None,
    settings=None,
    store=None,
    canonical_path=None,
    **overrides,
):
    page_sources = list(_sources() if sources is None else sources)
    canonical_file = canonical_path or _write_canonical(
        tmp_path,
        canonical=["s1", "s2"] if canonical is None else canonical,
        archived=["s3"] if archived is None else archived,
    )
    if settings is None:
        values = {
            "llm_wiki_enabled": True,
            "llm_wiki_auto_maintenance": True,
            "llm_wiki_auto_publish": False,
            "llm_wiki_organizer_enabled": False,
            "llm_wiki_auto_backfill_chapters": False,
            "llm_wiki_auto_topic_discovery": False,
            "llm_wiki_comments_enabled": False,
            "llm_wiki_debounce_seconds": 0,
            "llm_wiki_scan_interval": 900,
            "llm_wiki_max_calls": 10,
            "llm_wiki_max_tokens": 60000,
        }
        short_names = {
            "backfill_chapters": "llm_wiki_auto_backfill_chapters",
            "topic_discovery": "llm_wiki_auto_topic_discovery",
            "stale_seconds": "llm_wiki_job_stale_seconds",
        }
        for key, value in overrides.items():
            mapped = short_names.get(key, key)
            values[mapped if mapped.startswith("llm_wiki_") else f"llm_wiki_{mapped}"] = value
        settings = _settings(**values)
    store = store or MemoryWikiStore()
    llm = llm or FakeLLM([])
    wiki = WikiService(
        settings,
        store=store,
        source_provider=lambda: list(page_sources),
        llm=llm,
        writer=writer,
        canonical_path=str(canonical_file),
    )
    auto_clock = clock or Clock(1000.0)
    auto = WikiAutoMaintenanceService(settings, wiki, clock=auto_clock)
    auto.ensure_schema()
    return auto, wiki, store, llm, page_sources, canonical_file


def _seed_page(store, payload, *, now=900.0):
    page = parse_draft_payload(payload)
    page.created_at = now
    return store.create_draft(page)


# --- Config, schema, defaults -------------------------------------------


def test_auto_defaults_effective_boundary_and_config(tmp_path):
    defaults = Settings()
    assert defaults.llm_wiki_auto_maintenance is False
    assert defaults.llm_wiki_auto_publish is False
    assert defaults.llm_wiki_organizer_enabled is False
    assert defaults.llm_wiki_auto_backfill_chapters is False
    assert defaults.llm_wiki_auto_topic_discovery is False
    assert defaults.llm_wiki_comments_enabled is False
    cfg = AutoMaintenanceConfig.from_settings(defaults)
    assert cfg.effective is False
    assert cfg.scan_interval == 900
    assert cfg.debounce_seconds == 120
    assert cfg.max_calls == 10
    assert cfg.max_tokens == 60000

    invalid_cfg = AutoMaintenanceConfig.from_settings(
        _settings(
            llm_wiki_scan_interval=0,
            llm_wiki_lint_interval=-1,
            llm_wiki_dream_interval=0,
            llm_wiki_job_stale_seconds=0,
            llm_wiki_max_attempts=0,
            llm_wiki_max_jobs=0,
            llm_wiki_max_calls=0,
            llm_wiki_max_tokens=0,
        )
    )
    assert invalid_cfg.scan_interval == 900
    assert invalid_cfg.lint_interval == 86400
    assert invalid_cfg.dream_interval == 86400
    assert invalid_cfg.stale_seconds == 1800
    assert invalid_cfg.max_attempts == 3
    assert invalid_cfg.max_jobs == 10
    assert invalid_cfg.max_calls == 0
    assert invalid_cfg.max_tokens == 0
    assert "llm_budget_zero_llm_calls_disabled" in invalid_cfg.diagnostics

    for wiki_enabled, auto_enabled in ((True, False), (False, True)):
        store = MemoryWikiStore()
        llm = FakeLLM([])
        settings = _settings(
            llm_wiki_enabled=wiki_enabled,
            llm_wiki_auto_maintenance=auto_enabled,
        )
        wiki = WikiService(
            settings,
            store=store,
            source_provider=lambda: list(_sources()),
            llm=llm,
            canonical_path=str(_write_canonical(tmp_path)),
        )
        auto = WikiAutoMaintenanceService(settings, wiki, clock=Clock())
        assert auto.config.effective is False
        health = auto.health_status()
        assert health["configured"] is auto_enabled
        assert health["enabled"] is False
        assert health["effective"] is False
        assert health["status"] == "disabled"
        assert health["schema_ready"] is False
        assert health["comments_soft_edge"] == COMMENTS_SOFT_EDGE_STATUS
        with pytest.raises(AutoMaintenanceDisabledError):
            auto.run_cycle(trigger="manual")
        assert store.auto_schema_ready is False
        assert store.list_cycles() == []
        assert store.list_jobs() == []
        assert llm.calls == []


def test_auto_schema_idempotent_and_postgres_ensure(monkeypatch):
    assert WIKI_AUTO_MAINTENANCE_TABLES == (
        "wiki_pending_changes",
        "wiki_jobs",
        "wiki_cycles",
        "wiki_topics",
    )
    statements = [
        statement.strip()
        for statement in WIKI_AUTO_MAINTENANCE_SCHEMA_SQL.split(";")
        if statement.strip()
    ]
    assert statements
    for statement in statements:
        upper = statement.upper()
        assert upper.startswith("CREATE TABLE IF NOT EXISTS") or upper.startswith(
            "CREATE UNIQUE INDEX IF NOT EXISTS"
        ) or upper.startswith("CREATE INDEX IF NOT EXISTS")
        for pattern in (
            r"\bDROP\s+TABLE\b",
            r"\bALTER\s+TABLE\b",
            r"\bDELETE\s+FROM\b",
            r"\bTRUNCATE\b",
            r"\bUPDATE\s+",
        ):
            assert not re.search(pattern, upper), pattern
    for table in WIKI_AUTO_MAINTENANCE_TABLES:
        assert f"CREATE TABLE IF NOT EXISTS {table}" in WIKI_AUTO_MAINTENANCE_SCHEMA_SQL

    store = MemoryWikiStore()
    assert store.auto_schema_ready is False
    store.ensure_auto_maintenance_schema()
    store.ensure_auto_maintenance_schema()
    assert store.auto_schema_ready is True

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
    postgres = PostgresWikiStore("postgresql://stub")
    assert postgres.auto_schema_ready is False
    postgres.ensure_auto_maintenance_schema()
    postgres.ensure_auto_maintenance_schema()
    assert postgres.auto_schema_ready is True
    ddl_calls = [sql for sql in executed if "CREATE TABLE" in sql]
    assert len(ddl_calls) == 2
    assert all("CREATE TABLE IF NOT EXISTS" in sql for sql in ddl_calls)


def test_auto_schema_failure_isolated_and_sanitized(tmp_path):
    class FailingAutoStore(MemoryWikiStore):
        def ensure_auto_maintenance_schema(self):
            raise RuntimeError(
                "schema failed password=super-secret-db-pass token=abc123secret"
            )

    canonical = _write_canonical(tmp_path, canonical=["s1"], archived=[])
    settings = _settings(llm_wiki_auto_maintenance=True, llm_wiki_auto_backfill_chapters=True)
    store = FailingAutoStore()
    llm = FakeLLM([])
    wiki = WikiService(
        settings,
        store=store,
        source_provider=lambda: list(_chapter_sources()[:1]),
        llm=llm,
        canonical_path=str(canonical),
    )
    auto = WikiAutoMaintenanceService(settings, wiki, clock=Clock(1000.0))
    app = create_app(
        settings=settings,
        role_resolver=lambda uid, wid: "owner",
        session_store=MemorySessionStore(),
        canonical_path=str(canonical),
        wiki_service=wiki,
        wiki_canonical_path=str(canonical),
        wiki_auto_service=auto,
        start_auto_maintenance_scheduler=True,
    )
    with TestClient(app) as client:
        body = client.get("/ai/healthz").json()
        section = body["wiki_auto_maintenance"]
        assert section["effective"] is True
        assert section["status"] == "error"
        assert section["schema_ready"] is False
        assert section["scheduler_running"] is False
        assert "super-secret-db-pass" not in json.dumps(body, ensure_ascii=False)
        assert "abc123secret" not in json.dumps(body, ensure_ascii=False)
        assert "REDACTED" in section["last_error"]
        assert client.get("/ai/health").status_code == 200
        assert set(body["llm_wiki"]) == {
            "enabled",
            "prompt_version",
            "schema_ready",
            "counts",
            "human_conflict",
            "credentials_configured",
            "last_error",
        }
        assert store.list_cycles() == []
        assert llm.calls == []
    failed_report = auto.run_cycle(trigger="manual", now=1000.0)
    assert failed_report["status"] == "failed"
    assert set(failed_report["llm"]) >= {
        "calls",
        "tokens",
        "budget_max_calls",
        "budget_max_tokens",
        "exhausted",
    }
    assert "jobs" in failed_report and "auto_publish" in failed_report
    assert failed_report["errors"][0]["code"] == "auto_schema_failed"
    assert "super-secret-db-pass" not in json.dumps(failed_report, ensure_ascii=False)
    assert llm.calls == []


# --- Ledger, debounce, queue, retries, stale, budget --------------------


def test_source_ledger_detects_changes_removes_and_dedupes(tmp_path):
    clock = Clock(1000.0)
    sources = _chapter_sources()[:3]
    auto, wiki, store, llm, page_sources, _ = _make_auto(
        tmp_path,
        sources=sources,
        canonical=["s1", "s2"],
        archived=["s3"],
        debounce_seconds=120,
        clock=clock,
    )
    report = auto.run_cycle(trigger="startup", now=1000.0)
    assert report["source_changes"]["added"] == 3
    changes = store.list_pending_changes()
    assert len(changes) == 3
    by_source = {change.source_page_id: change for change in changes}
    assert by_source["s1"].status == "pending"
    assert by_source["s2"].status == "pending"
    assert by_source["s3"].status == "paused"
    assert by_source["s3"].pause_reason == "awaiting_manual_review"
    assert all(change.available_at == 1120.0 for change in changes)
    assert report["llm"]["calls"] == 0
    assert llm.calls == []

    repeat = auto.run_cycle(trigger="schedule", now=1000.0)
    assert repeat["source_changes"] == {
        "added": 0,
        "content_changed": 0,
        "category_changed": 0,
        "removed": 0,
    }
    assert len(store.list_pending_changes()) == 3

    page_sources[0] = SourcePage(
        id="s1",
        title="第 1 章 Docker 基础",
        slug_id="slug-s1",
        space_id="space1",
        space_slug="general",
        workspace_id="w1",
        content=_source_content(
            [
                ("概述", "Docker 更新后的内容，用于变更测试。"),
                ("Key Takeaways", "更新后的容器交付结论。"),
            ]
        ),
        updated_at=500.0,
    )
    changed = auto.run_cycle(trigger="schedule", now=1300.0)
    assert changed["source_changes"]["content_changed"] == 1
    assert len(store.list_pending_changes()) == 4

    page_sources.pop(1)
    removed_report = auto.run_cycle(trigger="schedule", now=1600.0)
    assert removed_report["source_changes"]["removed"] == 1
    removed = [
        change
        for change in store.list_pending_changes()
        if change.change_type == "removed"
    ]
    assert len(removed) == 1
    assert removed[0].source_page_id == "s2"
    assert removed[0].status == "paused"
    assert removed[0].pause_reason == "source_removed"

    repeat_removed = auto.run_cycle(trigger="schedule", now=1900.0)
    assert repeat_removed["source_changes"]["removed"] == 0
    assert len(store.list_pending_changes()) == 5

    page_sources.append(_chapter_sources()[1])
    readded = auto.run_cycle(trigger="schedule", now=2200.0)
    # The original active pending "added" event still exists for the same
    # source/content/change-type, so re-adding dedupes instead of duplicating.
    assert readded["source_changes"]["added"] == 0
    assert len(store.list_pending_changes()) == 5
    still_pending = [
        change
        for change in store.list_pending_changes()
        if change.source_page_id == "s2"
    ]
    assert any(
        change.change_type == "added" and change.status == "pending"
        for change in still_pending
    )


def test_chapter_backfill_debounce_watermark_and_prompt_version(tmp_path, monkeypatch):
    clock = Clock(1000.0)
    canonical = _write_canonical(tmp_path, canonical=["s1"], archived=[])
    sources = _chapter_sources()[:1]
    summary_llm = FakeLLM([_valid_source_summary_payload()])
    auto, wiki, store, llm, page_sources, canonical_file = _make_auto(
        tmp_path,
        sources=sources,
        llm=summary_llm,
        canonical_path=canonical,
        backfill_chapters=True,
        debounce_seconds=120,
        clock=clock,
    )
    first = auto.run_cycle(trigger="startup", now=1000.0)
    assert first["jobs"]["claimed"] == 0
    assert first["llm"]["calls"] == 0
    assert llm.calls == []
    assert len(store.list_pending_changes()) == 1
    jobs = store.list_jobs(job_type="chapter_summary")
    assert len(jobs) == 1
    assert jobs[0].status == "pending"
    assert jobs[0].available_at == 1120.0

    early = auto.run_cycle(trigger="schedule", now=1070.0)
    assert early["llm"]["calls"] == 0
    assert llm.calls == []

    done = auto.run_cycle(trigger="schedule", now=1120.0)
    assert done["llm"]["calls"] == 1
    assert done["drafts"]["created"] == 1
    assert len(llm.calls) == 1
    pages = store.list_pages()
    assert len(pages) == 1
    page = pages[0]
    assert page.page_type == "source_summary"
    assert page.status == "draft"
    assert page.source_page_ids == ["s1"]
    assert page.prompt_version == "llm-wiki-v1"
    assert page.slug == "docker-basics"
    source = store.list_sources()[0]
    assert source.processed_hash == source.content_hash
    ledger = store.list_pending_changes()[0]
    assert ledger.status == "done"
    assert store.list_jobs(job_type="chapter_summary")[0].status == "done"
    assert store.list_jobs(job_type="chapter_summary")[0].attempts == 1

    steady = auto.run_cycle(trigger="schedule", now=1500.0)
    assert steady["llm"]["calls"] == 0
    assert len(llm.calls) == 1
    assert len(store.list_pages()) == 1
    health = auto.health_status()
    assert health["latest_cycle_report"]["cycle_id"] == steady["cycle_id"]
    assert health["llm"]["calls"] == 0
    assert health["queue"]["done"] >= 1

    new_settings = replace(
        auto.settings, llm_wiki_prompt_version="llm-wiki-v2"
    )
    new_llm = FakeLLM([_valid_source_summary_payload(title="Docker 基础摘要 v2")])
    new_wiki = WikiService(
        new_settings,
        store=store,
        source_provider=lambda: list(page_sources),
        llm=new_llm,
        canonical_path=str(canonical_file),
    )
    new_auto = WikiAutoMaintenanceService(
        new_settings, new_wiki, clock=clock
    )
    new_auto.ensure_schema()
    revised = new_auto.run_cycle(trigger="manual", now=2000.0)
    assert revised["llm"]["calls"] == 1
    assert revised["drafts"]["reused"] >= 1
    assert len(new_llm.calls) == 1
    assert len(store.list_pages()) == 1
    revised_page = store.list_pages()[0]
    assert revised_page.id == page.id
    assert revised_page.revision == 2
    assert revised_page.prompt_version == "llm-wiki-v2"


def test_backfill_only_chapters_skips_non_chapter_and_manual_pages(tmp_path):
    assert chapter_title_matches("第 1 章 Docker 基础")
    assert chapter_title_matches("第1章")
    assert chapter_title_matches("第十二章 总结")
    assert not chapter_title_matches("Docker 基础")
    assert not chapter_title_matches("第章")

    canonical = _write_canonical(
        tmp_path, canonical=["s1", "s2", "s4"], archived=["s3"]
    )
    sources = [*_chapter_sources()[:1], _chapter_sources()[3]]
    llm = FakeLLM([_valid_source_summary_payload()])
    auto, wiki, store, _, _, _ = _make_auto(
        tmp_path,
        sources=sources,
        llm=llm,
        canonical_path=canonical,
        backfill_chapters=True,
        clock=Clock(1000.0),
    )
    report = auto.run_cycle(trigger="startup", now=1000.0)
    assert report["llm"]["calls"] == 1
    assert len(store.list_pages()) == 1
    assert store.list_pages()[0].source_page_ids == ["s1"]
    assert len(llm.calls) == 1

    # Seed a human-edited summary target and ensure no LLM call/overwrite.
    canonical2 = _write_canonical(tmp_path, canonical=["s1"], archived=[])
    existing = parse_draft_payload(_valid_source_summary_payload(title="人工版本"))
    existing.source_page_ids = ["s1"]
    existing.prompt_version = "llm-wiki-v1"
    store2 = MemoryWikiStore()
    seeded = store2.create_draft(existing)
    store2.set_human_conflict(seeded.id, True, False)
    llm2 = FakeLLM([])
    auto2, _, _, _, _, _ = _make_auto(
        tmp_path,
        store=store2,
        sources=_chapter_sources()[:1],
        llm=llm2,
        canonical_path=canonical2,
        backfill_chapters=True,
        auto_publish=True,
        clock=Clock(1000.0),
    )
    paused = auto2.run_cycle(trigger="startup", now=1000.0)
    assert llm2.calls == []
    assert paused["llm"]["calls"] == 0
    assert paused["jobs"]["paused"] == 1
    assert paused["pause_reasons"]["human_edited"] == 1
    assert paused["auto_publish"]["skipped"] == 1
    assert paused["auto_publish"]["reasons"]["human_edited"] == 1
    assert store2.get_page(seeded.id).title == "人工版本"
    jobs = store2.list_jobs(job_type="chapter_summary")
    assert len(jobs) == 1 and jobs[0].status == "paused"
    assert jobs[0].pause_reason == "human_edited"


def test_max_jobs_limit_and_no_change_cycle_zero_llm(tmp_path):
    clock = Clock(1000.0)
    canonical = _write_canonical(tmp_path, canonical=["s1", "s2"], archived=[])
    sources = _chapter_sources()[:2]
    llm = FakeLLM([_valid_source_summary_payload(), _summary_payload_s2()])
    auto, wiki, store, _, _, _ = _make_auto(
        tmp_path,
        sources=sources,
        llm=llm,
        canonical_path=canonical,
        backfill_chapters=True,
        max_jobs=1,
        clock=clock,
    )
    first = auto.run_cycle(trigger="startup", now=1000.0)
    assert first["jobs"]["claimed"] == 1
    assert first["jobs"]["done"] == 1
    assert first["jobs"]["deferred"] == 1
    assert first["llm"]["calls"] == 1
    assert len(llm.calls) == 1
    assert len(store.list_pages()) == 1

    second = auto.run_cycle(trigger="schedule", now=1900.0)
    assert second["jobs"]["claimed"] == 1
    assert second["jobs"]["done"] == 1
    assert second["jobs"]["deferred"] == 0
    assert second["llm"]["calls"] == 1
    assert len(llm.calls) == 2
    assert len(store.list_pages()) == 2

    steady = auto.run_cycle(trigger="schedule", now=2000.0)
    assert steady["llm"]["calls"] == 0
    assert steady["jobs"]["claimed"] == 0
    assert len(llm.calls) == 2


def test_retry_and_max_attempts_and_stale_recovery(tmp_path):
    clock = Clock(1000.0)
    canonical = _write_canonical(tmp_path, canonical=["s1"], archived=[])
    llm = FakeLLM(
        [
            RuntimeError("upstream failed password=super-secret"),
            _valid_source_summary_payload(),
        ]
    )
    auto, wiki, store, _, page_sources, _ = _make_auto(
        tmp_path,
        sources=_chapter_sources()[:1],
        llm=llm,
        canonical_path=canonical,
        backfill_chapters=True,
        max_attempts=2,
        scan_interval=900,
        clock=clock,
    )
    failed = auto.run_cycle(trigger="startup", now=1000.0)
    assert failed["jobs"]["claimed"] == 1
    assert failed["jobs"]["failed"] == 1
    assert failed["jobs"]["retried"] == 1
    assert failed["retries"] == 1
    assert failed["llm"]["calls"] == 1
    assert failed["status"] == "partial"
    assert len(store.list_pages()) == 0
    job = store.list_jobs(job_type="chapter_summary")[0]
    assert job.status == "failed"
    assert job.attempts == 1
    assert job.available_at == 1900.0
    assert "super-secret" not in job.last_error
    assert "super-secret" not in json.dumps(failed, ensure_ascii=False)
    health = auto.health_status()
    assert health["queue"]["failed"] == 1
    assert health["retries"] == 1
    assert "super-secret" not in health["last_error"]

    done = auto.run_cycle(trigger="schedule", now=1900.0)
    assert done["jobs"]["done"] == 1
    assert done["jobs"]["failed"] == 0
    assert done["llm"]["calls"] == 1
    assert len(llm.calls) == 2
    assert len(store.list_pages()) == 1
    job = store.list_jobs(job_type="chapter_summary")[0]
    assert job.status == "done"
    assert job.attempts == 2

    # Max attempts exhaustion on a separate store.
    canonical2 = _write_canonical(tmp_path, canonical=["s1"], archived=[])
    llm2 = FakeLLM([RuntimeError("bad"), RuntimeError("still bad")])
    auto2, _, store2, _, _, _ = _make_auto(
        tmp_path,
        sources=_chapter_sources()[:1],
        llm=llm2,
        canonical_path=canonical2,
        backfill_chapters=True,
        max_attempts=1,
        scan_interval=900,
        clock=Clock(1000.0),
    )
    first = auto2.run_cycle(trigger="startup", now=1000.0)
    assert first["jobs"]["failed"] == 1
    assert first["jobs"]["retried"] == 0
    job2 = store2.list_jobs(job_type="chapter_summary")[0]
    assert job2.status == "failed" and job2.finished_at is not None
    next_cycle = auto2.run_cycle(trigger="schedule", now=1900.0)
    assert next_cycle["jobs"]["claimed"] == 0
    assert next_cycle["llm"]["calls"] == 0
    assert len(llm2.calls) == 1

    # Stale applying recovery + optimistic lease check.
    canonical3 = _write_canonical(tmp_path, canonical=[], archived=[])
    auto3, _, store3, llm3, _, _ = _make_auto(
        tmp_path,
        sources=[],
        llm=FakeLLM([]),
        canonical_path=canonical3,
        stale_seconds=5,
        clock=Clock(1000.0),
    )
    stale_job = store3.create_or_get_job(
        AutoMaintenanceJob(
            job_key="stale-job",
            job_type="lint",
            status="applying",
            attempts=1,
            available_at=100.0,
            claimed_at=100.0,
            claimed_by="old-worker",
            created_at=100.0,
            updated_at=100.0,
        )
    )
    recovered = auto3.run_cycle(trigger="manual", now=1000.0)
    assert recovered["timeouts"] == 1
    assert recovered["jobs"]["stale_recovered"] == 1
    assert recovered["jobs"]["done"] == 1
    refreshed = store3.get_job(stale_job.id)
    assert refreshed.status == "done"
    assert refreshed.attempts == 2
    assert recovered["jobs"]["retried"] == 1

    lease_job = store3.create_or_get_job(
        AutoMaintenanceJob(
            job_key="lease-job", job_type="lint", available_at=1.0
        )
    )
    claimed = store3.claim_jobs(now=2000.0, limit=1, owner="a", max_attempts=3)
    assert len(claimed) == 1
    stale_copy = copy.deepcopy(claimed[0])
    stale_copy.claimed_at = 1999.0
    with pytest.raises(StaleJobLeaseError):
        store3.update_job(stale_copy, expected_claimed_at=1999.0)


def test_cycle_budget_calls_and_tokens_exhaustion(tmp_path):
    clock = Clock(1000.0)
    canonical = _write_canonical(tmp_path, canonical=["s1", "s2"], archived=[])
    sources = _chapter_sources()[:2]
    llm = FakeLLM([_valid_source_summary_payload(), _summary_payload_s2()])
    auto, wiki, store, _, _, _ = _make_auto(
        tmp_path,
        sources=sources,
        llm=llm,
        canonical_path=canonical,
        backfill_chapters=True,
        max_calls=1,
        max_jobs=10,
        clock=clock,
    )
    first = auto.run_cycle(trigger="startup", now=1000.0)
    assert first["llm"]["calls"] == 1
    assert first["llm"]["exhausted"] is True
    assert first["jobs"]["claimed"] == 1
    assert first["jobs"]["done"] == 1
    assert first["deferred"] == 1
    assert first["status"] == "partial"
    assert len(llm.calls) == 1
    assert len(store.list_pages()) == 1
    pending = [
        job
        for job in store.list_jobs(job_type="chapter_summary")
        if job.status == "pending"
    ]
    assert len(pending) == 1 and pending[0].attempts == 0

    second = auto.run_cycle(trigger="schedule", now=1000.0)
    assert second["llm"]["calls"] == 1
    assert second["deferred"] == 0
    assert second["status"] == "succeeded"
    assert len(llm.calls) == 2
    assert len(store.list_pages()) == 2

    # Token budget exhaustion.
    canonical2 = _write_canonical(tmp_path, canonical=["s1", "s2"], archived=[])
    usage_payload = {
        "__content__": json.dumps(
            _valid_source_summary_payload(), ensure_ascii=False
        ),
        "__usage__": {"total_tokens": 100},
    }
    llm2 = FakeLLM([usage_payload, _summary_payload_s2()])
    auto2, _, store2, _, _, _ = _make_auto(
        tmp_path,
        sources=sources,
        llm=llm2,
        canonical_path=canonical2,
        backfill_chapters=True,
        max_calls=10,
        max_tokens=50,
        clock=Clock(1000.0),
    )
    token_report = auto2.run_cycle(trigger="startup", now=1000.0)
    assert token_report["llm"]["calls"] == 1
    assert token_report["llm"]["tokens"] == 100
    assert token_report["llm"]["exhausted"] is True
    assert token_report["deferred"] == 1
    assert len(llm2.calls) == 1
    assert len(store2.list_pages()) == 1

    # Zero budget never calls LLM and keeps the job retryable.
    canonical3 = _write_canonical(tmp_path, canonical=["s1"], archived=[])
    llm3 = FakeLLM([])
    auto3, _, store3, _, _, _ = _make_auto(
        tmp_path,
        sources=_chapter_sources()[:1],
        llm=llm3,
        canonical_path=canonical3,
        backfill_chapters=True,
        max_calls=0,
        max_tokens=0,
        clock=Clock(1000.0),
    )
    zero = auto3.run_cycle(trigger="startup", now=1000.0)
    assert zero["llm"]["calls"] == 0
    assert zero["llm"]["exhausted"] is True
    assert zero["deferred"] == 1
    assert llm3.calls == []
    zero_job = store3.list_jobs(job_type="chapter_summary")[0]
    assert zero_job.status == "pending"
    assert zero_job.attempts == 0


# --- Periodic, scheduling, concurrency ----------------------------------


def test_lint_dream_rotation_is_deterministic_zero_llm(tmp_path):
    clock = Clock(1000.0)
    canonical = _write_canonical(tmp_path, canonical=["s1"], archived=[])
    llm = FakeLLM([])
    auto, wiki, store, _, _, _ = _make_auto(
        tmp_path,
        sources=_chapter_sources()[:1],
        llm=llm,
        canonical_path=canonical,
        clock=clock,
    )
    startup = auto.run_cycle(trigger="startup", now=1000.0)
    assert startup["llm"]["calls"] == 0
    assert store.list_jobs(job_type="lint") == []
    assert store.list_jobs(job_type="dream") == []

    before_due = auto.run_cycle(trigger="schedule", now=1000.0 + 86399.0)
    assert before_due["llm"]["calls"] == 0
    assert store.list_jobs(job_type="lint") == []
    assert store.list_jobs(job_type="dream") == []

    due = auto.run_cycle(trigger="schedule", now=1000.0 + 86400.0)
    assert due["llm"]["calls"] == 0
    assert llm.calls == []
    lint_jobs = store.list_jobs(job_type="lint", status="done")
    dream_jobs = store.list_jobs(job_type="dream", status="done")
    assert len(lint_jobs) == 1
    assert len(dream_jobs) == 1
    assert due["jobs"]["done"] >= 2
    assert "findings" in due["lint"]
    assert "findings" in due["dream"]

    not_due_again = auto.run_cycle(
        trigger="schedule", now=1000.0 + 86400.0 + 10.0
    )
    assert len(store.list_jobs(job_type="lint", status="done")) == 1
    assert len(store.list_jobs(job_type="dream", status="done")) == 1
    assert not_due_again["llm"]["calls"] == 0


def test_cycle_lock_and_atomic_claim_concurrency(tmp_path):
    canonical = _write_canonical(tmp_path, canonical=["s1"], archived=[])
    auto, wiki, store, llm, _, _ = _make_auto(
        tmp_path,
        sources=_chapter_sources()[:1],
        llm=FakeLLM([]),
        canonical_path=canonical,
        clock=Clock(1000.0),
    )
    assert store.acquire_cycle_lock("external", 1000.0) is True
    assert store.acquire_cycle_lock("second", 1000.0) is False
    with pytest.raises(CycleRunningError):
        auto.run_cycle(trigger="manual", now=1000.0, raise_if_busy=True)
    skipped = auto.run_cycle(
        trigger="schedule", now=1000.0, raise_if_busy=False
    )
    assert skipped["status"] == "skipped_busy"
    assert store.list_cycles() == []
    store.release_cycle_lock("external")
    assert store.list_cycles() == []

    job = store.create_or_get_job(
        AutoMaintenanceJob(
            job_key="concurrent-job",
            job_type="lint",
            available_at=1.0,
        )
    )
    results = []
    barrier = threading.Barrier(2)

    def claim(owner):
        barrier.wait()
        results.append(
            store.claim_jobs(
                now=1000.0,
                limit=1,
                owner=owner,
                max_attempts=3,
            )
        )

    threads = [
        threading.Thread(target=claim, args=("owner-a",)),
        threading.Thread(target=claim, args=("owner-b",)),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    claimed = [item for batch in results for item in batch]
    assert len(claimed) == 1
    assert claimed[0].id == job.id
    assert claimed[0].attempts == 1


def test_scheduler_immediate_cycle_scan_interval_and_cancel(tmp_path):
    clock = Clock(1000.0)
    canonical = _write_canonical(tmp_path, canonical=["s1"], archived=[])
    auto, wiki, store, llm, _, _ = _make_auto(
        tmp_path,
        sources=_chapter_sources()[:1],
        llm=FakeLLM([]),
        canonical_path=canonical,
        clock=clock,
    )

    async def scenario():
        wait_calls = []

        async def wait_fn(seconds):
            wait_calls.append(seconds)
            clock.advance(seconds)
            if len(wait_calls) == 1:
                return
            await asyncio.Event().wait()

        scheduler = WikiAutoMaintenanceScheduler(auto, wait_fn=wait_fn)
        task = scheduler.start()
        for _ in range(100):
            await asyncio.sleep(0.01)
            if len(store.list_cycles()) >= 2:
                break
        assert scheduler.running is True
        cycles = store.list_cycles()
        assert len(cycles) >= 2
        triggers = {cycle.trigger for cycle in cycles}
        assert {"startup", "schedule"}.issubset(triggers)
        assert wait_calls
        assert wait_calls[0] == pytest.approx(900.0, abs=2.0)
        if len(wait_calls) > 1:
            assert wait_calls[1] == pytest.approx(900.0, abs=2.0)
        assert llm.calls == []
        await scheduler.stop()
        assert scheduler.running is False
        assert auto.scheduler_running is False
        assert task.done() or task.cancelled()
        assert scheduler._task is None

        disabled_auto = WikiAutoMaintenanceService(
            replace(auto.settings, llm_wiki_auto_maintenance=False),
            wiki,
            clock=clock,
        )
        disabled_scheduler = WikiAutoMaintenanceScheduler(disabled_auto)
        assert disabled_scheduler.start() is None
        assert disabled_scheduler.running is False

    asyncio.run(scenario())


def test_app_lifespan_starts_and_stops_scheduler(tmp_path):
    canonical = _write_canonical(tmp_path, canonical=["s1"], archived=[])
    settings = _settings(
        llm_wiki_auto_maintenance=True,
        llm_wiki_debounce_seconds=0,
        llm_wiki_max_calls=10,
    )
    store = MemoryWikiStore()
    llm = FakeLLM([])
    wiki = WikiService(
        settings,
        store=store,
        source_provider=lambda: list(_chapter_sources()[:1]),
        llm=llm,
        canonical_path=str(canonical),
    )
    auto = WikiAutoMaintenanceService(settings, wiki, clock=Clock(1000.0))
    app = create_app(
        settings=settings,
        role_resolver=lambda uid, wid: "owner",
        session_store=MemorySessionStore(),
        canonical_path=str(canonical),
        wiki_service=wiki,
        wiki_canonical_path=str(canonical),
        wiki_auto_service=auto,
        start_auto_maintenance_scheduler=True,
    )
    with TestClient(app) as client:
        for _ in range(100):
            if store.list_cycles():
                break
            time.sleep(0.01)
        assert store.list_cycles()
        health = client.get("/ai/healthz").json()["wiki_auto_maintenance"]
        assert health["effective"] is True
        assert health["latest_cycle_report"] is not None
    assert auto.scheduler_running is False


# --- Auto publish protection and retry idempotency ---------------------


def test_auto_publish_disabled_vs_enabled_and_validation_failure(tmp_path):
    canonical = _write_canonical(tmp_path, canonical=["s1"], archived=[])
    sources = _chapter_sources()[:1]

    llm_off = FakeLLM([_valid_source_summary_payload()])
    auto_off, _, store_off, _, _, _ = _make_auto(
        tmp_path,
        sources=sources,
        llm=llm_off,
        canonical_path=canonical,
        backfill_chapters=True,
        auto_publish=False,
        clock=Clock(1000.0),
    )
    off_report = auto_off.run_cycle(trigger="manual", now=1000.0)
    assert off_report["llm"]["calls"] == 1
    assert off_report["drafts"]["created"] == 1
    assert off_report["drafts"]["awaiting_review"] == 1
    assert off_report["auto_publish"]["published"] == 0
    assert len(store_off.list_pages()) == 1
    assert store_off.list_pages()[0].status == "draft"
    assert store_off.list_pages()[0].approved_by == ""

    writer = FakeDocmostWikiWriter()
    llm_on = FakeLLM([_valid_source_summary_payload()])
    auto_on, _, store_on, _, _, _ = _make_auto(
        tmp_path,
        sources=sources,
        llm=llm_on,
        writer=writer,
        canonical_path=canonical,
        backfill_chapters=True,
        auto_publish=True,
        clock=Clock(1000.0),
    )
    on_report = auto_on.run_cycle(trigger="manual", now=1000.0)
    assert on_report["auto_publish"]["published"] == 1
    assert on_report["drafts"]["awaiting_review"] == 0
    page = store_on.list_pages()[0]
    assert page.status == "published"
    assert page.approved_by == "auto-maintenance"
    assert page.docmost_page_id
    assert page.docmost_page_id in writer.pages
    writes_after_publish = len(writer.write_calls())
    assert writes_after_publish >= 1
    second = auto_on.run_cycle(trigger="schedule", now=2000.0)
    assert second["llm"]["calls"] == 0
    assert second["auto_publish"]["published"] == 0
    assert len(llm_on.calls) == 1
    assert len(writer.write_calls()) == writes_after_publish
    assert store_on.list_pages()[0].revision == 1

    bad_payload = _valid_source_summary_payload()
    bad_payload["citations"][0]["quote"] = "这不是来源页面里的真实引用内容"
    writer_bad = FakeDocmostWikiWriter()
    llm_bad = FakeLLM([bad_payload])
    auto_bad, _, store_bad, _, _, _ = _make_auto(
        tmp_path,
        sources=sources,
        llm=llm_bad,
        writer=writer_bad,
        canonical_path=canonical,
        backfill_chapters=True,
        auto_publish=True,
        clock=Clock(1000.0),
    )
    bad_report = auto_bad.run_cycle(trigger="manual", now=1000.0)
    assert bad_report["auto_publish"]["published"] == 0
    assert bad_report["auto_publish"]["skipped"] == 1
    assert bad_report["auto_publish"]["reasons"]["validation_failed"] == 1
    assert bad_report["drafts"]["awaiting_review"] == 1
    bad_page = store_bad.list_pages()[0]
    assert bad_page.status == "draft"
    assert bad_page.approved_by == ""
    assert writer_bad.write_calls() == []


def test_auto_publish_failure_retry_does_not_repeat_llm_and_human_conflict_skips(
    tmp_path,
):
    canonical = _write_canonical(tmp_path, canonical=["s1"], archived=[])
    sources = _chapter_sources()[:1]
    writer = FakeDocmostWikiWriter()
    writer.fail_create_once = True
    llm = FakeLLM([_valid_source_summary_payload()])
    auto, wiki, store, _, _, _ = _make_auto(
        tmp_path,
        sources=sources,
        llm=llm,
        writer=writer,
        canonical_path=canonical,
        backfill_chapters=True,
        auto_publish=True,
        max_attempts=2,
        scan_interval=900,
        clock=Clock(1000.0),
    )
    failed = auto.run_cycle(trigger="manual", now=1000.0)
    assert failed["llm"]["calls"] == 1
    assert failed["jobs"]["failed"] == 1
    assert failed["auto_publish"]["published"] == 0
    assert failed["auto_publish"]["rolled_back"] == 1
    assert len(llm.calls) == 1
    assert store.list_pages()[0].status == "approved"
    job = store.list_jobs(job_type="chapter_summary")[0]
    assert job.status == "failed"
    assert job.result_json.get("draft_page_id")

    retried = auto.run_cycle(trigger="schedule", now=1900.0)
    assert retried["llm"]["calls"] == 0
    assert len(llm.calls) == 1
    assert retried["jobs"]["done"] == 1
    assert retried["auto_publish"]["published"] == 1
    page = store.list_pages()[0]
    assert page.status == "published"
    assert page.docmost_page_id in writer.pages

    # Human conflict drift: publisher detects Docmost content changed.
    writer2 = FakeDocmostWikiWriter()
    store2 = MemoryWikiStore()
    existing = parse_draft_payload(_valid_source_summary_payload())
    existing.source_page_ids = ["s1"]
    existing.prompt_version = "llm-wiki-v1"
    seeded = store2.create_draft(existing)
    store2.mark_published(
        seeded.id,
        "doc-existing",
        "slug-existing",
        "space-1",
        "mismatched-signature",
        now=900.0,
    )
    writer2.pages["doc-existing"] = {
        "id": "doc-existing",
        "title": existing.title,
        "slugId": "slug-existing",
        "spaceId": "space-1",
        "parentPageId": writer2.root_id,
        "content": {
            "type": "doc",
            "content": [
                {
                    "type": "paragraph",
                    "content": [{"type": "text", "text": "人工修改内容"}],
                }
            ],
        },
    }
    llm2 = FakeLLM([_valid_source_summary_payload()])
    auto2, _, _, _, _, _ = _make_auto(
        tmp_path,
        store=store2,
        sources=sources,
        llm=llm2,
        writer=writer2,
        canonical_path=canonical,
        backfill_chapters=True,
        auto_publish=True,
        clock=Clock(1000.0),
    )
    conflict_report = auto2.run_cycle(trigger="manual", now=1000.0)
    assert conflict_report["auto_publish"]["published"] == 0
    assert conflict_report["auto_publish"]["skipped"] == 1
    assert conflict_report["auto_publish"]["reasons"]["human_conflict"] == 1
    assert conflict_report["pause_reasons"]["human_conflict"] == 1
    conflict_page = store2.get_page(seeded.id)
    assert conflict_page.human_conflict is True
    assert not any(
        call[0] == "update_page" and call[1] == "doc-existing"
        for call in writer2.calls
    )
    paused_jobs = [
        job
        for job in store2.list_jobs(job_type="chapter_summary")
        if job.status == "paused"
    ]
    assert len(paused_jobs) == 1
    assert paused_jobs[0].pause_reason == "human_conflict"


# --- Topic discovery ----------------------------------------------------


def test_topic_discovery_fingerprints_dedupe_and_reverse_comparison(tmp_path):
    assert (
        topic_identity("Docker vs Kubernetes", [], "comparison")["topic_key"]
        == topic_identity("Kubernetes vs Docker", [], "comparison")["topic_key"]
    )
    assert (
        topic_identity("Docker vs Kubernetes", [], "comparison")["topic_key"]
        == "comparison:docker|kubernetes"
    )
    assert normalize_topic_text("  Docker  VS  Kubernetes ") == "docker vs kubernetes"

    canonical = _write_canonical(tmp_path, canonical=["s1", "s2"], archived=["s3"])
    sources = _chapter_sources()[:3]
    seed_store = MemoryWikiStore()
    seeded_page = parse_draft_payload(
        _valid_source_summary_payload(title="Docker 基础")
    )
    seeded_page.source_page_ids = ["s1"]
    seeded_page.prompt_version = "llm-wiki-v1"
    seeded = seed_store.create_draft(seeded_page)
    scan_payload = {
        "topics": [
            {
                "title": "容器编排",
                "topic_type": "entity",
                "aliases": ["容器调度"],
                "source_page_ids": ["s1", "s2"],
            },
            {
                "title": "Docker vs Kubernetes",
                "topic_type": "comparison",
                "aliases": ["Docker 对比 Kubernetes"],
                "source_page_ids": ["s1", "s2"],
            },
            {
                "title": "Kubernetes vs Docker",
                "topic_type": "comparison",
                "aliases": [],
                "source_page_ids": ["s1", "s2"],
            },
            {
                "title": "Docker 基础",
                "topic_type": "entity",
                "aliases": ["Docker"],
                "source_page_ids": ["s1", "s2"],
            },
            {
                "title": "仅归档主题",
                "topic_type": "concept",
                "aliases": [],
                "source_page_ids": ["s3"],
            },
        ]
    }
    entity_payload = _valid_synthesis_payload(
        title="容器编排",
        slug="container-orchestration",
        page_type="entity",
    )
    comparison_payload = _comparison_payload()
    llm = FakeLLM([scan_payload, entity_payload, comparison_payload])
    auto, wiki, store, _, _, _ = _make_auto(
        tmp_path,
        store=seed_store,
        sources=sources,
        llm=llm,
        canonical_path=canonical,
        topic_discovery=True,
        clock=Clock(1000.0),
    )
    report = auto.run_cycle(trigger="startup", now=1000.0)
    from app.wiki.generator import prompt_template_hash

    scan_jobs_before = store.list_jobs(job_type="topic_discovery_scan")
    assert len(scan_jobs_before) == 1
    assert scan_jobs_before[0].prompt_hash == prompt_template_hash(
        "llm-wiki-v1", "topic_discovery"
    )
    assert scan_jobs_before[0].input_fingerprint != scan_jobs_before[0].prompt_hash
    assert report["llm"]["calls"] == 3
    assert report["topics"]["discovered"] == 2
    assert report["topics"]["deduped"] == 2
    assert report["topics"]["invalid"] == 1
    assert report["topics"]["drafts_created"] == 2
    assert len(llm.calls) == 3
    scan_messages = json.dumps(llm.calls[0]["messages"], ensure_ascii=False)
    assert "s3" not in scan_messages
    assert "归档内容不参与生成与引用" not in scan_messages
    assert "llm-wiki-v1" in scan_messages
    topics = store.list_topics()
    assert {topic.topic_key for topic in topics} == {
        "entity:容器编排",
        "comparison:docker|kubernetes",
    }
    for topic in topics:
        assert topic.status == "draft"
        assert topic.wiki_page_slug
        assert topic.input_fingerprint
        assert topic.prompt_hash
        assert topic.prompt_version == "llm-wiki-v1"
    pages = store.list_pages()
    assert len(pages) == 3  # seeded + entity + comparison
    assert {page.page_type for page in pages} >= {"source_summary", "entity", "comparison"}
    assert all(page.prompt_version == "llm-wiki-v1" for page in pages)
    entity_topic = store.get_topic("entity:容器编排")
    assert "容器调度" in entity_topic.aliases

    steady = auto.run_cycle(trigger="schedule", now=1100.0)
    assert steady["llm"]["calls"] == 0
    assert len(llm.calls) == 3
    assert len(store.list_topics()) == 2

    # Prompt version change makes a new input fingerprint and revises the
    # existing auto topic draft instead of duplicating it.
    new_settings = replace(
        auto.settings, llm_wiki_prompt_version="llm-wiki-v2"
    )
    new_scan = {
        "topics": [
            {
                "title": "容器编排",
                "topic_type": "entity",
                "aliases": ["容器调度", "编排"],
                "source_page_ids": ["s1", "s2"],
            }
        ]
    }
    new_entity = _valid_synthesis_payload(
        title="容器编排",
        slug="container-orchestration-v2",
        page_type="entity",
    )
    new_llm = FakeLLM([new_scan, new_entity])
    new_wiki = WikiService(
        new_settings,
        store=store,
        source_provider=lambda: list(sources),
        llm=new_llm,
        canonical_path=str(canonical),
    )
    new_auto = WikiAutoMaintenanceService(
        new_settings, new_wiki, clock=Clock(2000.0)
    )
    new_auto.ensure_schema()
    revised = new_auto.run_cycle(trigger="manual", now=2000.0)
    scan_jobs_after = store.list_jobs(job_type="topic_discovery_scan")
    assert len(scan_jobs_after) == 2
    assert scan_jobs_after[-1].input_fingerprint != scan_jobs_before[0].input_fingerprint
    assert scan_jobs_after[-1].prompt_hash != scan_jobs_before[0].prompt_hash
    assert revised["llm"]["calls"] == 2
    assert revised["topics"]["updated"] == 1
    assert revised["topics"]["discovered"] == 0
    assert len(new_llm.calls) == 2
    assert len(store.list_topics()) == 2
    assert len(store.list_pages()) == 3
    entity_topic = store.get_topic("entity:容器编排")
    assert entity_topic.prompt_version == "llm-wiki-v2"
    entity_page = next(
        page for page in store.list_pages() if page.slug == "container-orchestration"
    )
    assert entity_page.revision == 2
    assert entity_page.prompt_version == "llm-wiki-v2"
    assert entity_page.slug == "container-orchestration"
    assert seeded.id == store.get_page(seeded.id).id


# --- Organizer suggestions and controlled apply -------------------------


def _organizer_store():
    store = MemoryWikiStore()
    published_payload = _valid_synthesis_payload(
        title="共用主题", slug="shared-pub"
    )
    draft_payload = _valid_synthesis_payload(
        title="共用主题", slug="shared-draft"
    )
    conflict_payload = _valid_synthesis_payload(
        title="冲突页", slug="conflict-page"
    )
    bad_index_payload = _valid_synthesis_payload(
        title="索引异常页", slug="index-bad"
    )
    published = _seed_page(store, published_payload)
    store.mark_published(
        published.id,
        "doc-pub",
        "slug-pub",
        "space-1",
        "sig-pub",
        now=900.0,
    )
    draft = _seed_page(store, draft_payload)
    conflict = _seed_page(store, conflict_payload)
    store.set_human_conflict(conflict.id, True, True)
    bad_index = _seed_page(store, bad_index_payload)
    store.mark_published(
        bad_index.id, "", "", "", "", now=900.0
    )
    return store, published, draft, conflict, bad_index


def test_organizer_only_suggests_dedupes_and_controlled_apply(tmp_path):
    canonical = _write_canonical(tmp_path, canonical=["s1", "s2"], archived=[])
    store, published, draft, conflict, bad_index = _organizer_store()
    writer = FakeDocmostWikiWriter()
    llm = FakeLLM([])
    auto, wiki, _, _, _, _ = _make_auto(
        tmp_path,
        store=store,
        llm=llm,
        writer=writer,
        canonical_path=canonical,
        organizer_enabled=True,
        clock=Clock(1000.0),
    )
    before_pages = [
        (page.id, page.status, page.revision, page.title)
        for page in store.list_pages()
    ]
    report = auto.run_cycle(trigger="startup", now=1000.0)
    assert report["llm"]["calls"] == 0
    assert llm.calls == []
    assert writer.write_calls() == []
    assert report["organizer"]["by_type"]["merge"] >= 1
    assert report["organizer"]["by_type"]["redirect"] >= 1
    assert report["organizer"]["by_type"]["conflict"] >= 1
    assert report["organizer"]["by_type"]["index_consistency"] >= 1
    after_pages = [
        (page.id, page.status, page.revision, page.title)
        for page in store.list_pages()
    ]
    assert after_pages == before_pages
    suggestions = auto.list_organizer_suggestions()
    assert suggestions
    assert all(item["status"] == "open" for item in suggestions)
    organizer_jobs = store.list_jobs(job_type="organizer")
    assert len(organizer_jobs) == 1

    repeat = auto.run_cycle(trigger="schedule", now=1100.0)
    assert repeat["llm"]["calls"] == 0
    assert len(store.list_jobs(job_type="organizer")) == 1
    assert len(auto.list_organizer_suggestions()) == len(suggestions)

    by_type = {}
    for suggestion in suggestions:
        by_type.setdefault(suggestion["type"], suggestion)
    merge = by_type["merge"]
    redirect = by_type["redirect"]
    conflict_suggestion = by_type["conflict"]
    index_suggestion = by_type["index_consistency"]

    with pytest.raises(ApprovalRequiredError):
        auto.apply_organizer_suggestion(
            merge["suggestion_id"], approved=False, actor="admin"
        )
    with pytest.raises(WikiNotFoundError):
        auto.apply_organizer_suggestion(
            "missing-id", approved=True, actor="admin"
        )
    assert writer.write_calls() == []

    conflict_result = auto.apply_organizer_suggestion(
        conflict_suggestion["suggestion_id"],
        approved=True,
        actor="admin@example.com",
    )
    assert conflict_result["status"] == "acknowledged"
    assert conflict_result["apply_result"]["content_changed"] is False
    assert store.get_page(conflict.id).human_conflict is True

    page_count = len(store.list_pages())
    merged = auto.apply_organizer_suggestion(
        merge["suggestion_id"], approved=True, actor="admin@example.com"
    )
    assert merged["status"] == "applied"
    assert merged["apply_result"]["published"] is False
    assert merged["apply_result"]["audit_ok"] is True
    assert len(store.list_pages()) == page_count + 1
    merge_draft = store.get_page(merged["apply_result"]["draft_id"])
    assert merge_draft.status == "draft"
    assert "merge 草稿" in merge_draft.title
    repeated = auto.apply_organizer_suggestion(
        merge["suggestion_id"], approved=True, actor="admin@example.com"
    )
    assert repeated["already_applied"] is True
    assert len(store.list_pages()) == page_count + 1

    redirected = auto.apply_organizer_suggestion(
        redirect["suggestion_id"], approved=True, actor="admin@example.com"
    )
    assert redirected["status"] == "applied"
    assert redirected["apply_result"]["published"] is False
    assert redirected["apply_result"]["audit_ok"] is True
    assert len(store.list_pages()) == page_count + 2

    index_result = auto.apply_organizer_suggestion(
        index_suggestion["suggestion_id"],
        approved=True,
        actor="admin@example.com",
    )
    assert index_result["status"] == "applied"
    assert index_result["apply_result"]["updated"] is True
    assert any(call[0] == "update_page" for call in writer.write_calls())
    assert all(
        page.status == "published"
        for page in store.list_pages(status="published")
    )
    statuses = {
        item["suggestion_id"]: item["status"]
        for item in auto.list_organizer_suggestions()
    }
    assert statuses[merge["suggestion_id"]] == "applied"
    assert statuses[redirect["suggestion_id"]] == "applied"
    assert statuses[conflict_suggestion["suggestion_id"]] == "acknowledged"
    assert statuses[index_suggestion["suggestion_id"]] == "applied"


def test_organizer_apply_rejects_stale_suggestion(tmp_path):
    canonical = _write_canonical(tmp_path, canonical=["s1", "s2"], archived=[])
    store, published, draft, conflict, bad_index = _organizer_store()
    auto, wiki, _, _, _, _ = _make_auto(
        tmp_path,
        store=store,
        llm=FakeLLM([]),
        canonical_path=canonical,
        organizer_enabled=True,
        clock=Clock(1000.0),
    )
    auto.run_cycle(trigger="startup", now=1000.0)
    suggestions = auto.list_organizer_suggestions()
    merge = next(item for item in suggestions if item["type"] == "merge")
    target_id = merge["targets"][0]["page_id"]
    target = store.get_page(target_id)
    payload = wiki.export_draft(target.id, format="json")
    payload["title"] = target.title + " 更新"
    store.update_draft(target.id, parse_draft_payload(payload))
    with pytest.raises(SuggestionConflictError):
        auto.apply_organizer_suggestion(
            merge["suggestion_id"], approved=True, actor="admin"
        )


# --- Health, API, CLI, comments -----------------------------------------


def test_healthz_default_disabled_and_compat(tmp_path):
    canonical = _write_canonical(tmp_path)
    store = MemoryWikiStore()
    settings = _settings(llm_wiki_enabled=True, llm_wiki_auto_maintenance=False)
    wiki = WikiService(
        settings,
        store=store,
        source_provider=lambda: list(_sources()),
        llm=FakeLLM([]),
        canonical_path=str(canonical),
    )
    app = create_app(
        settings=settings,
        role_resolver=lambda uid, wid: "owner" if uid == "u1" else "member",
        session_store=MemorySessionStore(),
        canonical_path=str(canonical),
        wiki_service=wiki,
        wiki_canonical_path=str(canonical),
        start_auto_maintenance_scheduler=False,
    )
    client = TestClient(app)
    body = client.get("/ai/healthz").json()
    section = body["wiki_auto_maintenance"]
    assert set(section) == {
        "configured",
        "enabled",
        "effective",
        "scheduler_running",
        "status",
        "schema_ready",
        "current_cycle",
        "latest_cycle_report",
        "queue",
        "retries",
        "timeouts",
        "deferred",
        "llm",
        "auto_publish",
        "comments_soft_edge",
        "last_error",
    }
    assert section["status"] == "disabled"
    assert section["enabled"] is False
    assert section["effective"] is False
    assert section["schema_ready"] is False
    assert section["comments_soft_edge"] == "not_implemented"
    assert set(section["queue"]) == {
        "pending",
        "applying",
        "failed",
        "paused",
        "done",
        "paused_reasons",
    }
    assert set(body["llm_wiki"]) == {
        "enabled",
        "prompt_version",
        "schema_ready",
        "counts",
        "human_conflict",
        "credentials_configured",
        "last_error",
    }
    assert set(body["wiki_query"]) == {
        "configured_mode",
        "effective_mode",
        "experimental",
        "source_excludes_wiki",
        "index",
    }
    for path in ("/health", "/ai/health"):
        assert set(client.get(path).json()) == {
            "status",
            "service",
            "observability",
            "index",
        }
    assert store.all_auto_records_empty() if hasattr(store, "all_auto_records_empty") else (
        store.list_cycles() == []
        and store.list_jobs() == []
        and store.list_pending_changes() == []
        and store.list_topics() == []
    )

    admin_headers = {
        "Authorization": f"Bearer {make_token(sub='u1', email='admin@example.com')}"
    }
    user_headers = {
        "Authorization": f"Bearer {make_token(sub='u2', email='user@example.com')}"
    }
    assert client.get("/ai/wiki/auto-maintenance/status").status_code == 401
    assert (
        client.get("/ai/wiki/auto-maintenance/status", headers=user_headers).status_code
        == 403
    )
    assert (
        client.post("/ai/wiki/auto-maintenance/run", headers=user_headers).status_code
        == 403
    )
    disabled_run = client.post(
        "/ai/wiki/auto-maintenance/run", headers=admin_headers
    )
    assert disabled_run.status_code == 409
    assert store.list_cycles() == []
    assert client.get(
        "/ai/wiki/auto-maintenance/status", headers=admin_headers
    ).json()["status"] == "disabled"
    assert client.get(
        "/ai/wiki/auto-maintenance/cycles", headers=admin_headers
    ).json() == {"cycles": []}
    queue = client.get(
        "/ai/wiki/auto-maintenance/queue", headers=admin_headers
    ).json()
    assert queue["jobs"] == [] and queue["changes"] == []
    assert client.get(
        "/ai/wiki/auto-maintenance/topics", headers=admin_headers
    ).json() == {"topics": []}
    assert client.get(
        "/ai/wiki/auto-maintenance/organizer/suggestions",
        headers=admin_headers,
    ).json() == {"suggestions": []}


def test_auto_admin_api_run_health_and_comments_boundary(tmp_path):
    canonical = _write_canonical(tmp_path, canonical=["s1"], archived=[])
    settings = _settings(
        llm_wiki_auto_maintenance=True,
        llm_wiki_auto_backfill_chapters=True,
        llm_wiki_auto_publish=False,
        llm_wiki_comments_enabled=True,
        llm_wiki_debounce_seconds=0,
    )
    store = MemoryWikiStore()
    llm = FakeLLM([_valid_source_summary_payload()])
    writer = FakeDocmostWikiWriter()
    wiki = WikiService(
        settings,
        store=store,
        source_provider=lambda: list(_chapter_sources()[:1]),
        llm=llm,
        writer=writer,
        canonical_path=str(canonical),
    )
    clock = Clock(1000.0)
    auto = WikiAutoMaintenanceService(settings, wiki, clock=clock)
    auto.ensure_schema()
    app = create_app(
        settings=settings,
        role_resolver=lambda uid, wid: "owner" if uid == "u1" else "member",
        session_store=MemorySessionStore(),
        canonical_path=str(canonical),
        wiki_service=wiki,
        wiki_canonical_path=str(canonical),
        wiki_auto_service=auto,
        start_auto_maintenance_scheduler=False,
    )
    admin_headers = {
        "Authorization": f"Bearer {make_token(sub='u1', email='admin@example.com')}"
    }
    user_headers = {
        "Authorization": f"Bearer {make_token(sub='u2', email='user@example.com')}"
    }
    with TestClient(app) as client:
        assert client.get("/ai/wiki/auto-maintenance/cycles").status_code == 401
        assert (
            client.get(
                "/ai/wiki/auto-maintenance/cycles", headers=user_headers
            ).status_code
            == 403
        )
        run = client.post("/ai/wiki/auto-maintenance/run", headers=admin_headers)
        assert run.status_code == 200
        report = run.json()
        assert report["llm"]["calls"] == 1
        assert report["drafts"]["created"] == 1
        assert report["comments_soft_edge"] == "not_implemented"
        assert report["auto_publish"]["published"] == 0
        assert writer.write_calls() == []
        assert llm.calls

        cycles = client.get(
            "/ai/wiki/auto-maintenance/cycles", headers=admin_headers
        ).json()["cycles"]
        assert len(cycles) == 1
        assert cycles[0]["cycle_id"] == report["cycle_id"]
        queue = client.get(
            "/ai/wiki/auto-maintenance/queue", headers=admin_headers
        ).json()
        assert queue["counts"]["jobs"]["done"] >= 1
        assert queue["counts"]["changes"]["done"] >= 1
        status_payload = client.get(
            "/ai/wiki/auto-maintenance/status", headers=admin_headers
        ).json()
        assert status_payload["latest_cycle_report"]["cycle_id"] == report["cycle_id"]
        assert status_payload["pending_changes"]["pending"] == 0
        assert status_payload["comments_soft_edge"] == "not_implemented"
        assert (
            client.get(
                "/ai/wiki/auto-maintenance/topics", headers=admin_headers
            ).json()
            == {"topics": []}
        )
        assert (
            client.get(
                "/ai/wiki/auto-maintenance/organizer/suggestions",
                headers=admin_headers,
            ).json()
            == {"suggestions": []}
        )
        assert (
            client.post(
                "/ai/wiki/auto-maintenance/organizer/suggestions/missing/apply",
                headers=admin_headers,
                json={},
            ).status_code
            == 400
        )
        assert (
            client.post(
                "/ai/wiki/auto-maintenance/organizer/suggestions/missing/apply",
                headers=admin_headers,
                json={"approved": False},
            ).status_code
            == 400
        )
        assert (
            client.post(
                "/ai/wiki/auto-maintenance/organizer/suggestions/missing/apply",
                headers=admin_headers,
                json={"approved": True},
            ).status_code
            == 404
        )

        health = client.get("/ai/healthz").json()
        auto_health = health["wiki_auto_maintenance"]
        assert auto_health["effective"] is True
        assert auto_health["scheduler_running"] is False
        assert auto_health["schema_ready"] is True
        assert auto_health["latest_cycle_report"]["cycle_id"] == report["cycle_id"]
        assert auto_health["llm"]["calls"] == 1
        assert auto_health["llm"]["budget_max_calls"] == 10
        assert auto_health["queue"]["done"] >= 1
        assert auto_health["auto_publish"] == {
            "enabled": False,
            "published": 0,
            "skipped": 0,
            "rolled_back": 0,
        }
        assert auto_health["comments_soft_edge"] == "not_implemented"
        serialized = json.dumps(health, ensure_ascii=False)
        assert "Docker 是容器化平台" not in serialized
        assert "wiki-secret-password" not in serialized
        assert "Docker 基础摘要" not in serialized
        assert set(health["llm_wiki"]) == {
            "enabled",
            "prompt_version",
            "schema_ready",
            "counts",
            "human_conflict",
            "credentials_configured",
            "last_error",
        }
        assert set(health["wiki_query"]) == {
            "configured_mode",
            "effective_mode",
            "experimental",
            "source_excludes_wiki",
            "index",
        }
        for path in ("/health", "/ai/health"):
            assert set(client.get(path).json()) == {
                "status",
                "service",
                "observability",
                "index",
            }


def test_auto_api_organizer_apply_requires_explicit_approval(tmp_path):
    canonical = _write_canonical(tmp_path, canonical=["s1", "s2"], archived=[])
    settings = _settings(
        llm_wiki_auto_maintenance=True,
        llm_wiki_organizer_enabled=True,
        llm_wiki_debounce_seconds=0,
    )
    store = MemoryWikiStore()
    _seed_page(
        store,
        _valid_synthesis_payload(title="重复主题", slug="duplicate-a"),
    )
    _seed_page(
        store,
        _valid_synthesis_payload(title="重复主题", slug="duplicate-b"),
    )
    wiki = WikiService(
        settings,
        store=store,
        source_provider=lambda: list(_sources()),
        llm=FakeLLM([]),
        canonical_path=str(canonical),
    )
    auto = WikiAutoMaintenanceService(settings, wiki, clock=Clock(1000.0))
    auto.ensure_schema()
    app = create_app(
        settings=settings,
        role_resolver=lambda uid, wid: "owner" if uid == "u1" else "member",
        session_store=MemorySessionStore(),
        canonical_path=str(canonical),
        wiki_service=wiki,
        wiki_canonical_path=str(canonical),
        wiki_auto_service=auto,
        start_auto_maintenance_scheduler=False,
    )
    admin_headers = {
        "Authorization": f"Bearer {make_token(sub='u1', email='admin@example.com')}"
    }
    user_headers = {
        "Authorization": f"Bearer {make_token(sub='u2', email='user@example.com')}"
    }
    with TestClient(app) as client:
        run = client.post("/ai/wiki/auto-maintenance/run", headers=admin_headers)
        assert run.status_code == 200
        assert run.json()["organizer"]["by_type"]["merge"] >= 1
        suggestions_resp = client.get(
            "/ai/wiki/auto-maintenance/organizer/suggestions",
            headers=admin_headers,
        )
        assert suggestions_resp.status_code == 200
        suggestions = suggestions_resp.json()["suggestions"]
        merge = next(item for item in suggestions if item["type"] == "merge")
        assert client.get(
            "/ai/wiki/auto-maintenance/organizer/suggestions"
        ).status_code == 401
        assert (
            client.post(
                f"/ai/wiki/auto-maintenance/organizer/suggestions/{merge['suggestion_id']}/apply",
                headers=user_headers,
                json={"approved": True},
            ).status_code
            == 403
        )
        assert (
            client.post(
                f"/ai/wiki/auto-maintenance/organizer/suggestions/{merge['suggestion_id']}/apply",
                headers=admin_headers,
                json={"approved": False},
            ).status_code
            == 400
        )
        page_count = len(store.list_pages())
        applied = client.post(
            f"/ai/wiki/auto-maintenance/organizer/suggestions/{merge['suggestion_id']}/apply",
            headers=admin_headers,
            json={"approved": True},
        )
        assert applied.status_code == 200
        assert applied.json()["status"] == "applied"
        assert applied.json()["apply_result"]["published"] is False
        assert len(store.list_pages()) == page_count + 1


def test_cli_auto_commands_disabled_and_enabled(tmp_path, capsys):
    canonical = _write_canonical(tmp_path, canonical=["s1"], archived=[])
    sources = _chapter_sources()[:1]
    disabled_settings = _settings(
        llm_wiki_auto_maintenance=False, llm_wiki_debounce_seconds=0
    )
    disabled_store = MemoryWikiStore()
    disabled_llm = FakeLLM([])
    code = cli.main(
        ["--canonical-file", str(canonical), "auto-run"],
        store=disabled_store,
        llm=disabled_llm,
        settings=disabled_settings,
        source_provider=lambda: list(sources),
    )
    assert code == 2
    assert disabled_store.list_cycles() == []
    assert disabled_llm.calls == []
    capsys.readouterr()
    code = cli.main(
        ["--canonical-file", str(canonical), "auto-status"],
        store=disabled_store,
        llm=disabled_llm,
        settings=disabled_settings,
        source_provider=lambda: list(sources),
    )
    captured = capsys.readouterr()
    assert code == 0
    status_payload = json.loads(captured.out)
    assert status_payload["status"] == "disabled"

    settings = _settings(
        llm_wiki_auto_maintenance=True,
        llm_wiki_auto_backfill_chapters=True,
        llm_wiki_debounce_seconds=0,
    )
    store = MemoryWikiStore()
    llm = FakeLLM([_valid_source_summary_payload()])
    code = cli.main(
        [
            "--canonical-file",
            str(canonical),
            "auto-run",
            "--actor",
            "cli-admin",
        ],
        store=store,
        llm=llm,
        settings=settings,
        source_provider=lambda: list(sources),
    )
    captured = capsys.readouterr()
    assert code == 0
    report = json.loads(captured.out)
    assert report["status"] == "succeeded"
    assert report["drafts"]["created"] == 1
    assert len(store.list_pages()) == 1
    assert store.list_cycles()[0].actor == "cli-admin"

    for cmd, check in (
        ("auto-cycles", lambda payload: len(payload["cycles"]) == 1),
        ("auto-queue", lambda payload: payload["counts"]["jobs"]["done"] >= 1),
        ("auto-topics", lambda payload: payload["topics"] == []),
        (
            "auto-organizer-suggestions",
            lambda payload: payload["suggestions"] == [],
        ),
    ):
        code = cli.main(
            ["--canonical-file", str(canonical), cmd],
            store=store,
            llm=FakeLLM([]),
            settings=settings,
            source_provider=lambda: list(sources),
        )
        captured = capsys.readouterr()
        assert code == 0
        assert check(json.loads(captured.out))

    code = cli.main(
        [
            "--canonical-file",
            str(canonical),
            "auto-apply-suggestion",
            "--id",
            "missing",
        ],
        store=store,
        llm=FakeLLM([]),
        settings=settings,
        source_provider=lambda: list(sources),
    )
    assert code == 2
    capsys.readouterr()
    code = cli.main(
        [
            "--canonical-file",
            str(canonical),
            "auto-apply-suggestion",
            "--id",
            "missing",
            "--approve",
        ],
        store=store,
        llm=FakeLLM([]),
        settings=settings,
        source_provider=lambda: list(sources),
    )
    assert code == 1


def test_cli_organizer_explicit_apply(tmp_path, capsys):
    canonical = _write_canonical(tmp_path, canonical=["s1", "s2"], archived=[])
    store = MemoryWikiStore()
    conflict = _seed_page(
        store,
        _valid_synthesis_payload(title="冲突页面", slug="conflict-cli"),
    )
    store.set_human_conflict(conflict.id, True, True)
    settings = _settings(
        llm_wiki_auto_maintenance=True,
        llm_wiki_organizer_enabled=True,
        llm_wiki_debounce_seconds=0,
    )
    llm = FakeLLM([])
    code = cli.main(
        ["--canonical-file", str(canonical), "auto-run"],
        store=store,
        llm=llm,
        settings=settings,
        source_provider=lambda: list(_sources()),
    )
    captured = capsys.readouterr()
    assert code == 0
    assert json.loads(captured.out)["organizer"]["by_type"]["conflict"] == 1
    code = cli.main(
        ["--canonical-file", str(canonical), "auto-organizer-suggestions"],
        store=store,
        llm=llm,
        settings=settings,
        source_provider=lambda: list(_sources()),
    )
    captured = capsys.readouterr()
    assert code == 0
    suggestions = json.loads(captured.out)["suggestions"]
    conflict_suggestion = next(
        item for item in suggestions if item["type"] == "conflict"
    )
    code = cli.main(
        [
            "--canonical-file",
            str(canonical),
            "auto-apply-suggestion",
            "--id",
            conflict_suggestion["suggestion_id"],
            "--approve",
            "--actor",
            "cli-admin",
        ],
        store=store,
        llm=llm,
        settings=settings,
        source_provider=lambda: list(_sources()),
    )
    captured = capsys.readouterr()
    assert code == 0
    applied = json.loads(captured.out)
    assert applied["status"] == "acknowledged"
    assert applied["actor"] == "cli-admin"


# --- Additional regression scenarios ------------------------------------


def test_chapter_content_change_and_a_b_a_reprocess(tmp_path):
    canonical = _write_canonical(tmp_path, canonical=["s1"], archived=[])
    original = _chapter_sources()[0]
    content_b = _source_content(
        [
            ("概述", "Docker 内容版本 B，用于验证内容变化后的摘要修订。"),
            ("Key Takeaways", "版本 B 的关键结论与交付方式。"),
        ]
    )
    llm = FakeLLM(
        [
            _valid_source_summary_payload(title="Docker 基础摘要 A"),
            _valid_source_summary_payload(title="Docker 基础摘要 B"),
            _valid_source_summary_payload(title="Docker 基础摘要 A2"),
        ]
    )
    auto, wiki, store, _, page_sources, _ = _make_auto(
        tmp_path,
        sources=[original],
        llm=llm,
        canonical_path=canonical,
        backfill_chapters=True,
        clock=Clock(1000.0),
    )
    first = auto.run_cycle(trigger="startup", now=1000.0)
    assert first["llm"]["calls"] == 1
    page = store.list_pages()[0]
    assert len(store.list_pages()) == 1
    assert page.slug == "docker-basics"
    hash_a = store.list_sources()[0].content_hash
    assert store.list_sources()[0].processed_hash == hash_a

    page_sources[0] = SourcePage(
        id="s1",
        title=original.title,
        slug_id=original.slug_id,
        space_id=original.space_id,
        space_slug=original.space_slug,
        workspace_id=original.workspace_id,
        content=content_b,
        updated_at=500.0,
    )
    second = auto.run_cycle(trigger="schedule", now=2000.0)
    assert second["llm"]["calls"] == 1
    assert second["source_changes"]["content_changed"] == 1
    assert len(store.list_pages()) == 1
    page_b = store.list_pages()[0]
    assert page_b.id == page.id
    assert page_b.slug == page.slug
    assert page_b.revision == 2
    assert page_b.title == "Docker 基础摘要 B"
    hash_b = store.list_sources()[0].content_hash
    assert hash_b != hash_a
    assert store.list_sources()[0].processed_hash == hash_b
    assert store.list_jobs(job_type="chapter_summary", status="done")[-1].attempts == 1
    assert len(store.list_jobs(job_type="chapter_summary")) == 2

    # A -> B -> A: same fingerprint as the first done job, but the page and
    # processed_hash now represent B, so A must be reprocessed into the same
    # page instead of creating a duplicate or leaving stale content.
    page_sources[0] = original
    third = auto.run_cycle(trigger="schedule", now=3000.0)
    assert third["llm"]["calls"] == 1
    assert third["source_changes"]["content_changed"] == 1
    assert len(store.list_pages()) == 1
    page_a2 = store.list_pages()[0]
    assert page_a2.id == page.id
    assert page_a2.slug == page.slug
    assert page_a2.revision == 3
    assert page_a2.title == "Docker 基础摘要 A2"
    assert store.list_sources()[0].processed_hash == hash_a
    assert len(llm.calls) == 3

    steady = auto.run_cycle(trigger="schedule", now=4000.0)
    assert steady["llm"]["calls"] == 0
    assert len(llm.calls) == 3
    assert len(store.list_pages()) == 1


def test_source_category_removal_pauses_and_preserves_page(tmp_path):
    canonical = _write_canonical(tmp_path, canonical=["s1"], archived=[])
    store = MemoryWikiStore()
    seeded = _seed_page(store, _valid_source_summary_payload(title="保持不变的页面"))
    seeded.source_page_ids = ["s1"]
    store.restore_page(seeded)
    before = store.get_page(seeded.id)
    sources = [_chapter_sources()[0]]
    auto, wiki, _, llm, page_sources, canonical_file = _make_auto(
        tmp_path,
        store=store,
        sources=sources,
        llm=FakeLLM([]),
        canonical_path=canonical,
        backfill_chapters=False,
        clock=Clock(1000.0),
    )
    initial = auto.run_cycle(trigger="startup", now=1000.0)
    assert initial["source_changes"]["added"] == 1
    assert store.get_page(seeded.id).title == before.title

    canonical_file.write_text(
        json.dumps(
            {
                "space": "general",
                "confirmed_at": "2026-12-25",
                "canonical": ["s2"],
                "archived": ["s1"],
                "pending_cleanup": [],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    page_sources.append(_chapter_sources()[1])
    categorized = auto.run_cycle(trigger="schedule", now=2000.0)
    assert categorized["source_changes"]["category_changed"] >= 1
    s1_events = [
        change
        for change in store.list_pending_changes(source_page_id="s1")
        if change.change_type == "category_changed"
    ]
    assert s1_events
    assert s1_events[-1].status == "paused"
    assert s1_events[-1].pause_reason == "awaiting_manual_review"
    assert categorized["pause_reasons"]["awaiting_manual_review"] >= 1
    after_category = store.get_page(seeded.id)
    assert after_category is not None
    assert after_category.title == before.title
    assert after_category.status == before.status
    assert after_category.revision == before.revision

    page_sources.clear()
    removed = auto.run_cycle(trigger="schedule", now=3000.0)
    assert removed["source_changes"]["removed"] >= 1
    s1_removed = [
        change
        for change in store.list_pending_changes(source_page_id="s1")
        if change.change_type == "removed"
    ]
    assert s1_removed
    assert s1_removed[-1].status == "paused"
    assert s1_removed[-1].pause_reason == "source_removed"
    after_remove = store.get_page(seeded.id)
    assert after_remove is not None
    assert after_remove.title == before.title
    assert after_remove.status == before.status
    assert after_remove.revision == before.revision
    assert llm.calls == []


def test_pending_chapter_job_pauses_when_source_removed_before_run(tmp_path):
    canonical = _write_canonical(tmp_path, canonical=["s1"], archived=[])
    sources = [_chapter_sources()[0]]
    llm = FakeLLM([_valid_source_summary_payload()])
    auto, wiki, store, _, page_sources, _ = _make_auto(
        tmp_path,
        sources=sources,
        llm=llm,
        canonical_path=canonical,
        backfill_chapters=True,
        debounce_seconds=120,
        clock=Clock(1000.0),
    )
    first = auto.run_cycle(trigger="startup", now=1000.0)
    assert first["jobs"]["claimed"] == 0
    assert len(store.list_jobs(job_type="chapter_summary", status="pending")) == 1
    page_sources.clear()
    second = auto.run_cycle(trigger="schedule", now=2000.0)
    assert second["jobs"]["paused"] >= 1
    assert second["pause_reasons"]["source_removed"] >= 1
    assert second["llm"]["calls"] == 0
    assert llm.calls == []
    assert store.list_pages() == []
    job = store.list_jobs(job_type="chapter_summary")[0]
    assert job.status == "paused"
    assert job.pause_reason == "source_removed"


def test_scheduler_cycle_exception_isolated_and_loop_continues(tmp_path):
    canonical = _write_canonical(tmp_path, canonical=["s1"], archived=[])
    auto, wiki, store, llm, _, _ = _make_auto(
        tmp_path,
        sources=[],
        llm=FakeLLM([]),
        canonical_path=canonical,
        clock=Clock(1000.0),
    )
    call_triggers = []

    def flaky_run_cycle(**kwargs):
        call_triggers.append(kwargs.get("trigger"))
        if len(call_triggers) == 1:
            raise RuntimeError("cycle exploded token=cycle-secret-token")
        return {"status": "succeeded"}

    auto.run_cycle = flaky_run_cycle  # type: ignore[method-assign]

    async def scenario():
        wait_calls = []

        async def wait_fn(seconds):
            wait_calls.append(seconds)
            if len(wait_calls) == 1:
                return
            await asyncio.Event().wait()

        scheduler = WikiAutoMaintenanceScheduler(auto, wait_fn=wait_fn)
        task = scheduler.start()
        for _ in range(100):
            await asyncio.sleep(0.01)
            if len(call_triggers) >= 2:
                break
        assert call_triggers[:2] == ["startup", "schedule"]
        assert wait_calls
        assert "cycle-secret-token" not in auto.last_error
        assert "REDACTED" in auto.last_error
        assert scheduler.running is True
        assert not task.done()
        await scheduler.stop()
        assert scheduler.running is False

    asyncio.run(scenario())


def test_cycle_exception_report_isolated_for_invalid_decisions(tmp_path):
    canonical = _write_canonical(tmp_path, canonical=["s1"], archived=[])
    auto, wiki, store, llm, _, canonical_file = _make_auto(
        tmp_path,
        sources=_chapter_sources()[:1],
        llm=FakeLLM([_valid_source_summary_payload()]),
        canonical_path=canonical,
        clock=Clock(1000.0),
    )
    canonical_file.write_text("not-json", encoding="utf-8")
    failed = auto.run_cycle(trigger="manual", now=1000.0)
    assert failed["status"] == "failed"
    assert failed["llm"]["calls"] == 0
    assert any(error["code"] == "canonical_decisions_invalid" for error in failed["errors"])
    assert failed["errors"][0]["job_id"] is None
    assert llm.calls == []
    assert len(store.list_cycles()) == 1
    assert store.list_cycles()[0].status == "failed"


def test_topic_invalid_candidates_archived_dedupe_and_failed_status(tmp_path):
    canonical = _write_canonical(tmp_path, canonical=["s1", "s2"], archived=["s3"])
    store = MemoryWikiStore()
    store.ensure_auto_maintenance_schema()
    store.save_topic(
        WikiTopic(
            topic_key="entity:旧主题",
            topic_type="entity",
            title="旧主题",
            normalized_title="旧主题",
            aliases=[],
            status="archived",
            created_at=900.0,
            updated_at=900.0,
        )
    )
    scan_payload = {
        "topics": [
            {"title": "坏类型", "topic_type": "bogus", "aliases": [], "source_page_ids": ["s1", "s2"]},
            {"title": "只引用归档", "topic_type": "concept", "aliases": [], "source_page_ids": ["s3"]},
            {"title": "旧主题", "topic_type": "entity", "aliases": ["旧别名"], "source_page_ids": ["s1", "s2"]},
            {"title": "容器概念", "topic_type": "concept", "aliases": ["容器基础概念"], "source_page_ids": ["s1", "s2"]},
        ]
    }
    concept_payload = _valid_synthesis_payload(
        title="容器概念", slug="container-concept", page_type="concept"
    )
    llm = FakeLLM([scan_payload, concept_payload])
    auto, wiki, _, _, _, _ = _make_auto(
        tmp_path,
        store=store,
        sources=_chapter_sources()[:3],
        llm=llm,
        canonical_path=canonical,
        topic_discovery=True,
        clock=Clock(1000.0),
    )
    report = auto.run_cycle(trigger="startup", now=1000.0)
    assert report["llm"]["calls"] == 2
    assert report["topics"]["invalid"] == 2
    assert report["topics"]["deduped"] == 1
    assert report["topics"]["discovered"] == 1
    assert report["topics"]["drafts_created"] == 1
    topics = store.list_topics()
    assert len(topics) == 2
    archived_topic = store.get_topic("entity:旧主题")
    assert archived_topic.status == "archived"
    concept_topic = store.get_topic("concept:容器概念")
    assert concept_topic.status == "draft"
    pages = store.list_pages()
    assert len(pages) == 1
    assert pages[0].page_type == "concept"

    # Topic draft failure records failed status and sanitized error.
    scan2 = {
        "topics": [
            {
                "title": "失败主题",
                "topic_type": "entity",
                "aliases": [],
                "source_page_ids": ["s1", "s2"],
            }
        ]
    }
    llm2 = FakeLLM([scan2, RuntimeError("topic failed token=topic-secret-token")])
    canonical2 = _write_canonical(tmp_path, canonical=["s1", "s2"], archived=["s3"])
    auto2, _, store2, _, _, _ = _make_auto(
        tmp_path,
        sources=_chapter_sources()[:3],
        llm=llm2,
        canonical_path=canonical2,
        topic_discovery=True,
        max_attempts=1,
        clock=Clock(1000.0),
    )
    failed = auto2.run_cycle(trigger="startup", now=1000.0)
    assert failed["status"] == "partial"
    assert failed["jobs"]["failed"] == 1
    failed_topic = store2.get_topic("entity:失败主题")
    assert failed_topic.status == "failed"
    assert "topic-secret-token" not in failed_topic.last_error
    assert "REDACTED" in failed_topic.last_error
    assert "topic-secret-token" not in json.dumps(failed, ensure_ascii=False)
    assert store2.list_pages() == []


def test_topic_auto_publish_marks_topic_published(tmp_path):
    canonical = _write_canonical(tmp_path, canonical=["s1", "s2"], archived=[])
    scan_payload = {
        "topics": [
            {
                "title": "容器编排",
                "topic_type": "entity",
                "aliases": [],
                "source_page_ids": ["s1", "s2"],
            }
        ]
    }
    entity_payload = _valid_synthesis_payload(
        title="容器编排", slug="container-orchestration", page_type="entity"
    )
    writer = FakeDocmostWikiWriter()
    llm = FakeLLM([scan_payload, entity_payload])
    auto, wiki, store, _, _, _ = _make_auto(
        tmp_path,
        sources=_chapter_sources()[:2],
        llm=llm,
        writer=writer,
        canonical_path=canonical,
        topic_discovery=True,
        auto_publish=True,
        clock=Clock(1000.0),
    )
    report = auto.run_cycle(trigger="startup", now=1000.0)
    assert report["llm"]["calls"] == 2
    assert report["auto_publish"]["published"] == 1
    topic = store.get_topic("entity:容器编排")
    assert topic.status == "published"
    assert topic.wiki_page_slug == "container-orchestration"
    page = store.list_pages()[0]
    assert page.status == "published"
    assert page.page_type == "entity"
    assert page.approved_by == "auto-maintenance"
    assert page.docmost_page_id in writer.pages


def test_organizer_index_apply_skips_human_protected_page(tmp_path):
    canonical = _write_canonical(tmp_path, canonical=["s1", "s2"], archived=[])
    store, published, draft, conflict, bad_index = _organizer_store()
    store.set_human_conflict(bad_index.id, True, True)
    writer = FakeDocmostWikiWriter()
    auto, wiki, _, _, _, _ = _make_auto(
        tmp_path,
        store=store,
        llm=FakeLLM([]),
        writer=writer,
        canonical_path=canonical,
        organizer_enabled=True,
        clock=Clock(1000.0),
    )
    auto.run_cycle(trigger="startup", now=1000.0)
    suggestions = auto.list_organizer_suggestions()
    index_suggestion = next(
        item for item in suggestions if item["type"] == "index_consistency"
    )
    conflict_suggestion = next(
        item for item in suggestions if item["type"] == "conflict"
    )
    result = auto.apply_organizer_suggestion(
        index_suggestion["suggestion_id"],
        approved=True,
        actor="admin@example.com",
    )
    assert result["status"] == "skipped"
    assert result["apply_result"]["skipped"] is True
    assert result["apply_result"]["reason"] == "human_conflict"
    assert writer.write_calls() == []
    repeat_index = auto.apply_organizer_suggestion(
        index_suggestion["suggestion_id"],
        approved=True,
        actor="admin@example.com",
    )
    assert repeat_index["already_applied"] is True
    assert repeat_index["status"] == "skipped"

    first_conflict = auto.apply_organizer_suggestion(
        conflict_suggestion["suggestion_id"],
        approved=True,
        actor="admin@example.com",
    )
    repeat_conflict = auto.apply_organizer_suggestion(
        conflict_suggestion["suggestion_id"],
        approved=True,
        actor="admin@example.com",
    )
    assert first_conflict["status"] == "acknowledged"
    assert repeat_conflict["status"] == "acknowledged"
    assert repeat_conflict["already_applied"] is True
    assert writer.write_calls() == []


def test_auto_publish_rejects_draft_binding_mismatch(tmp_path):
    canonical = _write_canonical(tmp_path, canonical=["s1"], archived=[])
    writer = FakeDocmostWikiWriter()
    auto, wiki, store, llm, page_sources, _ = _make_auto(
        tmp_path,
        sources=_chapter_sources()[:1],
        llm=FakeLLM([]),
        writer=writer,
        canonical_path=canonical,
        auto_publish=True,
        clock=Clock(1000.0),
    )
    page = _seed_page(store, _valid_source_summary_payload())
    page.source_page_ids = ["s1"]
    store.update_draft(page.id, page)
    current = store.get_page(page.id)
    job = AutoMaintenanceJob(
        job_key="binding-test",
        job_type="chapter_summary",
        source_page_id="s1",
        prompt_version="llm-wiki-v1",
        result_json={
            "draft_page_id": current.id,
            "draft_hash": "deliberately-wrong-hash",
            "input_fingerprint": "fp",
        },
    )
    report = auto._new_report("cyc-binding", "manual", 1000.0)
    snapshot = {"canonical": {"s1": page_sources[0]}}
    outcome = auto._maybe_auto_publish(
        job, current, report, snapshot, topic_key=None
    )
    assert outcome[0] == "done"
    assert report["auto_publish"]["skipped"] == 1
    assert report["auto_publish"]["published"] == 0
    assert report["auto_publish"]["reasons"]["validation_failed"] == 1
    assert job.result_json["publish_skipped"] == "validation_failed"
    assert job.result_json["publish_error_codes"] == ["draft_hash_mismatch"]
    assert writer.write_calls() == []
    assert llm.calls == []


def test_disabled_admin_status_and_health_do_not_access_auto_tables(tmp_path):
    class ExplodingAutoStore(MemoryWikiStore):
        def auto_maintenance_counts(self):
            raise AssertionError("disabled admin status must not query auto tables")

        def list_cycles(self, limit=20):
            raise AssertionError("disabled admin status must not query cycles")

        def list_jobs(self, **kwargs):
            raise AssertionError("disabled admin status must not query jobs")

        def list_pending_changes(self, **kwargs):
            raise AssertionError("disabled admin status must not query changes")

        def list_topics(self, limit=None):
            raise AssertionError("disabled admin status must not query topics")

    canonical = _write_canonical(tmp_path)
    settings = _settings(
        llm_wiki_enabled=True, llm_wiki_auto_maintenance=False
    )
    store = ExplodingAutoStore()
    wiki = WikiService(
        settings,
        store=store,
        source_provider=lambda: list(_sources()),
        llm=FakeLLM([]),
        canonical_path=str(canonical),
    )
    auto = WikiAutoMaintenanceService(settings, wiki, clock=Clock(1000.0))
    app = create_app(
        settings=settings,
        role_resolver=lambda uid, wid: "owner",
        session_store=MemorySessionStore(),
        canonical_path=str(canonical),
        wiki_service=wiki,
        wiki_canonical_path=str(canonical),
        wiki_auto_service=auto,
        start_auto_maintenance_scheduler=False,
    )
    admin_headers = {
        "Authorization": f"Bearer {make_token(sub='u1', email='admin@example.com')}"
    }
    with TestClient(app) as client:
        assert client.get("/ai/healthz").status_code == 200
        status_resp = client.get(
            "/ai/wiki/auto-maintenance/status", headers=admin_headers
        )
        assert status_resp.status_code == 200
        body = status_resp.json()
        assert body["status"] == "disabled"
        assert body["pending_changes"]["pending"] == 0
        assert body["organizer_suggestions_count"] == 0
        assert client.post(
            "/ai/wiki/auto-maintenance/run", headers=admin_headers
        ).status_code == 409


def test_docs_config_defaults_and_scope_assertions():
    root = Path(__file__).resolve().parents[2]
    env_text = (root / "deploy" / ".env.example").read_text(encoding="utf-8")
    for line in (
        "LLM_WIKI_AUTO_MAINTENANCE=false",
        "LLM_WIKI_AUTO_PUBLISH=false",
        "LLM_WIKI_ORGANIZER_ENABLED=false",
        "LLM_WIKI_AUTO_BACKFILL_CHAPTERS=false",
        "LLM_WIKI_AUTO_TOPIC_DISCOVERY=false",
        "LLM_WIKI_COMMENTS_ENABLED=false",
        "LLM_WIKI_SCAN_INTERVAL=900",
        "LLM_WIKI_DEBOUNCE_SECONDS=120",
        "LLM_WIKI_LINT_INTERVAL=86400",
        "LLM_WIKI_DREAM_INTERVAL=86400",
        "LLM_WIKI_JOB_STALE_SECONDS=1800",
        "LLM_WIKI_MAX_ATTEMPTS=3",
        "LLM_WIKI_MAX_JOBS=10",
        "LLM_WIKI_PROMPT_VERSION=llm-wiki-v1",
        "LLM_WIKI_MAX_CALLS=10",
        "LLM_WIKI_MAX_TOKENS=60000",
    ):
        assert line in env_text
    for marker in (
        "effective ONLY when LLM_WIKI_ENABLED=true AND",
        "Organizer only emits",
        "does not implement any",
        "not_implemented",
    ):
        assert marker in env_text
    assert not re.search(r"\bsk-[A-Za-z0-9_-]{12,}\b", env_text)
    assert not re.search(r"\bAKIA[0-9A-Z]{16}\b", env_text)
    assert "DATABASE_URL=" not in env_text

    compose = (root / "deploy" / "docker-compose.yml").read_text(encoding="utf-8")
    for var, default in (
        ("LLM_WIKI_AUTO_MAINTENANCE", "false"),
        ("LLM_WIKI_AUTO_PUBLISH", "false"),
        ("LLM_WIKI_ORGANIZER_ENABLED", "false"),
        ("LLM_WIKI_AUTO_BACKFILL_CHAPTERS", "false"),
        ("LLM_WIKI_AUTO_TOPIC_DISCOVERY", "false"),
        ("LLM_WIKI_COMMENTS_ENABLED", "false"),
        ("LLM_WIKI_SCAN_INTERVAL", "900"),
        ("LLM_WIKI_DEBOUNCE_SECONDS", "120"),
        ("LLM_WIKI_LINT_INTERVAL", "86400"),
        ("LLM_WIKI_DREAM_INTERVAL", "86400"),
        ("LLM_WIKI_JOB_STALE_SECONDS", "1800"),
        ("LLM_WIKI_MAX_ATTEMPTS", "3"),
        ("LLM_WIKI_MAX_JOBS", "10"),
        ("LLM_WIKI_PROMPT_VERSION", "llm-wiki-v1"),
        ("LLM_WIKI_MAX_CALLS", "10"),
        ("LLM_WIKI_MAX_TOKENS", "60000"),
    ):
        assert f"{var}: ${{{var}:-{default}}}" in compose
    assert "image: ${DOCMOST_IMAGE:-docmost/docmost:0.98.1}" in compose

    runbook = (root / "docs" / "llm-wiki" / "auto-maintenance.md").read_text(
        encoding="utf-8"
    )
    for topic in (
        "调度",
        "状态机",
        "人工批准",
        "周期预算",
        "人工编辑",
        "human_conflict",
        "自动发布",
        "回滚",
        "评论软边",
        "not_implemented",
        "排障",
        "关闭",
        "脱敏",
        "not_executed",
    ):
        assert topic in runbook
    readme = (root / "deploy" / "README.md").read_text(encoding="utf-8")
    ops = (root / "deploy" / "OPS.md").read_text(encoding="utf-8")
    for text in (readme, ops):
        assert "自动维护" in text
        assert "human_conflict" in text
        assert "not_implemented" in text
        assert "approved" in text
        assert "wiki_auto_maintenance" in text
    # Scope guard: MCP/plugin docs do not gain auto-maintenance behavior.
    for path in (
        root / "mcp-service" / "app" / "server.py",
        root / "mcp-service" / "app" / "tools_impl.py",
        root / "plugins" / "docmost-ai" / "skills" / "docmost-ai" / "SKILL.md",
    ):
        content = path.read_text(encoding="utf-8")
        assert "auto_maintenance" not in content
        assert "LLM_WIKI_AUTO_MAINTENANCE" not in content
    mcp_tests = (root / "mcp-service" / "tests" / "test_mcp_service.py").read_text(
        encoding="utf-8"
    )
    assert "assert len(names) == 12" in mcp_tests
    assert WIKI_AUTO_MAINTENANCE_TABLES == (
        "wiki_pending_changes",
        "wiki_jobs",
        "wiki_cycles",
        "wiki_topics",
    )
    from app.wiki.schema import WIKI_TABLES

    assert WIKI_TABLES == (
        "wiki_source_pages",
        "wiki_pages",
        "wiki_items",
        "wiki_citations",
        "wiki_links",
        "wiki_revisions",
    )


def test_sanitization_across_health_reports_cycles_queue_and_cli(tmp_path, capsys):
    canonical = _write_canonical(tmp_path, canonical=["s1"], archived=[])
    settings = _settings(
        database_url="postgresql://docmost:db-secret-pass@db:5432/docmost",
        llm_api_key="sk-fake-auto-maintenance-secret-key",
        docmost_wiki_password="wiki-secret-password",
        llm_wiki_auto_maintenance=True,
        llm_wiki_auto_backfill_chapters=True,
        llm_wiki_debounce_seconds=0,
        llm_wiki_max_attempts=1,
    )
    llm = FakeLLM(
        [
            RuntimeError(
                "connect postgresql://docmost:db-secret-pass@db:5432/docmost "
                "token=llm-secret-token password=wiki-secret-password"
            )
        ]
    )
    sources = _chapter_sources()[:1]
    store = MemoryWikiStore()
    auto, wiki, _, _, _, canonical_file = _make_auto(
        tmp_path,
        store=store,
        sources=sources,
        llm=llm,
        canonical_path=canonical,
        settings=settings,
        clock=Clock(1000.0),
    )
    report = auto.run_cycle(trigger="startup", now=1000.0)
    assert report["status"] == "partial"
    assert llm.calls
    combined = json.dumps(
        {
            "report": report,
            "cycles": auto.list_cycles(),
            "queue": auto.list_queue(),
            "status": auto.admin_status(),
            "health": auto.health_status(),
            "runbook": report.get("errors"),
        },
        ensure_ascii=False,
        default=str,
    )
    for secret in (
        "db-secret-pass",
        "llm-secret-token",
        "wiki-secret-password",
        "sk-fake-auto-maintenance-secret-key",
    ):
        assert secret not in combined
    assert "[REDACTED]" in combined
    assert "Docker 是容器化平台" not in combined
    for command in ("auto-status", "auto-cycles", "auto-queue"):
        code = cli.main(
            ["--canonical-file", str(canonical_file), command],
            store=store,
            llm=FakeLLM([]),
            settings=settings,
            source_provider=lambda: list(sources),
        )
        captured = capsys.readouterr()
        assert code == 0
        for secret in (
            "db-secret-pass",
            "llm-secret-token",
            "wiki-secret-password",
            "sk-fake-auto-maintenance-secret-key",
        ):
            assert secret not in captured.out
            assert secret not in captured.err


def test_source_pages_read_only_and_draft_body_not_in_reports(tmp_path):
    canonical = _write_canonical(tmp_path, canonical=["s1"], archived=[])
    sources = _chapter_sources()[:1]
    original = copy.deepcopy(sources[0])
    snapshot_content = copy.deepcopy(sources[0].content)
    payload = _valid_source_summary_payload()
    writer = FakeDocmostWikiWriter()
    auto, wiki, store, llm, _, _ = _make_auto(
        tmp_path,
        sources=sources,
        llm=FakeLLM([payload]),
        writer=writer,
        canonical_path=canonical,
        backfill_chapters=True,
        clock=Clock(1000.0),
    )
    report = auto.run_cycle(trigger="startup", now=1000.0)
    assert report["drafts"]["created"] == 1
    assert len(store.list_pages(status="draft")) == 1
    assert store.list_pages(status="published") == []
    assert writer.write_calls() == []
    assert sources[0].title == original.title
    assert sources[0].slug_id == original.slug_id
    assert sources[0].updated_at == original.updated_at
    assert sources[0].content == snapshot_content

    page = store.get_page(store.list_pages()[0].id)
    assert page is not None
    assert page.summary == payload["summary"]
    combined = json.dumps(
        {
            "report": report,
            "health": auto.health_status(),
            "status": auto.admin_status(),
            "cycles": auto.list_cycles(),
            "queue": auto.list_queue(),
        },
        ensure_ascii=False,
        default=str,
    )
    body_markers = [
        payload["title"],
        payload["summary"],
        payload["items"][0]["text"],
        payload["items"][1]["text"],
        payload["citations"][0]["quote"],
        payload["citations"][1]["quote"],
    ]
    for marker in body_markers:
        assert marker not in combined
    assert "llm-wiki-v1" in json.dumps(store.list_jobs(), default=str)
    assert llm.calls

