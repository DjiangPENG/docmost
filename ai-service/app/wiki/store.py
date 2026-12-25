import copy
import json
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Protocol

import psycopg

from .schema import WIKI_AUTO_MAINTENANCE_SCHEMA_SQL, WIKI_SCHEMA_SQL

CATEGORIES = ("canonical", "archived", "pending_cleanup", "uncategorized")


class WikiStoreError(RuntimeError):
    pass


class WikiPageNotFound(WikiStoreError):
    pass


class StaleJobLeaseError(WikiStoreError):
    pass


@dataclass
class PendingChange:
    id: int = 0
    workspace_id: str = ""
    space_id: str = ""
    source_page_id: str = ""
    change_type: str = ""
    source_title: str = ""
    source_category: str = ""
    content_hash: str = ""
    fingerprint: str = ""
    dedupe_key: str = ""
    status: str = "pending"
    pause_reason: str = ""
    attempts: int = 0
    available_at: float = 0.0
    claimed_at: float | None = None
    claimed_by: str = ""
    last_error: str = ""
    created_at: float = 0.0
    updated_at: float = 0.0


@dataclass
class AutoMaintenanceJob:
    id: int = 0
    job_key: str = ""
    job_type: str = ""
    status: str = "pending"
    pause_reason: str = ""
    cycle_id: str = ""
    pending_change_id: int | None = None
    source_page_id: str = ""
    input_fingerprint: str = ""
    prompt_version: str = ""
    prompt_hash: str = ""
    attempts: int = 0
    available_at: float = 0.0
    claimed_at: float | None = None
    claimed_by: str = ""
    result_json: dict = field(default_factory=dict)
    last_error: str = ""
    created_at: float = 0.0
    updated_at: float = 0.0
    finished_at: float | None = None


@dataclass
class WikiCycleRecord:
    id: int = 0
    cycle_id: str = ""
    trigger: str = ""
    actor: str = ""
    status: str = "running"
    started_at: float = 0.0
    finished_at: float | None = None
    llm_calls: int = 0
    llm_tokens: int = 0
    budget_max_calls: int = 0
    budget_max_tokens: int = 0
    budget_exhausted: bool = False
    report: dict = field(default_factory=dict)
    error: str = ""


@dataclass
class WikiTopic:
    id: int = 0
    topic_key: str = ""
    topic_type: str = ""
    title: str = ""
    normalized_title: str = ""
    aliases: list[str] = field(default_factory=list)
    status: str = "discovered"
    input_fingerprint: str = ""
    prompt_version: str = ""
    prompt_hash: str = ""
    source_fingerprints: list[dict] = field(default_factory=list)
    wiki_page_slug: str = ""
    last_error: str = ""
    created_at: float = 0.0
    updated_at: float = 0.0


@dataclass
class SourceRecord:
    page_id: str
    workspace_id: str = ""
    space_id: str = ""
    space_slug: str = ""
    title: str = ""
    slug_id: str = ""
    content_hash: str = ""
    source_updated_at: float = 0.0
    category: str = "uncategorized"
    processed_hash: str = ""
    processed_at: float | None = None
    synced_at: float = 0.0
    created_at: float = 0.0


@dataclass
class DraftItem:
    id: str
    section: str = ""
    text: str = ""
    side: str = ""
    conflict_group: str = ""


@dataclass
class DraftCitation:
    item_id: str
    source_page_id: str = ""
    section: str = ""
    quote: str = ""
    id: str = ""
    verified: bool = False
    error: str | None = None


@dataclass
class DraftLink:
    kind: str = "wiki"
    target_page_id: str = ""
    target_slug: str = ""
    label: str = ""
    id: str = ""
    resolved: bool = False
    error: str | None = None


@dataclass
class WikiPage:
    id: str
    page_type: str
    slug: str
    title: str
    status: str = "draft"
    summary: str = ""
    items: list[DraftItem] = field(default_factory=list)
    citations: list[DraftCitation] = field(default_factory=list)
    links: list[DraftLink] = field(default_factory=list)
    meta: dict = field(default_factory=dict)
    source_page_ids: list[str] = field(default_factory=list)
    prompt_version: str = ""
    revision: int = 1
    human_edited: bool = False
    human_conflict: bool = False
    docmost_page_id: str = ""
    docmost_slug_id: str = ""
    docmost_space_id: str = ""
    approved_content_hash: str = ""
    approved_at: float | None = None
    approved_by: str = ""
    published_content_hash: str = ""
    published_at: float | None = None
    created_at: float = 0.0
    updated_at: float = 0.0


@dataclass
class WikiRevision:
    id: str
    wiki_page_id: str
    event: str
    content_revision: int
    target_revision: int | None = None
    status: str = "succeeded"
    before_snapshot: dict | None = None
    draft_snapshot: dict | None = None
    after_snapshot: dict | None = None
    docmost_page_id: str = ""
    error: str = ""
    created_by: str = ""
    created_at: float = 0.0


def _new_id() -> str:
    return str(uuid.uuid4())


def _ensure_child_ids(page: WikiPage) -> None:
    for citation in page.citations:
        if not citation.id:
            citation.id = _new_id()
    for link in page.links:
        if not link.id:
            link.id = _new_id()


def page_to_draft_snapshot(page: WikiPage) -> dict:
    return {
        "title": page.title,
        "slug": page.slug,
        "page_type": page.page_type,
        "summary": page.summary,
        "source_page_ids": list(page.source_page_ids),
        "prompt_version": page.prompt_version,
        "meta": copy.deepcopy(page.meta),
        "items": [
            {
                "id": item.id,
                "section": item.section,
                "text": item.text,
                "side": item.side,
                "conflict_group": item.conflict_group,
            }
            for item in page.items
        ],
        "citations": [
            {
                "id": citation.id,
                "item_id": citation.item_id,
                "source_page_id": citation.source_page_id,
                "section": citation.section,
                "quote": citation.quote,
                "verified": citation.verified,
                "error": citation.error,
            }
            for citation in page.citations
        ],
        "links": [
            {
                "id": link.id,
                "kind": link.kind,
                "target_page_id": link.target_page_id,
                "target_slug": link.target_slug,
                "label": link.label,
                "resolved": link.resolved,
                "error": link.error,
            }
            for link in page.links
        ],
    }


def page_from_draft_snapshot(existing: WikiPage, snapshot: dict) -> WikiPage:
    restored = copy.deepcopy(existing)
    restored.title = str(snapshot.get("title", ""))
    restored.slug = str(snapshot.get("slug", existing.slug))
    restored.page_type = str(snapshot.get("page_type", existing.page_type))
    restored.summary = str(snapshot.get("summary", ""))
    restored.source_page_ids = list(snapshot.get("source_page_ids") or [])
    restored.prompt_version = str(
        snapshot.get("prompt_version", existing.prompt_version)
    )
    restored.meta = copy.deepcopy(snapshot.get("meta") or {})
    restored.items = [
        DraftItem(
            id=str(item.get("id", f"item-{idx + 1}")),
            section=str(item.get("section", "")),
            text=str(item.get("text", "")),
            side=str(item.get("side", "")),
            conflict_group=str(item.get("conflict_group", "")),
        )
        for idx, item in enumerate(snapshot.get("items") or [])
    ]
    restored.citations = [
        DraftCitation(
            item_id=str(citation.get("item_id", "")),
            source_page_id=str(citation.get("source_page_id", "")),
            section=str(citation.get("section", "")),
            quote=str(citation.get("quote", "")),
            id=str(citation.get("id", "")),
            verified=bool(citation.get("verified", False)),
            error=citation.get("error"),
        )
        for citation in snapshot.get("citations") or []
    ]
    restored.links = [
        DraftLink(
            kind=str(link.get("kind", "wiki")),
            target_page_id=str(link.get("target_page_id", "")),
            target_slug=str(link.get("target_slug", "")),
            label=str(link.get("label", "")),
            id=str(link.get("id", "")),
            resolved=bool(link.get("resolved", False)),
            error=link.get("error"),
        )
        for link in snapshot.get("links") or []
    ]
    _ensure_child_ids(restored)
    return restored


