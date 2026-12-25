from __future__ import annotations

import copy
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ...config import Settings
from ...rag.index import DocumentIndex
from ...rag.models import PageDoc
from ..query import WikiIndex, settings_secrets, wiki_page_content, wiki_page_to_page_doc
from ..sources import (
    SourcePage,
    content_fingerprint,
    exclude_wiki_subtree,
    fetch_source_pages_from_db,
)
from ..store import (
    DraftCitation,
    DraftItem,
    DraftLink,
    MemoryWikiStore,
    WikiPage,
)
from .dataset import canonical_json, load_json, sha256_json, sha256_text
from .errors import EvaluationError
from .schemas import SCHEMA_VERSION


@dataclass
class EvaluationSnapshots:
    settings: Settings
    source_raw: list[SourcePage]
    source_filtered: list[SourcePage]
    source_docs: list[PageDoc]
    source_index: DocumentIndex
    wiki_pages: list[WikiPage]
    published_wiki_pages: list[WikiPage]
    wiki_store: MemoryWikiStore
    wiki_index: WikiIndex
    source_meta: dict
    wiki_meta: dict


def _as_float(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def source_page_from_dict(data: dict) -> SourcePage:
    return SourcePage(
        id=str(data.get("id") or ""),
        title=str(data.get("title") or ""),
        slug_id=str(data.get("slug_id") or ""),
        space_id=str(data.get("space_id") or ""),
        space_slug=str(data.get("space_slug") or ""),
        workspace_id=str(data.get("workspace_id") or ""),
        parent_page_id=(
            str(data.get("parent_page_id"))
            if data.get("parent_page_id") not in (None, "")
            else None
        ),
        content=data.get("content"),
        updated_at=_as_float(data.get("updated_at"), 0.0),
    )


def wiki_page_from_dict(data: dict) -> WikiPage:
    items = [
        DraftItem(
            id=str(item.get("id") or f"item-{idx + 1}"),
            section=str(item.get("section") or ""),
            text=str(item.get("text") or ""),
            side=str(item.get("side") or ""),
            conflict_group=str(item.get("conflict_group") or ""),
        )
        for idx, item in enumerate(data.get("items") or [])
        if isinstance(item, dict)
    ]
    citations = [
        DraftCitation(
            item_id=str(citation.get("item_id") or ""),
            source_page_id=str(citation.get("source_page_id") or ""),
            section=str(citation.get("section") or ""),
            quote=str(citation.get("quote") or ""),
            id=str(citation.get("id") or f"cite-{idx + 1}"),
            verified=bool(citation.get("verified", False)),
            error=citation.get("error"),
        )
        for idx, citation in enumerate(data.get("citations") or [])
        if isinstance(citation, dict)
    ]
    links = [
        DraftLink(
            kind=str(link.get("kind") or "wiki"),
            target_page_id=str(link.get("target_page_id") or ""),
            target_slug=str(link.get("target_slug") or ""),
            label=str(link.get("label") or ""),
            id=str(link.get("id") or f"link-{idx + 1}"),
            resolved=bool(link.get("resolved", False)),
            error=link.get("error"),
        )
        for idx, link in enumerate(data.get("links") or [])
        if isinstance(link, dict)
    ]
    published_at = data.get("published_at")
    approved_at = data.get("approved_at")
    updated_at = _as_float(data.get("updated_at"), 0.0)
    created_at = _as_float(data.get("created_at"), updated_at)
    return WikiPage(
        id=str(data.get("id") or data.get("slug") or ""),
        page_type=str(data.get("page_type") or "source_summary"),
        slug=str(data.get("slug") or data.get("id") or ""),
        title=str(data.get("title") or "Untitled"),
        status=str(data.get("status") or "draft"),
        summary=str(data.get("summary") or ""),
        items=items,
        citations=citations,
        links=links,
        meta=copy.deepcopy(data.get("meta") or {}),
        source_page_ids=[str(item) for item in (data.get("source_page_ids") or [])],
        prompt_version=str(data.get("prompt_version") or ""),
        revision=int(data.get("revision") or 1),
        human_edited=bool(data.get("human_edited", False)),
        human_conflict=bool(data.get("human_conflict", False)),
        docmost_page_id=str(data.get("docmost_page_id") or ""),
        docmost_slug_id=str(data.get("docmost_slug_id") or ""),
        docmost_space_id=str(data.get("docmost_space_id") or ""),
        published_content_hash=str(data.get("published_content_hash") or ""),
        published_at=_as_float(published_at, 0.0) if published_at is not None else None,
        approved_at=_as_float(approved_at, 0.0) if approved_at is not None else None,
        created_at=created_at,
        updated_at=updated_at,
    )


def parse_source_pages(payload: Any) -> list[SourcePage]:
    if isinstance(payload, dict):
        raw = payload.get("source_pages")
        if not isinstance(raw, list):
            raise EvaluationError("source snapshot needs a source_pages list")
    elif isinstance(payload, list):
        raw = payload
    else:
        raise EvaluationError("source snapshot must be an object or list")
    pages = [source_page_from_dict(item) for item in raw if isinstance(item, dict)]
    if len(pages) != len(raw):
        raise EvaluationError("source snapshot contains non-object page entries")
    return pages


def parse_wiki_pages(payload: Any) -> list[WikiPage]:
    if isinstance(payload, dict):
        raw = payload.get("wiki_pages")
        if raw is None:
            raise EvaluationError("wiki snapshot needs a wiki_pages list")
    elif isinstance(payload, list):
        raw = payload
    else:
        raise EvaluationError("wiki snapshot must be an object or list")
    if not isinstance(raw, list):
        raise EvaluationError("wiki_pages must be a list")
    pages = [wiki_page_from_dict(item) for item in raw if isinstance(item, dict)]
    if len(pages) != len(raw):
        raise EvaluationError("wiki snapshot contains non-object page entries")
    return pages


def load_corpus_file(path: str | Path) -> tuple[list[SourcePage], list[WikiPage]]:
    payload = _read_json_file(path)
    sources = parse_source_pages(payload)
    wikis = parse_wiki_pages(payload)
    return sources, wikis


def load_source_snapshot_file(path: str | Path) -> list[SourcePage]:
    return parse_source_pages(_read_json_file(path))


def load_wiki_snapshot_file(path: str | Path) -> list[WikiPage]:
    return parse_wiki_pages(_read_json_file(path))


def _read_json_file(path: str | Path) -> Any:
    try:
        return load_json(path)
    except Exception as exc:
        raise EvaluationError(f"failed to load snapshot: {exc}") from exc


def load_real_source_pages_from_db(database_url: str) -> list[SourcePage]:
    return fetch_source_pages_from_db(database_url)


def load_real_wiki_pages_from_db(database_url: str) -> list[WikiPage]:
    from ..store import PostgresWikiStore

    store = PostgresWikiStore(database_url)
    return store.list_pages(status="published")


def source_page_to_page_doc(page: SourcePage) -> PageDoc:
    slug = page.slug_id or page.id
    if page.space_slug and slug:
        url = f"/s/{page.space_slug}/p/{slug}"
    elif slug:
        url = f"/p/{slug}"
    else:
        url = ""
    content = page.text or ""
    return PageDoc(
        id=page.id,
        title=page.title or "Untitled",
        content=content,
        workspace_id=page.workspace_id,
        space_id=page.space_id,
        url=url,
        updated_at=float(page.updated_at or 0.0),
    )


def seed_memory_wiki_store(pages: list[WikiPage]) -> MemoryWikiStore:
    store = MemoryWikiStore()
    for page in pages:
        original = copy.deepcopy(page)
        draft = store.create_draft(copy.deepcopy(original))
        original.id = draft.id
        if not original.updated_at:
            original.updated_at = draft.updated_at
        store.restore_page(original)
    return store


def source_snapshot_hash(pages: list[SourcePage]) -> str:
    rows = [
        {
            "id": page.id,
            "updated_at": float(page.updated_at or 0.0),
            "fingerprint": content_fingerprint(page),
        }
        for page in sorted(pages, key=lambda item: item.id)
    ]
    return sha256_json(rows)


def wiki_snapshot_hash(pages: list[WikiPage], space_slug: str = "general") -> str:
    rows = []
    for page in sorted(pages, key=lambda item: item.id):
        rows.append(
            {
                "wiki_page_id": page.id,
                "docmost_page_id": page.docmost_page_id,
                "published_at": float(page.published_at or 0.0),
                "content_sha256": sha256_text(wiki_page_content(page)),
            }
        )
    return sha256_json(rows)


def build_evaluation_snapshots(
    settings: Settings,
    source_pages: list[SourcePage],
    wiki_pages: list[WikiPage],
    *,
    now: float | None = None,
) -> EvaluationSnapshots:
    raw_sources = sorted(source_pages, key=lambda item: item.id)
    filtered_sources = sorted(
        exclude_wiki_subtree(
            raw_sources,
            root_title=settings.llm_wiki_root_title,
            space_slug=settings.llm_wiki_space,
        ),
        key=lambda item: item.id,
    )
    source_docs = [source_page_to_page_doc(page) for page in filtered_sources]
    source_index = DocumentIndex()
    source_index.rebuild(source_docs)

    all_wikis = sorted(wiki_pages, key=lambda item: item.id)
    published = [
        page for page in all_wikis if getattr(page, "status", "") == "published"
    ]
    store = seed_memory_wiki_store(all_wikis)
    wiki_index = WikiIndex(
        fetch_published=lambda all_pages=all_wikis: list(all_pages),
        space_slug=settings.llm_wiki_space,
        secrets=settings_secrets(settings),
    )
    current = time.time() if now is None else now
    if not wiki_index.refresh(force=True, now=current):
        raise EvaluationError(
            wiki_index.health.last_error or "failed to build evaluation wiki index"
        )

    source_meta = {
        "raw_pages": len(raw_sources),
        "filtered_pages": len(filtered_sources),
        "excluded_pages": len(raw_sources) - len(filtered_sources),
        "chunks": int(source_index.health.chunk_count),
        "sha256": source_snapshot_hash(filtered_sources),
        "raw_sha256": source_snapshot_hash(raw_sources),
        "excludes_wiki_subtree": True,
        "wiki_root_title": settings.llm_wiki_root_title,
        "space_slug": settings.llm_wiki_space,
    }
    wiki_meta = {
        "raw_pages": len(all_wikis),
        "published_pages": len(published),
        "excluded_unpublished": len(all_wikis) - len(published),
        "chunks": int(wiki_index.health.chunk_count),
        "sha256": wiki_snapshot_hash(published, settings.llm_wiki_space),
        "drafts_excluded_from_index": True,
    }
    return EvaluationSnapshots(
        settings=settings,
        source_raw=raw_sources,
        source_filtered=filtered_sources,
        source_docs=source_docs,
        source_index=source_index,
        wiki_pages=all_wikis,
        published_wiki_pages=published,
        wiki_store=store,
        wiki_index=wiki_index,
        source_meta=source_meta,
        wiki_meta=wiki_meta,
    )


__all__ = [
    "EvaluationSnapshots",
    "SCHEMA_VERSION",
    "build_evaluation_snapshots",
    "canonical_json",
    "load_corpus_file",
    "load_real_source_pages_from_db",
    "load_real_wiki_pages_from_db",
    "load_source_snapshot_file",
    "load_wiki_snapshot_file",
    "parse_source_pages",
    "parse_wiki_pages",
    "seed_memory_wiki_store",
    "source_page_from_dict",
    "source_page_to_page_doc",
    "source_snapshot_hash",
    "wiki_page_from_dict",
    "wiki_snapshot_hash",
]