class WikiStore(Protocol):
    schema_ready: bool
    auto_schema_ready: bool

    def ensure_schema(self) -> None: ...
    def ensure_auto_maintenance_schema(self) -> None: ...
    def upsert_sources(self, records: list[SourceRecord]) -> None: ...
    def list_sources(self) -> list[SourceRecord]: ...
    def mark_sources_processed(self, page_ids: list[str], now: float | None = None) -> None: ...
    def apply_source_snapshot(
        self, records: list[SourceRecord], changes: list[PendingChange]
    ) -> list[PendingChange]: ...
    def list_pending_changes(
        self,
        *,
        status: str | None = None,
        source_page_id: str | None = None,
        limit: int | None = None,
    ) -> list[PendingChange]: ...
    def update_pending_change(
        self, change_id: int, **fields
    ) -> PendingChange | None: ...
    def create_or_get_job(self, job: AutoMaintenanceJob) -> AutoMaintenanceJob: ...
    def get_job(self, job_id: int) -> AutoMaintenanceJob | None: ...
    def find_active_job_by_key(self, job_key: str) -> AutoMaintenanceJob | None: ...
    def find_done_job(self, job_key: str) -> AutoMaintenanceJob | None: ...
    def find_done_job_by_fingerprint(
        self, job_type: str, input_fingerprint: str
    ) -> AutoMaintenanceJob | None: ...
    def find_latest_done_job(
        self, job_type: str, input_fingerprint: str | None = None
    ) -> AutoMaintenanceJob | None: ...
    def list_jobs(
        self,
        *,
        status: str | None = None,
        job_type: str | None = None,
        limit: int | None = None,
    ) -> list[AutoMaintenanceJob]: ...
    def claim_jobs(
        self,
        *,
        now: float,
        limit: int,
        owner: str,
        max_attempts: int,
        cycle_id: str = "",
    ) -> list[AutoMaintenanceJob]: ...
    def update_job(
        self,
        job: AutoMaintenanceJob,
        *,
        expected_claimed_at: float | None = None,
    ) -> AutoMaintenanceJob: ...
    def recover_stale_jobs(
        self,
        *,
        now: float,
        stale_seconds: int,
        max_attempts: int,
    ) -> list[AutoMaintenanceJob]: ...
    def create_cycle(self, cycle: WikiCycleRecord) -> WikiCycleRecord: ...
    def update_cycle(self, cycle: WikiCycleRecord) -> WikiCycleRecord: ...
    def get_cycle(self, cycle_id: str) -> WikiCycleRecord | None: ...
    def list_cycles(self, limit: int = 20) -> list[WikiCycleRecord]: ...
    def earliest_cycle_started_at(self) -> float | None: ...
    def acquire_cycle_lock(self, owner: str, now: float | None = None) -> bool: ...
    def release_cycle_lock(self, owner: str) -> None: ...
    def save_topic(self, topic: WikiTopic) -> WikiTopic: ...
    def get_topic(self, topic_key: str) -> WikiTopic | None: ...
    def list_topics(self, limit: int | None = None) -> list[WikiTopic]: ...
    def auto_maintenance_counts(self) -> dict: ...
    def create_draft(self, page: WikiPage) -> WikiPage: ...
    def update_draft(self, page_id: str, page: WikiPage) -> WikiPage: ...
    def restore_page(self, page: WikiPage) -> WikiPage: ...
    def get_page(self, page_id: str) -> WikiPage | None: ...
    def list_pages(self, status: str | None = None, page_type: str | None = None) -> list[WikiPage]: ...
    def set_citations_validation(self, page_id: str, citations: list[DraftCitation]) -> None: ...
    def set_links_resolution(self, page_id: str, links: list[DraftLink]) -> None: ...
    def approve_draft(self, page_id: str, content_hash: str, actor: str, now: float | None = None) -> WikiPage: ...
    def mark_published(
        self,
        page_id: str,
        docmost_page_id: str,
        docmost_slug_id: str,
        docmost_space_id: str,
        content_hash: str,
        now: float | None = None,
    ) -> WikiPage: ...
    def set_status(self, page_id: str, status: str, now: float | None = None) -> WikiPage: ...
    def set_human_conflict(self, page_id: str, edited: bool = True, conflict: bool = True) -> None: ...
    def add_revision(self, revision: WikiRevision) -> WikiRevision: ...
    def list_revisions(self, page_id: str) -> list[WikiRevision]: ...
    def find_revision(self, page_id: str, content_revision: int) -> WikiRevision | None: ...
    def counts(self) -> dict: ...


class MemoryWikiStore:
    def __init__(self):
        self.schema_ready = True
        self.auto_schema_ready = False
        self._sources: dict[str, SourceRecord] = {}
        self._pages: dict[str, WikiPage] = {}
        self._revisions: list[WikiRevision] = []
        self._pending_changes: list[PendingChange] = []
        self._jobs: dict[int, AutoMaintenanceJob] = {}
        self._cycles: list[WikiCycleRecord] = []
        self._topics: dict[str, WikiTopic] = {}
        self._auto_seq = 0
        self._cycle_lock_owner: str | None = None
        self._auto_lock = threading.RLock()

    def ensure_schema(self) -> None:
        self.schema_ready = True

    def ensure_auto_maintenance_schema(self) -> None:
        self.auto_schema_ready = True

    def upsert_sources(self, records: list[SourceRecord]) -> None:
        now = time.time()
        for record in records:
            stored = copy.deepcopy(record)
            existing = self._sources.get(record.page_id)
            if existing is not None:
                stored.created_at = existing.created_at
                stored.processed_hash = existing.processed_hash
                stored.processed_at = existing.processed_at
            elif not stored.created_at:
                stored.created_at = stored.synced_at or now
            if not stored.synced_at:
                stored.synced_at = now
            self._sources[stored.page_id] = stored

    def list_sources(self) -> list[SourceRecord]:
        return [
            copy.deepcopy(self._sources[key]) for key in sorted(self._sources)
        ]

    def mark_sources_processed(
        self, page_ids: list[str], now: float | None = None
    ) -> None:
        current = time.time() if now is None else now
        for page_id in page_ids:
            record = self._sources.get(page_id)
            if record is not None:
                record.processed_hash = record.content_hash
                record.processed_at = current

    def create_draft(self, page: WikiPage) -> WikiPage:
        stored = copy.deepcopy(page)
        current = time.time()
        if not stored.id:
            stored.id = _new_id()
        stored.revision = 1
        stored.status = "draft"
        stored.created_at = stored.created_at or current
        stored.updated_at = current
        stored.approved_content_hash = ""
        stored.approved_at = None
        stored.approved_by = ""
        _ensure_child_ids(stored)
        self._pages[stored.id] = stored
        return copy.deepcopy(stored)

    def update_draft(self, page_id: str, page: WikiPage) -> WikiPage:
        existing = self._pages.get(page_id)
        if existing is None:
            raise WikiPageNotFound(page_id)
        updated = copy.deepcopy(page)
        updated.id = page_id
        updated.revision = existing.revision + 1
        updated.created_at = existing.created_at
        updated.updated_at = time.time()
        updated.status = "draft"
        updated.approved_content_hash = ""
        updated.approved_at = None
        updated.approved_by = ""
        updated.human_edited = existing.human_edited
        updated.human_conflict = existing.human_conflict
        updated.docmost_page_id = existing.docmost_page_id
        updated.docmost_slug_id = existing.docmost_slug_id
        updated.docmost_space_id = existing.docmost_space_id
        updated.published_content_hash = existing.published_content_hash
        updated.published_at = existing.published_at
        _ensure_child_ids(updated)
        self._pages[page_id] = updated
        return copy.deepcopy(updated)

    def restore_page(self, page: WikiPage) -> WikiPage:
        if page.id not in self._pages:
            raise WikiPageNotFound(page.id)
        restored = copy.deepcopy(page)
        restored.updated_at = time.time()
        _ensure_child_ids(restored)
        self._pages[page.id] = restored
        return copy.deepcopy(restored)

    def get_page(self, page_id: str) -> WikiPage | None:
        page = self._pages.get(page_id)
        return copy.deepcopy(page) if page is not None else None

    def list_pages(
        self, status: str | None = None, page_type: str | None = None
    ) -> list[WikiPage]:
        pages = [
            copy.deepcopy(page)
            for page in self._pages.values()
            if (status is None or page.status == status)
            and (page_type is None or page.page_type == page_type)
        ]
        return sorted(pages, key=lambda page: (page.created_at, page.id))

    def set_citations_validation(
        self, page_id: str, citations: list[DraftCitation]
    ) -> None:
        page = self._pages.get(page_id)
        if page is None:
            raise WikiPageNotFound(page_id)
        by_id = {citation.id: citation for citation in citations if citation.id}
        by_position = {
            index: citation for index, citation in enumerate(citations)
        }
        for index, current in enumerate(page.citations):
            replacement = by_id.get(current.id) or by_position.get(index)
            if replacement is not None:
                current.verified = replacement.verified
                current.error = replacement.error

    def set_links_resolution(self, page_id: str, links: list[DraftLink]) -> None:
        page = self._pages.get(page_id)
        if page is None:
            raise WikiPageNotFound(page_id)
        by_id = {link.id: link for link in links if link.id}
        by_position = {index: link for index, link in enumerate(links)}
        for index, current in enumerate(page.links):
            replacement = by_id.get(current.id) or by_position.get(index)
            if replacement is not None:
                current.resolved = replacement.resolved
                current.error = replacement.error

    def approve_draft(
        self, page_id: str, content_hash: str, actor: str, now: float | None = None
    ) -> WikiPage:
        page = self._pages.get(page_id)
        if page is None:
            raise WikiPageNotFound(page_id)
        current = time.time() if now is None else now
        page.status = "approved"
        page.approved_content_hash = content_hash
        page.approved_at = current
        page.approved_by = actor
        page.updated_at = current
        return copy.deepcopy(page)

    def mark_published(
        self,
        page_id: str,
        docmost_page_id: str,
        docmost_slug_id: str,
        docmost_space_id: str,
        content_hash: str,
        now: float | None = None,
    ) -> WikiPage:
        page = self._pages.get(page_id)
        if page is None:
            raise WikiPageNotFound(page_id)
        current = time.time() if now is None else now
        page.status = "published"
        page.docmost_page_id = docmost_page_id
        page.docmost_slug_id = docmost_slug_id
        page.docmost_space_id = docmost_space_id
        page.published_content_hash = content_hash
        page.published_at = current
        page.updated_at = current
        return copy.deepcopy(page)

    def set_status(
        self, page_id: str, status: str, now: float | None = None
    ) -> WikiPage:
        page = self._pages.get(page_id)
        if page is None:
            raise WikiPageNotFound(page_id)
        page.status = status
        page.updated_at = time.time() if now is None else now
        return copy.deepcopy(page)

    def set_human_conflict(
        self, page_id: str, edited: bool = True, conflict: bool = True
    ) -> None:
        page = self._pages.get(page_id)
        if page is None:
            raise WikiPageNotFound(page_id)
        page.human_edited = edited
        page.human_conflict = conflict
        page.updated_at = time.time()

    def add_revision(self, revision: WikiRevision) -> WikiRevision:
        stored = copy.deepcopy(revision)
        if not stored.id:
            stored.id = _new_id()
        if not stored.created_at:
            stored.created_at = time.time()
        self._revisions.append(stored)
        return copy.deepcopy(stored)

    def list_revisions(self, page_id: str) -> list[WikiRevision]:
        revisions = [
            copy.deepcopy(revision)
            for revision in self._revisions
            if revision.wiki_page_id == page_id
        ]
        return sorted(revisions, key=lambda item: (item.created_at, item.id))

    def find_revision(
        self, page_id: str, content_revision: int
    ) -> WikiRevision | None:
        matches = [
            revision
            for revision in self._revisions
            if revision.wiki_page_id == page_id
            and revision.content_revision == content_revision
            and revision.status == "succeeded"
            and revision.event in ("publish", "rollback")
        ]
        if not matches:
            return None
        matches.sort(key=lambda item: (item.created_at, item.id))
        return copy.deepcopy(matches[-1])

    def counts(self) -> dict:
        statuses = {"draft": 0, "approved": 0, "published": 0}
        for page in self._pages.values():
            if page.status in statuses:
                statuses[page.status] += 1
        return {
            "source_pages": len(self._sources),
            "canonical_sources": sum(
                1
                for source in self._sources.values()
                if source.category == "canonical"
            ),
            "draft_pages": statuses["draft"],
            "approved_pages": statuses["approved"],
            "published_pages": statuses["published"],
            "items": sum(len(page.items) for page in self._pages.values()),
            "citations": sum(len(page.citations) for page in self._pages.values()),
            "links": sum(len(page.links) for page in self._pages.values()),
            "revisions": len(self._revisions),
        }

    def _next_auto_id(self) -> int:
        self._auto_seq += 1
        return self._auto_seq

    def apply_source_snapshot(
        self, records: list[SourceRecord], changes: list[PendingChange]
    ) -> list[PendingChange]:
        with self._auto_lock:
            now = time.time()
            for record in records:
                stored = copy.deepcopy(record)
                existing = self._sources.get(record.page_id)
                if existing is not None:
                    stored.created_at = existing.created_at
                    stored.processed_hash = existing.processed_hash
                    stored.processed_at = existing.processed_at
                elif not stored.created_at:
                    stored.created_at = stored.synced_at or now
                if not stored.synced_at:
                    stored.synced_at = now
                self._sources[stored.page_id] = stored
            accepted: list[PendingChange] = []
            for change in changes:
                item = copy.deepcopy(change)
                active = next(
                    (
                        row
                        for row in self._pending_changes
                        if row.dedupe_key == item.dedupe_key
                        and row.status in ("pending", "applying", "failed", "paused")
                    ),
                    None,
                )
                if active is not None:
                    accepted.append(copy.deepcopy(active))
                    continue
                item.id = self._next_auto_id()
                if not item.created_at:
                    item.created_at = now
                if not item.updated_at:
                    item.updated_at = item.created_at
                self._pending_changes.append(item)
                accepted.append(copy.deepcopy(item))
            return accepted

    def list_pending_changes(
        self,
        *,
        status: str | None = None,
        source_page_id: str | None = None,
        limit: int | None = None,
    ) -> list[PendingChange]:
        with self._auto_lock:
            rows = [
                copy.deepcopy(row)
                for row in self._pending_changes
                if (status is None or row.status == status)
                and (
                    source_page_id is None
                    or row.source_page_id == source_page_id
                )
            ]
        rows.sort(key=lambda row: row.id)
        if limit is not None:
            rows = rows[-limit:]
        return rows

    def update_pending_change(
        self, change_id: int, **fields
    ) -> PendingChange | None:
        with self._auto_lock:
            row = next(
                (item for item in self._pending_changes if item.id == int(change_id)),
                None,
            )
            if row is None:
                return None
            allowed = {
                "status",
                "pause_reason",
                "attempts",
                "available_at",
                "claimed_at",
                "claimed_by",
                "last_error",
                "fingerprint",
                "updated_at",
            }
            for key, value in fields.items():
                if key in allowed:
                    setattr(row, key, value)
            row.updated_at = fields.get("updated_at", time.time())
            return copy.deepcopy(row)

    def create_or_get_job(self, job: AutoMaintenanceJob) -> AutoMaintenanceJob:
        with self._auto_lock:
            active = next(
                (
                    existing
                    for existing in self._jobs.values()
                    if existing.job_key == job.job_key
                    and existing.status in ("pending", "applying", "failed", "paused")
                ),
                None,
            )
            if active is not None:
                return copy.deepcopy(active)
            stored = copy.deepcopy(job)
            stored.id = self._next_auto_id()
            now = time.time()
            if not stored.created_at:
                stored.created_at = now
            if not stored.updated_at:
                stored.updated_at = stored.created_at
            if not stored.available_at:
                stored.available_at = stored.created_at
            stored.result_json = copy.deepcopy(stored.result_json or {})
            self._jobs[stored.id] = stored
            return copy.deepcopy(stored)

    def get_job(self, job_id: int) -> AutoMaintenanceJob | None:
        with self._auto_lock:
            job = self._jobs.get(int(job_id))
            return copy.deepcopy(job) if job is not None else None

    def find_active_job_by_key(self, job_key: str) -> AutoMaintenanceJob | None:
        with self._auto_lock:
            for job in sorted(self._jobs.values(), key=lambda item: item.id):
                if job.job_key == job_key and job.status in (
                    "pending",
                    "applying",
                    "failed",
                    "paused",
                ):
                    return copy.deepcopy(job)
        return None

    def find_done_job(self, job_key: str) -> AutoMaintenanceJob | None:
        with self._auto_lock:
            matches = [
                job
                for job in self._jobs.values()
                if job.job_key == job_key and job.status == "done"
            ]
        if not matches:
            return None
        matches.sort(key=lambda item: (item.finished_at or 0, item.id))
        return copy.deepcopy(matches[-1])

    def find_done_job_by_fingerprint(
        self, job_type: str, input_fingerprint: str
    ) -> AutoMaintenanceJob | None:
        with self._auto_lock:
            matches = [
                job
                for job in self._jobs.values()
                if job.job_type == job_type
                and job.input_fingerprint == input_fingerprint
                and job.status == "done"
            ]
        if not matches:
            return None
        matches.sort(key=lambda item: (item.finished_at or 0, item.id))
        return copy.deepcopy(matches[-1])

    def find_latest_done_job(
        self, job_type: str, input_fingerprint: str | None = None
    ) -> AutoMaintenanceJob | None:
        with self._auto_lock:
            matches = [
                job
                for job in self._jobs.values()
                if job.job_type == job_type
                and job.status == "done"
                and (
                    input_fingerprint is None
                    or job.input_fingerprint == input_fingerprint
                )
            ]
        if not matches:
            return None
        matches.sort(key=lambda item: (item.finished_at or 0, item.id))
        return copy.deepcopy(matches[-1])

    def list_jobs(
        self,
        *,
        status: str | None = None,
        job_type: str | None = None,
        limit: int | None = None,
    ) -> list[AutoMaintenanceJob]:
        with self._auto_lock:
            jobs = [
                copy.deepcopy(job)
                for job in self._jobs.values()
                if (status is None or job.status == status)
                and (job_type is None or job.job_type == job_type)
            ]
        jobs.sort(key=lambda item: item.id)
        if limit is not None:
            jobs = jobs[-limit:]
        return jobs

    def claim_jobs(
        self,
        *,
        now: float,
        limit: int,
        owner: str,
        max_attempts: int,
        cycle_id: str = "",
    ) -> list[AutoMaintenanceJob]:
        claimed: list[AutoMaintenanceJob] = []
        if limit <= 0:
            return claimed
        with self._auto_lock:
            for job in sorted(self._jobs.values(), key=lambda item: item.id):
                if len(claimed) >= limit:
                    break
                eligible = job.status == "pending" or (
                    job.status == "failed" and job.attempts < max_attempts
                )
                if not eligible:
                    continue
                if job.attempts >= max_attempts or job.available_at > now:
                    continue
                job.status = "applying"
                job.attempts += 1
                job.claimed_at = now
                job.claimed_by = owner
                if cycle_id:
                    job.cycle_id = cycle_id
                job.updated_at = now
                claimed.append(copy.deepcopy(job))
        return claimed

    def update_job(
        self,
        job: AutoMaintenanceJob,
        *,
        expected_claimed_at: float | None = None,
    ) -> AutoMaintenanceJob:
        with self._auto_lock:
            existing = self._jobs.get(int(job.id))
            if existing is None:
                raise WikiStoreError(f"wiki job not found: {job.id}")
            if (
                expected_claimed_at is not None
                and existing.claimed_at != expected_claimed_at
            ):
                raise StaleJobLeaseError(
                    f"wiki job lease changed: {job.id}"
                )
            stored = copy.deepcopy(job)
            stored.id = existing.id
            stored.created_at = existing.created_at
            stored.updated_at = job.updated_at or time.time()
            stored.result_json = copy.deepcopy(job.result_json or {})
            self._jobs[stored.id] = stored
            return copy.deepcopy(stored)

    def recover_stale_jobs(
        self,
        *,
        now: float,
        stale_seconds: int,
        max_attempts: int,
    ) -> list[AutoMaintenanceJob]:
        threshold = now - max(0, int(stale_seconds))
        recovered: list[AutoMaintenanceJob] = []
        with self._auto_lock:
            for job in sorted(self._jobs.values(), key=lambda item: item.id):
                if job.status != "applying":
                    continue
                touched = job.updated_at or job.claimed_at or 0.0
                if touched >= threshold:
                    continue
                if job.attempts < max_attempts:
                    job.status = "pending"
                    job.pause_reason = ""
                    job.available_at = now
                else:
                    job.status = "failed"
                    job.finished_at = now
                job.last_error = job.last_error or "stale job recovered after timeout"
                job.updated_at = now
                recovered.append(copy.deepcopy(job))
        return recovered

    def create_cycle(self, cycle: WikiCycleRecord) -> WikiCycleRecord:
        with self._auto_lock:
            stored = copy.deepcopy(cycle)
            stored.id = self._next_auto_id()
            stored.report = copy.deepcopy(stored.report or {})
            self._cycles.append(stored)
            return copy.deepcopy(stored)

    def update_cycle(self, cycle: WikiCycleRecord) -> WikiCycleRecord:
        with self._auto_lock:
            for index, existing in enumerate(self._cycles):
                if existing.cycle_id == cycle.cycle_id:
                    stored = copy.deepcopy(cycle)
                    stored.id = existing.id
                    stored.report = copy.deepcopy(cycle.report or {})
                    self._cycles[index] = stored
                    return copy.deepcopy(stored)
            raise WikiStoreError(f"wiki cycle not found: {cycle.cycle_id}")

    def get_cycle(self, cycle_id: str) -> WikiCycleRecord | None:
        with self._auto_lock:
            for cycle in self._cycles:
                if cycle.cycle_id == cycle_id:
                    return copy.deepcopy(cycle)
        return None

    def list_cycles(self, limit: int = 20) -> list[WikiCycleRecord]:
        with self._auto_lock:
            cycles = [copy.deepcopy(cycle) for cycle in self._cycles]
        cycles.sort(key=lambda item: (item.started_at, item.id), reverse=True)
        if limit is not None:
            cycles = cycles[: max(0, int(limit))]
        return cycles

    def earliest_cycle_started_at(self) -> float | None:
        with self._auto_lock:
            values = [cycle.started_at for cycle in self._cycles if cycle.started_at]
        return min(values) if values else None

    def acquire_cycle_lock(self, owner: str, now: float | None = None) -> bool:
        with self._auto_lock:
            if self._cycle_lock_owner is not None:
                return False
            self._cycle_lock_owner = owner
            return True

    def release_cycle_lock(self, owner: str) -> None:
        with self._auto_lock:
            if self._cycle_lock_owner == owner:
                self._cycle_lock_owner = None

    def save_topic(self, topic: WikiTopic) -> WikiTopic:
        with self._auto_lock:
            existing = self._topics.get(topic.topic_key)
            stored = copy.deepcopy(topic)
            now = time.time()
            if existing is not None:
                stored.id = existing.id
                stored.created_at = existing.created_at
            else:
                stored.id = self._next_auto_id()
                if not stored.created_at:
                    stored.created_at = now
            if not stored.updated_at:
                stored.updated_at = stored.created_at
            stored.aliases = list(stored.aliases or [])
            stored.source_fingerprints = copy.deepcopy(
                stored.source_fingerprints or []
            )
            self._topics[stored.topic_key] = stored
            return copy.deepcopy(stored)

    def get_topic(self, topic_key: str) -> WikiTopic | None:
        with self._auto_lock:
            topic = self._topics.get(topic_key)
            return copy.deepcopy(topic) if topic is not None else None

    def list_topics(self, limit: int | None = None) -> list[WikiTopic]:
        with self._auto_lock:
            topics = [copy.deepcopy(topic) for topic in self._topics.values()]
        topics.sort(key=lambda item: item.id)
        if limit is not None:
            topics = topics[-limit:]
        return topics

    def auto_maintenance_counts(self) -> dict:
        with self._auto_lock:
            job_counts = {
                "pending": 0,
                "applying": 0,
                "failed": 0,
                "paused": 0,
                "done": 0,
            }
            paused_reasons: dict[str, int] = {}
            for job in self._jobs.values():
                if job.status in job_counts:
                    job_counts[job.status] += 1
                if job.status == "paused":
                    reason = job.pause_reason or "unknown"
                    paused_reasons[reason] = paused_reasons.get(reason, 0) + 1
            change_counts = {
                "pending": 0,
                "applying": 0,
                "failed": 0,
                "paused": 0,
                "done": 0,
            }
            for change in self._pending_changes:
                if change.status in change_counts:
                    change_counts[change.status] += 1
            latest = sorted(
                self._cycles,
                key=lambda item: (item.started_at, item.id),
                reverse=True,
            )
            organizer_suggestions: list[dict] = []
            for job in sorted(
                (item for item in self._jobs.values() if item.job_type == "organizer"),
                key=lambda item: item.id,
                reverse=True,
            ):
                suggestions = (job.result_json or {}).get("suggestions")
                if isinstance(suggestions, list):
                    organizer_suggestions = copy.deepcopy(suggestions)
                    break
            return {
                "jobs": job_counts,
                "paused_reasons": paused_reasons,
                "changes": change_counts,
                "latest_cycle": copy.deepcopy(latest[0]) if latest else None,
                "organizer_suggestions": organizer_suggestions,
            }


def _json(value) -> str:
    return json.dumps(value, ensure_ascii=False)


class PostgresWikiStore:
    def __init__(self, database_url: str):
        self.database_url = database_url
        self.schema_ready = False
        self.auto_schema_ready = False
        self._cycle_lock_conn = None
        self._cycle_lock_owner: str | None = None
        self._cycle_lock_guard = threading.RLock()

    def _connect(self):
        return psycopg.connect(self.database_url)

    def ensure_schema(self) -> None:
        with self._connect() as conn:
            conn.execute(WIKI_SCHEMA_SQL)
            conn.commit()
        self.schema_ready = True

    def ensure_auto_maintenance_schema(self) -> None:
        with self._connect() as conn:
            conn.execute(WIKI_AUTO_MAINTENANCE_SCHEMA_SQL)
            conn.commit()
        self.auto_schema_ready = True

    def upsert_sources(self, records: list[SourceRecord]) -> None:
        with self._connect() as conn:
            for record in records:
                conn.execute(
                    """INSERT INTO wiki_source_pages
                       (page_id, workspace_id, space_id, space_slug, title, slug_id,
                        content_hash, source_updated_at, category, processed_hash,
                        processed_at, synced_at, created_at)
                       VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                       ON CONFLICT (page_id) DO UPDATE SET
                         workspace_id=EXCLUDED.workspace_id,
                         space_id=EXCLUDED.space_id,
                         space_slug=EXCLUDED.space_slug,
                         title=EXCLUDED.title,
                         slug_id=EXCLUDED.slug_id,
                         content_hash=EXCLUDED.content_hash,
                         source_updated_at=EXCLUDED.source_updated_at,
                         category=EXCLUDED.category,
                         synced_at=EXCLUDED.synced_at""",
                    (
                        record.page_id,
                        record.workspace_id,
                        record.space_id,
                        record.space_slug,
                        record.title,
                        record.slug_id,
                        record.content_hash,
                        record.source_updated_at,
                        record.category,
                        record.processed_hash,
                        record.processed_at,
                        record.synced_at,
                        record.created_at,
                    ),
                )
            conn.commit()

    def list_sources(self) -> list[SourceRecord]:
        with self._connect() as conn:
            rows = conn.execute(
                """SELECT page_id, workspace_id, space_id, space_slug, title, slug_id,
                          content_hash, source_updated_at, category, processed_hash,
                          processed_at, synced_at, created_at
                   FROM wiki_source_pages ORDER BY page_id"""
            ).fetchall()
        return [
            SourceRecord(
                page_id=row[0],
                workspace_id=row[1],
                space_id=row[2],
                space_slug=row[3],
                title=row[4],
                slug_id=row[5],
                content_hash=row[6],
                source_updated_at=row[7],
                category=row[8],
                processed_hash=row[9],
                processed_at=row[10],
                synced_at=row[11],
                created_at=row[12],
            )
            for row in rows
        ]

    def mark_sources_processed(
        self, page_ids: list[str], now: float | None = None
    ) -> None:
        current = time.time() if now is None else now
        with self._connect() as conn:
            for page_id in page_ids:
                conn.execute(
                    """UPDATE wiki_source_pages SET processed_hash=content_hash,
                       processed_at=%s WHERE page_id=%s""",
                    (current, page_id),
                )
            conn.commit()

    def _insert_children(self, conn, page: WikiPage) -> None:
        conn.execute(
            "DELETE FROM wiki_items WHERE wiki_page_id=%s", (page.id,)
        )
        conn.execute(
            "DELETE FROM wiki_citations WHERE wiki_page_id=%s", (page.id,)
        )
        conn.execute(
            "DELETE FROM wiki_links WHERE wiki_page_id=%s", (page.id,)
        )
        for index, item in enumerate(page.items):
            conn.execute(
                """INSERT INTO wiki_items
                   (wiki_page_id, item_id, position, section, text, side, conflict_group)
                   VALUES (%s,%s,%s,%s,%s,%s,%s)""",
                (
                    page.id,
                    item.id,
                    index,
                    item.section,
                    item.text,
                    item.side,
                    item.conflict_group,
                ),
            )
        for index, citation in enumerate(page.citations):
            conn.execute(
                """INSERT INTO wiki_citations
                   (id, wiki_page_id, item_id, position, source_page_id, section,
                    quote, verified, error)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                (
                    citation.id,
                    page.id,
                    citation.item_id,
                    index,
                    citation.source_page_id,
                    citation.section,
                    citation.quote,
                    citation.verified,
                    citation.error,
                ),
            )
        for index, link in enumerate(page.links):
            conn.execute(
                """INSERT INTO wiki_links
                   (id, wiki_page_id, position, kind, target_page_id, target_slug,
                    label, resolved, error)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                (
                    link.id,
                    page.id,
                    index,
                    link.kind,
                    link.target_page_id,
                    link.target_slug,
                    link.label,
                    link.resolved,
                    link.error,
                ),
            )

    def _insert_page(self, conn, page: WikiPage) -> None:
        conn.execute(
            """INSERT INTO wiki_pages
               (id, page_type, slug, title, status, summary, source_page_ids, meta,
                prompt_version, revision, human_edited, human_conflict,
                docmost_page_id, docmost_slug_id, docmost_space_id,
                approved_content_hash, approved_at, approved_by,
                published_content_hash, published_at, created_at, updated_at)
               VALUES (%s,%s,%s,%s,%s,%s,%s::jsonb,%s::jsonb,%s,%s,%s,%s,
                       %s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
            (
                page.id,
                page.page_type,
                page.slug,
                page.title,
                page.status,
                page.summary,
                _json(list(page.source_page_ids)),
                _json(page.meta or {}),
                page.prompt_version,
                page.revision,
                page.human_edited,
                page.human_conflict,
                page.docmost_page_id,
                page.docmost_slug_id,
                page.docmost_space_id,
                page.approved_content_hash,
                page.approved_at,
                page.approved_by,
                page.published_content_hash,
                page.published_at,
                page.created_at,
                page.updated_at,
            ),
        )
        self._insert_children(conn, page)

    def _update_page(self, conn, page: WikiPage) -> None:
        conn.execute(
            """UPDATE wiki_pages SET
               page_type=%s, slug=%s, title=%s, status=%s, summary=%s,
               source_page_ids=%s::jsonb, meta=%s::jsonb, prompt_version=%s,
               revision=%s, human_edited=%s, human_conflict=%s,
               docmost_page_id=%s, docmost_slug_id=%s, docmost_space_id=%s,
               approved_content_hash=%s, approved_at=%s, approved_by=%s,
               published_content_hash=%s, published_at=%s, updated_at=%s
               WHERE id=%s""",
            (
                page.page_type,
                page.slug,
                page.title,
                page.status,
                page.summary,
                _json(list(page.source_page_ids)),
                _json(page.meta or {}),
                page.prompt_version,
                page.revision,
                page.human_edited,
                page.human_conflict,
                page.docmost_page_id,
                page.docmost_slug_id,
                page.docmost_space_id,
                page.approved_content_hash,
                page.approved_at,
                page.approved_by,
                page.published_content_hash,
                page.published_at,
                page.updated_at,
                page.id,
            ),
        )
        self._insert_children(conn, page)

    def _load_page(self, conn, page_id: str) -> WikiPage | None:
        row = conn.execute(
            """SELECT id, page_type, slug, title, status, summary,
                      source_page_ids, meta, prompt_version, revision,
                      human_edited, human_conflict, docmost_page_id,
                      docmost_slug_id, docmost_space_id, approved_content_hash,
                      approved_at, approved_by, published_content_hash,
                      published_at, created_at, updated_at
               FROM wiki_pages WHERE id=%s""",
            (page_id,),
        ).fetchone()
        if not row:
            return None
        items = [
            DraftItem(
                id=item[0],
                section=item[1],
                text=item[2],
                side=item[3],
                conflict_group=item[4],
            )
            for item in conn.execute(
                """SELECT item_id, section, text, side, conflict_group
                   FROM wiki_items WHERE wiki_page_id=%s
                   ORDER BY position, item_id""",
                (page_id,),
            ).fetchall()
        ]
        citations = [
            DraftCitation(
                id=row_item[0],
                item_id=row_item[1],
                source_page_id=row_item[2],
                section=row_item[3],
                quote=row_item[4],
                verified=row_item[5],
                error=row_item[6],
            )
            for row_item in conn.execute(
                """SELECT id, item_id, source_page_id, section, quote, verified, error
                   FROM wiki_citations WHERE wiki_page_id=%s
                   ORDER BY position, id""",
                (page_id,),
            ).fetchall()
        ]
        links = [
            DraftLink(
                id=link[0],
                kind=link[1],
                target_page_id=link[2],
                target_slug=link[3],
                label=link[4],
                resolved=link[5],
                error=link[6],
            )
            for link in conn.execute(
                """SELECT id, kind, target_page_id, target_slug, label, resolved, error
                   FROM wiki_links WHERE wiki_page_id=%s
                   ORDER BY position, id""",
                (page_id,),
            ).fetchall()
        ]
        return WikiPage(
            id=row[0],
            page_type=row[1],
            slug=row[2],
            title=row[3],
            status=row[4],
            summary=row[5],
            items=items,
            citations=citations,
            links=links,
            meta=row[7] or {},
            source_page_ids=row[6] or [],
            prompt_version=row[8],
            revision=row[9],
            human_edited=bool(row[10]),
            human_conflict=bool(row[11]),
            docmost_page_id=row[12],
            docmost_slug_id=row[13],
            docmost_space_id=row[14],
            approved_content_hash=row[15],
            approved_at=row[16],
            approved_by=row[17],
            published_content_hash=row[18],
            published_at=row[19],
            created_at=row[20],
            updated_at=row[21],
        )

    def create_draft(self, page: WikiPage) -> WikiPage:
        stored = copy.deepcopy(page)
        current = time.time()
        if not stored.id:
            stored.id = _new_id()
        stored.revision = 1
        stored.status = "draft"
        stored.created_at = stored.created_at or current
        stored.updated_at = current
        stored.approved_content_hash = ""
        stored.approved_at = None
        stored.approved_by = ""
        _ensure_child_ids(stored)
        with self._connect() as conn:
            self._insert_page(conn, stored)
            conn.commit()
        result = self.get_page(stored.id)
        assert result is not None
        return result

    def update_draft(self, page_id: str, page: WikiPage) -> WikiPage:
        existing = self.get_page(page_id)
        if existing is None:
            raise WikiPageNotFound(page_id)
        updated = copy.deepcopy(page)
        updated.id = page_id
        updated.revision = existing.revision + 1
        updated.created_at = existing.created_at
        updated.updated_at = time.time()
        updated.status = "draft"
        updated.approved_content_hash = ""
        updated.approved_at = None
        updated.approved_by = ""
        updated.human_edited = existing.human_edited
        updated.human_conflict = existing.human_conflict
        updated.docmost_page_id = existing.docmost_page_id
        updated.docmost_slug_id = existing.docmost_slug_id
        updated.docmost_space_id = existing.docmost_space_id
        updated.published_content_hash = existing.published_content_hash
        updated.published_at = existing.published_at
        _ensure_child_ids(updated)
        with self._connect() as conn:
            self._update_page(conn, updated)
            conn.commit()
        result = self.get_page(page_id)
        assert result is not None
        return result

    def restore_page(self, page: WikiPage) -> WikiPage:
        existing = self.get_page(page.id)
        if existing is None:
            raise WikiPageNotFound(page.id)
        restored = copy.deepcopy(page)
        restored.updated_at = time.time()
        _ensure_child_ids(restored)
        with self._connect() as conn:
            self._update_page(conn, restored)
            conn.commit()
        result = self.get_page(page.id)
        assert result is not None
        return result

    def get_page(self, page_id: str) -> WikiPage | None:
        with self._connect() as conn:
            return self._load_page(conn, page_id)

    def list_pages(
        self, status: str | None = None, page_type: str | None = None
    ) -> list[WikiPage]:
        query = "SELECT id FROM wiki_pages WHERE 1=1"
        params: list = []
        if status is not None:
            query += " AND status=%s"
            params.append(status)
        if page_type is not None:
            query += " AND page_type=%s"
            params.append(page_type)
        query += " ORDER BY created_at, id"
        with self._connect() as conn:
            ids = [row[0] for row in conn.execute(query, params).fetchall()]
            pages = [self._load_page(conn, page_id) for page_id in ids]
        return [page for page in pages if page is not None]

    def set_citations_validation(
        self, page_id: str, citations: list[DraftCitation]
    ) -> None:
        page = self.get_page(page_id)
        if page is None:
            raise WikiPageNotFound(page_id)
        by_id = {citation.id: citation for citation in citations if citation.id}
        with self._connect() as conn:
            for index, current in enumerate(page.citations):
                replacement = by_id.get(current.id)
                if replacement is None and index < len(citations):
                    replacement = citations[index]
                if replacement is None:
                    continue
                conn.execute(
                    "UPDATE wiki_citations SET verified=%s, error=%s WHERE id=%s AND wiki_page_id=%s",
                    (
                        replacement.verified,
                        replacement.error,
                        current.id,
                        page_id,
                    ),
                )
            conn.commit()

    def set_links_resolution(self, page_id: str, links: list[DraftLink]) -> None:
        page = self.get_page(page_id)
        if page is None:
            raise WikiPageNotFound(page_id)
        by_id = {link.id: link for link in links if link.id}
        with self._connect() as conn:
            for index, current in enumerate(page.links):
                replacement = by_id.get(current.id)
                if replacement is None and index < len(links):
                    replacement = links[index]
                if replacement is None:
                    continue
                conn.execute(
                    "UPDATE wiki_links SET resolved=%s, error=%s WHERE id=%s AND wiki_page_id=%s",
                    (
                        replacement.resolved,
                        replacement.error,
                        current.id,
                        page_id,
                    ),
                )
            conn.commit()

    def approve_draft(
        self, page_id: str, content_hash: str, actor: str, now: float | None = None
    ) -> WikiPage:
        current = time.time() if now is None else now
        with self._connect() as conn:
            result = conn.execute(
                """UPDATE wiki_pages SET status='approved',
                   approved_content_hash=%s, approved_at=%s, approved_by=%s,
                   updated_at=%s WHERE id=%s""",
                (content_hash, current, actor, current, page_id),
            )
            conn.commit()
            if result.rowcount == 0:
                raise WikiPageNotFound(page_id)
        page = self.get_page(page_id)
        assert page is not None
        return page

    def mark_published(
        self,
        page_id: str,
        docmost_page_id: str,
        docmost_slug_id: str,
        docmost_space_id: str,
        content_hash: str,
        now: float | None = None,
    ) -> WikiPage:
        current = time.time() if now is None else now
        with self._connect() as conn:
            result = conn.execute(
                """UPDATE wiki_pages SET status='published',
                   docmost_page_id=%s, docmost_slug_id=%s, docmost_space_id=%s,
                   published_content_hash=%s, published_at=%s, updated_at=%s
                   WHERE id=%s""",
                (
                    docmost_page_id,
                    docmost_slug_id,
                    docmost_space_id,
                    content_hash,
                    current,
                    current,
                    page_id,
                ),
            )
            conn.commit()
            if result.rowcount == 0:
                raise WikiPageNotFound(page_id)
        page = self.get_page(page_id)
        assert page is not None
        return page

    def set_status(
        self, page_id: str, status: str, now: float | None = None
    ) -> WikiPage:
        current = time.time() if now is None else now
        with self._connect() as conn:
            result = conn.execute(
                "UPDATE wiki_pages SET status=%s, updated_at=%s WHERE id=%s",
                (status, current, page_id),
            )
            conn.commit()
            if result.rowcount == 0:
                raise WikiPageNotFound(page_id)
        page = self.get_page(page_id)
        assert page is not None
        return page

    def set_human_conflict(
        self, page_id: str, edited: bool = True, conflict: bool = True
    ) -> None:
        with self._connect() as conn:
            result = conn.execute(
                "UPDATE wiki_pages SET human_edited=%s, human_conflict=%s, updated_at=%s WHERE id=%s",
                (edited, conflict, time.time(), page_id),
            )
            conn.commit()
            if result.rowcount == 0:
                raise WikiPageNotFound(page_id)

    def add_revision(self, revision: WikiRevision) -> WikiRevision:
        stored = copy.deepcopy(revision)
        if not stored.id:
            stored.id = _new_id()
        if not stored.created_at:
            stored.created_at = time.time()

        def snapshot(value):
            return _json(value) if value is not None else None

        with self._connect() as conn:
            conn.execute(
                """INSERT INTO wiki_revisions
                   (id, wiki_page_id, event, content_revision, target_revision,
                    status, before_snapshot, draft_snapshot, after_snapshot,
                    docmost_page_id, error, created_by, created_at)
                   VALUES (%s,%s,%s,%s,%s,%s,%s::jsonb,%s::jsonb,%s::jsonb,
                           %s,%s,%s,%s)""",
                (
                    stored.id,
                    stored.wiki_page_id,
                    stored.event,
                    stored.content_revision,
                    stored.target_revision,
                    stored.status,
                    snapshot(stored.before_snapshot),
                    snapshot(stored.draft_snapshot),
                    snapshot(stored.after_snapshot),
                    stored.docmost_page_id,
                    stored.error,
                    stored.created_by,
                    stored.created_at,
                ),
            )
            conn.commit()
        return stored

    def _row_to_revision(self, row) -> WikiRevision:
        return WikiRevision(
            id=row[0],
            wiki_page_id=row[1],
            event=row[2],
            content_revision=row[3],
            target_revision=row[4],
            status=row[5],
            before_snapshot=row[6],
            draft_snapshot=row[7],
            after_snapshot=row[8],
            docmost_page_id=row[9],
            error=row[10],
            created_by=row[11],
            created_at=row[12],
        )

    def list_revisions(self, page_id: str) -> list[WikiRevision]:
        with self._connect() as conn:
            rows = conn.execute(
                """SELECT id, wiki_page_id, event, content_revision, target_revision,
                          status, before_snapshot, draft_snapshot, after_snapshot,
                          docmost_page_id, error, created_by, created_at
                   FROM wiki_revisions WHERE wiki_page_id=%s
                   ORDER BY created_at, id""",
                (page_id,),
            ).fetchall()
        return [self._row_to_revision(row) for row in rows]

    def find_revision(
        self, page_id: str, content_revision: int
    ) -> WikiRevision | None:
        with self._connect() as conn:
            row = conn.execute(
                """SELECT id, wiki_page_id, event, content_revision, target_revision,
                          status, before_snapshot, draft_snapshot, after_snapshot,
                          docmost_page_id, error, created_by, created_at
                   FROM wiki_revisions
                   WHERE wiki_page_id=%s AND content_revision=%s
                     AND status='succeeded' AND event IN ('publish','rollback')
                   ORDER BY created_at DESC, id DESC LIMIT 1""",
                (page_id, content_revision),
            ).fetchone()
        return self._row_to_revision(row) if row else None

    def counts(self) -> dict:
        with self._connect() as conn:
            row = conn.execute(
                """SELECT
                   (SELECT count(*) FROM wiki_source_pages),
                   (SELECT count(*) FROM wiki_source_pages WHERE category='canonical'),
                   (SELECT count(*) FROM wiki_pages WHERE status='draft'),
                   (SELECT count(*) FROM wiki_pages WHERE status='approved'),
                   (SELECT count(*) FROM wiki_pages WHERE status='published'),
                   (SELECT count(*) FROM wiki_items),
                   (SELECT count(*) FROM wiki_citations),
                   (SELECT count(*) FROM wiki_links),
                   (SELECT count(*) FROM wiki_revisions)"""
            ).fetchone()
        return {
            "source_pages": int(row[0]),
            "canonical_sources": int(row[1]),
            "draft_pages": int(row[2]),
            "approved_pages": int(row[3]),
            "published_pages": int(row[4]),
            "items": int(row[5]),
            "citations": int(row[6]),
            "links": int(row[7]),
            "revisions": int(row[8]),
        }

    @staticmethod
    def _pending_from_row(row) -> PendingChange:
        return PendingChange(
            id=int(row[0]),
            workspace_id=row[1] or "",
            space_id=row[2] or "",
            source_page_id=row[3] or "",
            change_type=row[4] or "",
            source_title=row[5] or "",
            source_category=row[6] or "",
            content_hash=row[7] or "",
            fingerprint=row[8] or "",
            dedupe_key=row[9] or "",
            status=row[10] or "pending",
            pause_reason=row[11] or "",
            attempts=int(row[12] or 0),
            available_at=float(row[13] or 0.0),
            claimed_at=row[14],
            claimed_by=row[15] or "",
            last_error=row[16] or "",
            created_at=float(row[17] or 0.0),
            updated_at=float(row[18] or 0.0),
        )

    @staticmethod
    def _job_from_row(row) -> AutoMaintenanceJob:
        result = row[15]
        if isinstance(result, str):
            try:
                result = json.loads(result)
            except Exception:
                result = {}
        return AutoMaintenanceJob(
            id=int(row[0]),
            job_key=row[1] or "",
            job_type=row[2] or "",
            status=row[3] or "pending",
            pause_reason=row[4] or "",
            cycle_id=row[5] or "",
            pending_change_id=int(row[6]) if row[6] is not None else None,
            source_page_id=row[7] or "",
            input_fingerprint=row[8] or "",
            prompt_version=row[9] or "",
            prompt_hash=row[10] or "",
            attempts=int(row[11] or 0),
            available_at=float(row[12] or 0.0),
            claimed_at=row[13],
            claimed_by=row[14] or "",
            result_json=result if isinstance(result, dict) else {},
            last_error=row[16] or "",
            created_at=float(row[17] or 0.0),
            updated_at=float(row[18] or 0.0),
            finished_at=row[19],
        )

    @staticmethod
    def _cycle_from_row(row) -> WikiCycleRecord:
        report = row[12]
        if isinstance(report, str):
            try:
                report = json.loads(report)
            except Exception:
                report = {}
        return WikiCycleRecord(
            id=int(row[0]),
            cycle_id=row[1] or "",
            trigger=row[2] or "",
            actor=row[3] or "",
            status=row[4] or "running",
            started_at=float(row[5] or 0.0),
            finished_at=row[6],
            llm_calls=int(row[7] or 0),
            llm_tokens=int(row[8] or 0),
            budget_max_calls=int(row[9] or 0),
            budget_max_tokens=int(row[10] or 0),
            budget_exhausted=bool(row[11]),
            report=report if isinstance(report, dict) else {},
            error=row[13] or "",
        )

    @staticmethod
    def _topic_from_row(row) -> WikiTopic:
        aliases = row[4]
        if isinstance(aliases, str):
            try:
                aliases = json.loads(aliases)
            except Exception:
                aliases = []
        source_fingerprints = row[11]
        if isinstance(source_fingerprints, str):
            try:
                source_fingerprints = json.loads(source_fingerprints)
            except Exception:
                source_fingerprints = []
        return WikiTopic(
            id=int(row[0]),
            topic_key=row[1] or "",
            topic_type=row[2] or "",
            title=row[3] or "",
            normalized_title=row[5] or "",
            aliases=list(aliases or []),
            status=row[6] or "discovered",
            input_fingerprint=row[7] or "",
            prompt_version=row[8] or "",
            prompt_hash=row[9] or "",
            wiki_page_slug=row[10] or "",
            source_fingerprints=list(source_fingerprints or []),
            last_error=row[12] or "",
            created_at=float(row[13] or 0.0),
            updated_at=float(row[14] or 0.0),
        )

    _JOB_COLUMNS = (
        "id, job_key, job_type, status, pause_reason, cycle_id, pending_change_id, "
        "source_page_id, input_fingerprint, prompt_version, prompt_hash, attempts, "
        "available_at, claimed_at, claimed_by, result_json, last_error, created_at, "
        "updated_at, finished_at"
    )
    _CHANGE_COLUMNS = (
        "id, workspace_id, space_id, source_page_id, change_type, source_title, "
        "source_category, content_hash, fingerprint, dedupe_key, status, "
        "pause_reason, attempts, available_at, claimed_at, claimed_by, last_error, "
        "created_at, updated_at"
    )
    _CYCLE_COLUMNS = (
        "id, cycle_id, trigger, actor, status, started_at, finished_at, llm_calls, "
        "llm_tokens, budget_max_calls, budget_max_tokens, budget_exhausted, report, error"
    )
    _TOPIC_COLUMNS = (
        "id, topic_key, topic_type, title, aliases, normalized_title, status, "
        "input_fingerprint, prompt_version, prompt_hash, wiki_page_slug, "
        "source_fingerprints, last_error, created_at, updated_at"
    )

    def apply_source_snapshot(
        self, records: list[SourceRecord], changes: list[PendingChange]
    ) -> list[PendingChange]:
        now = time.time()
        accepted: list[PendingChange] = []
        with self._connect() as conn:
            for record in records:
                conn.execute(
                    """INSERT INTO wiki_source_pages
                       (page_id, workspace_id, space_id, space_slug, title, slug_id,
                        content_hash, source_updated_at, category, processed_hash,
                        processed_at, synced_at, created_at)
                       VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                       ON CONFLICT (page_id) DO UPDATE SET
                         workspace_id=EXCLUDED.workspace_id,
                         space_id=EXCLUDED.space_id,
                         space_slug=EXCLUDED.space_slug,
                         title=EXCLUDED.title,
                         slug_id=EXCLUDED.slug_id,
                         content_hash=EXCLUDED.content_hash,
                         source_updated_at=EXCLUDED.source_updated_at,
                         category=EXCLUDED.category,
                         synced_at=EXCLUDED.synced_at""",
                    (
                        record.page_id,
                        record.workspace_id,
                        record.space_id,
                        record.space_slug,
                        record.title,
                        record.slug_id,
                        record.content_hash,
                        record.source_updated_at,
                        record.category,
                        record.processed_hash,
                        record.processed_at,
                        record.synced_at,
                        record.created_at or now,
                    ),
                )
            for change in changes:
                created_at = change.created_at or now
                updated_at = change.updated_at or created_at
                row = conn.execute(
                    """INSERT INTO wiki_pending_changes
                        (workspace_id, space_id, source_page_id, change_type,
                         source_title, source_category, content_hash, fingerprint,
                         dedupe_key, status, pause_reason, attempts, available_at,
                         claimed_at, claimed_by, last_error, created_at, updated_at)
                        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                        ON CONFLICT DO NOTHING
                        RETURNING """ + self._CHANGE_COLUMNS,
                    (
                        change.workspace_id,
                        change.space_id,
                        change.source_page_id,
                        change.change_type,
                        change.source_title,
                        change.source_category,
                        change.content_hash,
                        change.fingerprint,
                        change.dedupe_key,
                        change.status,
                        change.pause_reason,
                        change.attempts,
                        change.available_at,
                        change.claimed_at,
                        change.claimed_by,
                        change.last_error,
                        created_at,
                        updated_at,
                    ),
                ).fetchone()
                if row is None:
                    row = conn.execute(
                        f"""SELECT {self._CHANGE_COLUMNS} FROM wiki_pending_changes
                            WHERE dedupe_key=%s
                              AND status IN ('pending','applying','failed','paused')
                            ORDER BY id DESC LIMIT 1""",
                        (change.dedupe_key,),
                    ).fetchone()
                if row is not None:
                    accepted.append(self._pending_from_row(row))
            conn.commit()
        return accepted

    def list_pending_changes(
        self,
        *,
        status: str | None = None,
        source_page_id: str | None = None,
        limit: int | None = None,
    ) -> list[PendingChange]:
        query = f"SELECT {self._CHANGE_COLUMNS} FROM wiki_pending_changes WHERE 1=1"
        params: list = []
        if status is not None:
            query += " AND status=%s"
            params.append(status)
        if source_page_id is not None:
            query += " AND source_page_id=%s"
            params.append(source_page_id)
        query += " ORDER BY id"
        with self._connect() as conn:
            rows = conn.execute(query, params).fetchall()
        items = [self._pending_from_row(row) for row in rows]
        if limit is not None:
            items = items[-limit:]
        return items

    def update_pending_change(
        self, change_id: int, **fields
    ) -> PendingChange | None:
        allowed = {
            "status",
            "pause_reason",
            "attempts",
            "available_at",
            "claimed_at",
            "claimed_by",
            "last_error",
            "fingerprint",
            "updated_at",
        }
        with self._connect() as conn:
            row = conn.execute(
                f"SELECT {self._CHANGE_COLUMNS} FROM wiki_pending_changes WHERE id=%s",
                (int(change_id),),
            ).fetchone()
            if row is None:
                return None
            current = self._pending_from_row(row)
            for key, value in fields.items():
                if key in allowed:
                    setattr(current, key, value)
            current.updated_at = fields.get("updated_at", time.time())
            updated = conn.execute(
                """UPDATE wiki_pending_changes SET
                   status=%s, pause_reason=%s, attempts=%s, available_at=%s,
                   claimed_at=%s, claimed_by=%s, last_error=%s, fingerprint=%s,
                   updated_at=%s
                   WHERE id=%s RETURNING """ + self._CHANGE_COLUMNS,
                (
                    current.status,
                    current.pause_reason,
                    current.attempts,
                    current.available_at,
                    current.claimed_at,
                    current.claimed_by,
                    current.last_error,
                    current.fingerprint,
                    current.updated_at,
                    current.id,
                ),
            ).fetchone()
            conn.commit()
            return self._pending_from_row(updated) if updated is not None else None

    def create_or_get_job(self, job: AutoMaintenanceJob) -> AutoMaintenanceJob:
        with self._connect() as conn:
            active = conn.execute(
                f"""SELECT {self._JOB_COLUMNS} FROM wiki_jobs
                    WHERE job_key=%s AND status IN ('pending','applying','failed','paused')
                    ORDER BY id DESC LIMIT 1""",
                (job.job_key,),
            ).fetchone()
            if active is not None:
                return self._job_from_row(active)
            now = time.time()
            created_at = job.created_at or now
            updated_at = job.updated_at or created_at
            available_at = job.available_at or created_at
            row = conn.execute(
                """INSERT INTO wiki_jobs
                   (job_key, job_type, status, pause_reason, cycle_id,
                    pending_change_id, source_page_id, input_fingerprint,
                    prompt_version, prompt_hash, attempts, available_at,
                    claimed_at, claimed_by, result_json, last_error, created_at,
                    updated_at, finished_at)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb,%s,%s,%s,%s)
                   ON CONFLICT DO NOTHING
                   RETURNING """ + self._JOB_COLUMNS,
                (
                    job.job_key,
                    job.job_type,
                    job.status,
                    job.pause_reason,
                    job.cycle_id,
                    job.pending_change_id,
                    job.source_page_id,
                    job.input_fingerprint,
                    job.prompt_version,
                    job.prompt_hash,
                    job.attempts,
                    available_at,
                    job.claimed_at,
                    job.claimed_by,
                    _json(job.result_json or {}),
                    job.last_error,
                    created_at,
                    updated_at,
                    job.finished_at,
                ),
            ).fetchone()
            if row is None:
                row = conn.execute(
                    f"""SELECT {self._JOB_COLUMNS} FROM wiki_jobs
                        WHERE job_key=%s AND status IN ('pending','applying','failed','paused')
                        ORDER BY id DESC LIMIT 1""",
                    (job.job_key,),
                ).fetchone()
            conn.commit()
            assert row is not None
            return self._job_from_row(row)

    def get_job(self, job_id: int) -> AutoMaintenanceJob | None:
        with self._connect() as conn:
            row = conn.execute(
                f"SELECT {self._JOB_COLUMNS} FROM wiki_jobs WHERE id=%s",
                (int(job_id),),
            ).fetchone()
        return self._job_from_row(row) if row is not None else None

    def find_active_job_by_key(self, job_key: str) -> AutoMaintenanceJob | None:
        with self._connect() as conn:
            row = conn.execute(
                f"""SELECT {self._JOB_COLUMNS} FROM wiki_jobs
                    WHERE job_key=%s AND status IN ('pending','applying','failed','paused')
                    ORDER BY id DESC LIMIT 1""",
                (job_key,),
            ).fetchone()
        return self._job_from_row(row) if row is not None else None

    def find_done_job(self, job_key: str) -> AutoMaintenanceJob | None:
        with self._connect() as conn:
            row = conn.execute(
                f"""SELECT {self._JOB_COLUMNS} FROM wiki_jobs
                    WHERE job_key=%s AND status='done'
                    ORDER BY finished_at DESC, id DESC LIMIT 1""",
                (job_key,),
            ).fetchone()
        return self._job_from_row(row) if row is not None else None

    def find_done_job_by_fingerprint(
        self, job_type: str, input_fingerprint: str
    ) -> AutoMaintenanceJob | None:
        with self._connect() as conn:
            row = conn.execute(
                f"""SELECT {self._JOB_COLUMNS} FROM wiki_jobs
                    WHERE job_type=%s AND input_fingerprint=%s AND status='done'
                    ORDER BY finished_at DESC, id DESC LIMIT 1""",
                (job_type, input_fingerprint),
            ).fetchone()
        return self._job_from_row(row) if row is not None else None

    def find_latest_done_job(
        self, job_type: str, input_fingerprint: str | None = None
    ) -> AutoMaintenanceJob | None:
        query = (
            f"SELECT {self._JOB_COLUMNS} FROM wiki_jobs "
            "WHERE job_type=%s AND status='done'"
        )
        params: list = [job_type]
        if input_fingerprint is not None:
            query += " AND input_fingerprint=%s"
            params.append(input_fingerprint)
        query += " ORDER BY finished_at DESC, id DESC LIMIT 1"
        with self._connect() as conn:
            row = conn.execute(query, params).fetchone()
        return self._job_from_row(row) if row is not None else None

    def list_jobs(
        self,
        *,
        status: str | None = None,
        job_type: str | None = None,
        limit: int | None = None,
    ) -> list[AutoMaintenanceJob]:
        query = f"SELECT {self._JOB_COLUMNS} FROM wiki_jobs WHERE 1=1"
        params: list = []
        if status is not None:
            query += " AND status=%s"
            params.append(status)
        if job_type is not None:
            query += " AND job_type=%s"
            params.append(job_type)
        query += " ORDER BY id"
        with self._connect() as conn:
            rows = conn.execute(query, params).fetchall()
        items = [self._job_from_row(row) for row in rows]
        if limit is not None:
            items = items[-limit:]
        return items

    def claim_jobs(
        self,
        *,
        now: float,
        limit: int,
        owner: str,
        max_attempts: int,
        cycle_id: str = "",
    ) -> list[AutoMaintenanceJob]:
        if limit <= 0:
            return []
        claimed: list[AutoMaintenanceJob] = []
        with self._connect() as conn:
            ids = [
                int(row[0])
                for row in conn.execute(
                    """SELECT id FROM wiki_jobs
                       WHERE (status='pending' OR (status='failed' AND attempts < %s))
                         AND attempts < %s AND available_at <= %s
                       ORDER BY id
                       FOR UPDATE SKIP LOCKED LIMIT %s""",
                    (max_attempts, max_attempts, now, limit),
                ).fetchall()
            ]
            for job_id in ids:
                row = conn.execute(
                    f"""UPDATE wiki_jobs SET
                        status='applying', attempts=attempts+1,
                        claimed_at=%s, claimed_by=%s,
                        cycle_id=CASE WHEN %s <> '' THEN %s ELSE cycle_id END,
                        updated_at=%s
                        WHERE id=%s RETURNING {self._JOB_COLUMNS}""",
                    (now, owner, cycle_id, cycle_id, now, job_id),
                ).fetchone()
                if row is not None:
                    claimed.append(self._job_from_row(row))
            conn.commit()
        return claimed

    def update_job(
        self,
        job: AutoMaintenanceJob,
        *,
        expected_claimed_at: float | None = None,
    ) -> AutoMaintenanceJob:
        query = f"""UPDATE wiki_jobs SET
            job_key=%s, job_type=%s, status=%s, pause_reason=%s, cycle_id=%s,
            pending_change_id=%s, source_page_id=%s, input_fingerprint=%s,
            prompt_version=%s, prompt_hash=%s, attempts=%s, available_at=%s,
            claimed_at=%s, claimed_by=%s, result_json=%s::jsonb, last_error=%s,
            updated_at=%s, finished_at=%s
            WHERE id=%s"""
        params = [
            job.job_key,
            job.job_type,
            job.status,
            job.pause_reason,
            job.cycle_id,
            job.pending_change_id,
            job.source_page_id,
            job.input_fingerprint,
            job.prompt_version,
            job.prompt_hash,
            job.attempts,
            job.available_at,
            job.claimed_at,
            job.claimed_by,
            _json(job.result_json or {}),
            job.last_error,
            job.updated_at or time.time(),
            job.finished_at,
            job.id,
        ]
        if expected_claimed_at is not None:
            query += " AND claimed_at=%s"
            params.append(expected_claimed_at)
        query += f" RETURNING {self._JOB_COLUMNS}"
        with self._connect() as conn:
            row = conn.execute(query, params).fetchone()
            conn.commit()
        if row is None:
            if expected_claimed_at is not None:
                raise StaleJobLeaseError(f"wiki job lease changed: {job.id}")
            raise WikiStoreError(f"wiki job not found: {job.id}")
        return self._job_from_row(row)

    def recover_stale_jobs(
        self,
        *,
        now: float,
        stale_seconds: int,
        max_attempts: int,
    ) -> list[AutoMaintenanceJob]:
        threshold = now - max(0, int(stale_seconds))
        recovered: list[AutoMaintenanceJob] = []
        with self._connect() as conn:
            rows = conn.execute(
                f"""SELECT {self._JOB_COLUMNS} FROM wiki_jobs
                    WHERE status='applying' AND COALESCE(updated_at, 0) < %s
                    ORDER BY id""",
                (threshold,),
            ).fetchall()
            for raw in rows:
                job = self._job_from_row(raw)
                next_status = "pending" if job.attempts < max_attempts else "failed"
                row = conn.execute(
                    f"""UPDATE wiki_jobs SET status=%s, pause_reason='',
                        available_at=%s,
                        last_error=CASE WHEN last_error='' THEN %s ELSE last_error END,
                        finished_at=CASE WHEN %s='failed' THEN %s ELSE finished_at END,
                        updated_at=%s
                        WHERE id=%s RETURNING {self._JOB_COLUMNS}""",
                    (
                        next_status,
                        now,
                        "stale job recovered after timeout",
                        next_status,
                        now,
                        now,
                        job.id,
                    ),
                ).fetchone()
                if row is not None:
                    recovered.append(self._job_from_row(row))
            conn.commit()
        return recovered

    def create_cycle(self, cycle: WikiCycleRecord) -> WikiCycleRecord:
        with self._connect() as conn:
            row = conn.execute(
                """INSERT INTO wiki_cycles
                   (cycle_id, trigger, actor, status, started_at, finished_at,
                    llm_calls, llm_tokens, budget_max_calls, budget_max_tokens,
                    budget_exhausted, report, error)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb,%s)
                   RETURNING id""",
                (
                    cycle.cycle_id,
                    cycle.trigger,
                    cycle.actor,
                    cycle.status,
                    cycle.started_at,
                    cycle.finished_at,
                    cycle.llm_calls,
                    cycle.llm_tokens,
                    cycle.budget_max_calls,
                    cycle.budget_max_tokens,
                    cycle.budget_exhausted,
                    _json(cycle.report or {}),
                    cycle.error,
                ),
            ).fetchone()
            conn.commit()
            return self.get_cycle(cycle.cycle_id) or WikiCycleRecord(
                id=int(row[0]) if row else 0, cycle_id=cycle.cycle_id
            )

    def update_cycle(self, cycle: WikiCycleRecord) -> WikiCycleRecord:
        with self._connect() as conn:
            row = conn.execute(
                """UPDATE wiki_cycles SET status=%s, actor=%s, finished_at=%s,
                   llm_calls=%s, llm_tokens=%s, budget_max_calls=%s,
                   budget_max_tokens=%s, budget_exhausted=%s, report=%s::jsonb,
                   error=%s WHERE cycle_id=%s RETURNING id""",
                (
                    cycle.status,
                    cycle.actor,
                    cycle.finished_at,
                    cycle.llm_calls,
                    cycle.llm_tokens,
                    cycle.budget_max_calls,
                    cycle.budget_max_tokens,
                    cycle.budget_exhausted,
                    _json(cycle.report or {}),
                    cycle.error,
                    cycle.cycle_id,
                ),
            ).fetchone()
            conn.commit()
            if row is None:
                raise WikiStoreError(f"wiki cycle not found: {cycle.cycle_id}")
            return self.get_cycle(cycle.cycle_id) or cycle

    def get_cycle(self, cycle_id: str) -> WikiCycleRecord | None:
        with self._connect() as conn:
            row = conn.execute(
                f"SELECT {self._CYCLE_COLUMNS} FROM wiki_cycles WHERE cycle_id=%s",
                (cycle_id,),
            ).fetchone()
        return self._cycle_from_row(row) if row is not None else None

    def list_cycles(self, limit: int = 20) -> list[WikiCycleRecord]:
        with self._connect() as conn:
            rows = conn.execute(
                f"""SELECT {self._CYCLE_COLUMNS} FROM wiki_cycles
                    ORDER BY started_at DESC, id DESC LIMIT %s""",
                (max(0, int(limit)),),
            ).fetchall()
        return [self._cycle_from_row(row) for row in rows]

    def earliest_cycle_started_at(self) -> float | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT MIN(started_at) FROM wiki_cycles"
            ).fetchone()
        if not row or row[0] is None:
            return None
        return float(row[0])

    def acquire_cycle_lock(self, owner: str, now: float | None = None) -> bool:
        with self._cycle_lock_guard:
            if self._cycle_lock_conn is not None:
                return False
            conn = None
            try:
                conn = self._connect()
                row = conn.execute(
                    "SELECT pg_try_advisory_lock(hashtext('llm_wiki_auto_maintenance'))"
                ).fetchone()
                locked = bool(row and row[0])
                if not locked:
                    conn.close()
                    return False
                self._cycle_lock_conn = conn
                self._cycle_lock_owner = owner
                return True
            except Exception:
                if conn is not None:
                    try:
                        conn.close()
                    except Exception:
                        pass
                raise

    def release_cycle_lock(self, owner: str) -> None:
        with self._cycle_lock_guard:
            if self._cycle_lock_owner != owner:
                return
            conn = self._cycle_lock_conn
            if conn is None:
                return
            try:
                conn.execute(
                    "SELECT pg_advisory_unlock(hashtext('llm_wiki_auto_maintenance'))"
                )
                conn.commit()
            except Exception:
                pass
            finally:
                try:
                    conn.close()
                except Exception:
                    pass
                self._cycle_lock_conn = None
                self._cycle_lock_owner = None

    def save_topic(self, topic: WikiTopic) -> WikiTopic:
        now = time.time()
        with self._connect() as conn:
            row = conn.execute(
                f"""INSERT INTO wiki_topics
                    (topic_key, topic_type, title, normalized_title, aliases, status,
                     input_fingerprint, prompt_version, prompt_hash,
                     source_fingerprints, wiki_page_slug, last_error,
                     created_at, updated_at)
                    VALUES (%s,%s,%s,%s,%s::jsonb,%s,%s,%s,%s,%s::jsonb,%s,%s,%s,%s)
                    ON CONFLICT (topic_key) DO UPDATE SET
                      topic_type=EXCLUDED.topic_type,
                      title=EXCLUDED.title,
                      normalized_title=EXCLUDED.normalized_title,
                      aliases=EXCLUDED.aliases,
                      status=EXCLUDED.status,
                      input_fingerprint=EXCLUDED.input_fingerprint,
                      prompt_version=EXCLUDED.prompt_version,
                      prompt_hash=EXCLUDED.prompt_hash,
                      source_fingerprints=EXCLUDED.source_fingerprints,
                      wiki_page_slug=EXCLUDED.wiki_page_slug,
                      last_error=EXCLUDED.last_error,
                      updated_at=EXCLUDED.updated_at
                    RETURNING {self._TOPIC_COLUMNS}""",
                (
                    topic.topic_key,
                    topic.topic_type,
                    topic.title,
                    topic.normalized_title,
                    _json(list(topic.aliases or [])),
                    topic.status,
                    topic.input_fingerprint,
                    topic.prompt_version,
                    topic.prompt_hash,
                    _json(list(topic.source_fingerprints or [])),
                    topic.wiki_page_slug,
                    topic.last_error,
                    topic.created_at or now,
                    topic.updated_at or now,
                ),
            ).fetchone()
            conn.commit()
            assert row is not None
            return self._topic_from_row(row)

    def get_topic(self, topic_key: str) -> WikiTopic | None:
        with self._connect() as conn:
            row = conn.execute(
                f"SELECT {self._TOPIC_COLUMNS} FROM wiki_topics WHERE topic_key=%s",
                (topic_key,),
            ).fetchone()
        return self._topic_from_row(row) if row is not None else None

    def list_topics(self, limit: int | None = None) -> list[WikiTopic]:
        query = f"SELECT {self._TOPIC_COLUMNS} FROM wiki_topics ORDER BY id"
        params: list = []
        if limit is not None:
            query = (
                f"SELECT * FROM (SELECT {self._TOPIC_COLUMNS} FROM wiki_topics "
                "ORDER BY id DESC LIMIT %s) AS recent ORDER BY id"
            )
            params.append(max(0, int(limit)))
        with self._connect() as conn:
            rows = conn.execute(query, params).fetchall()
        return [self._topic_from_row(row) for row in rows]

    def auto_maintenance_counts(self) -> dict:
        job_counts = {
            "pending": 0,
            "applying": 0,
            "failed": 0,
            "paused": 0,
            "done": 0,
        }
        paused_reasons: dict[str, int] = {}
        change_counts = {
            "pending": 0,
            "applying": 0,
            "failed": 0,
            "paused": 0,
            "done": 0,
        }
        with self._connect() as conn:
            for status, count in conn.execute(
                "SELECT status, count(*) FROM wiki_jobs GROUP BY status"
            ).fetchall():
                if status in job_counts:
                    job_counts[status] = int(count)
            for reason, count in conn.execute(
                """SELECT COALESCE(NULLIF(pause_reason, ''), 'unknown'), count(*)
                   FROM wiki_jobs WHERE status='paused' GROUP BY 1"""
            ).fetchall():
                paused_reasons[reason] = int(count)
            for status, count in conn.execute(
                "SELECT status, count(*) FROM wiki_pending_changes GROUP BY status"
            ).fetchall():
                if status in change_counts:
                    change_counts[status] = int(count)
            latest_row = conn.execute(
                f"""SELECT {self._CYCLE_COLUMNS} FROM wiki_cycles
                    ORDER BY started_at DESC, id DESC LIMIT 1"""
            ).fetchone()
            organizer_row = conn.execute(
                f"""SELECT {self._JOB_COLUMNS} FROM wiki_jobs
                    WHERE job_type='organizer' AND status='done'
                    ORDER BY id DESC LIMIT 1"""
            ).fetchone()
        latest = self._cycle_from_row(latest_row) if latest_row is not None else None
        organizer_suggestions: list[dict] = []
        if organizer_row is not None:
            job = self._job_from_row(organizer_row)
            suggestions = (job.result_json or {}).get("suggestions")
            if isinstance(suggestions, list):
                organizer_suggestions = copy.deepcopy(suggestions)
        return {
            "jobs": job_counts,
            "paused_reasons": paused_reasons,
            "changes": change_counts,
            "latest_cycle": latest,
            "organizer_suggestions": organizer_suggestions,
        }
