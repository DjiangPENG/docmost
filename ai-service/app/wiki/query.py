from __future__ import annotations

import time
from dataclasses import replace
from typing import Callable

from ..config import Settings
from ..rag.index import CACHE_TTL_SECONDS, DocumentIndex
from ..rag.models import IndexHealth, PageDoc, SearchHit
from .errors import sanitize_error_text
from .render import draft_to_markdown
from .store import WikiPage

QUERY_MODES = ("off", "prefer", "wiki_only", "fallback")


def normalize_query_mode(raw: object) -> str:
    value = str(raw or "").strip().lower()
    return value if value in QUERY_MODES else "off"


def effective_query_mode(settings: Settings) -> str:
    if not settings.llm_wiki_enabled:
        return "off"
    return normalize_query_mode(settings.llm_wiki_query_mode)


def settings_secrets(settings: Settings) -> tuple[str, ...]:
    values = (
        settings.docmost_wiki_password,
        settings.llm_api_key,
        settings.app_secret,
        settings.editing_proxy_token,
        settings.docmost_wiki_email,
    )
    return tuple(value for value in values if value)


def wiki_page_content(page: WikiPage) -> str:
    text = draft_to_markdown(page).strip()
    title = (page.title or "").strip()
    if title:
        heading = f"# {title}"
        if text == heading:
            return ""
        if text.startswith(heading + "\n"):
            text = text[len(heading) :].lstrip("\n")
    return text


def wiki_page_to_page_doc(page: WikiPage, space_slug: str = "general") -> PageDoc:
    slug = page.docmost_slug_id or page.docmost_page_id or page.slug
    if slug and space_slug:
        url = f"/s/{space_slug}/p/{slug}"
    elif slug:
        url = f"/p/{slug}"
    else:
        url = ""
    updated_at = (
        page.published_at if page.published_at is not None else page.updated_at
    )
    return PageDoc(
        id=page.docmost_page_id or page.id,
        title=page.title or "Untitled",
        content=wiki_page_content(page),
        workspace_id="",
        space_id=page.docmost_space_id or "",
        url=url,
        updated_at=float(updated_at or 0.0),
    )


class WikiIndex:
    """Independent BM25 index over published Wiki pages only."""

    def __init__(
        self,
        fetch_published: Callable[[], list[WikiPage]] | None = None,
        *,
        cache_ttl: float = CACHE_TTL_SECONDS,
        space_slug: str = "general",
        secrets: tuple[str, ...] | list[str] = (),
    ):
        self.fetch_published = fetch_published
        self.cache_ttl = cache_ttl
        self.space_slug = space_slug
        self._secrets = tuple(secret for secret in secrets if secret)
        self._doc_index = DocumentIndex(cache_ttl=cache_ttl)
        self._meta_by_page_id: dict[str, WikiPage] = {}
        self._last_checked = 0.0
        self._health = IndexHealth()

    @property
    def health(self) -> IndexHealth:
        return self._health

    def health_dict(self) -> dict:
        return {
            "ready": bool(self._health.ready),
            "pages": int(self._health.page_count),
            "chunks": int(self._health.chunk_count),
            "error": self._health.last_error or "",
        }

    def status(self) -> dict:
        return self.health_dict()

    def _safe_error(self, exc: object) -> str:
        return sanitize_error_text(exc, self._secrets)

    def record_error(self, exc: object) -> None:
        self._health.ready = False
        self._health.last_error = self._safe_error(exc)

    def _sync_counts(self) -> None:
        self._health.page_count = self._doc_index.health.page_count
        self._health.chunk_count = self._doc_index.health.chunk_count

    def refresh(
        self,
        fetch_published: Callable[[], list[WikiPage]] | None = None,
        now: float | None = None,
        force: bool = False,
    ) -> bool:
        current = time.time() if now is None else now
        if (
            not force
            and self._last_checked
            and current - self._last_checked < self.cache_ttl
        ):
            return False
        fetcher = fetch_published or self.fetch_published
        try:
            pages = fetcher() if fetcher is not None else []
            published = [
                page
                for page in (pages or [])
                if getattr(page, "status", "") == "published"
            ]
            docs: list[PageDoc] = []
            meta: dict[str, WikiPage] = {}
            for page in published:
                doc = wiki_page_to_page_doc(page, self.space_slug)
                docs.append(doc)
                meta[doc.id] = page
            ok = self._doc_index.refresh(lambda: docs, now=current, force=True)
            if not ok:
                raise RuntimeError(
                    self._doc_index.health.last_error or "wiki index refresh failed"
                )
            self._meta_by_page_id = meta
            self._last_checked = current
            self._health = IndexHealth(
                ready=True,
                last_success_at=current,
                last_error=None,
                page_count=self._doc_index.health.page_count,
                chunk_count=self._doc_index.health.chunk_count,
            )
            return True
        except Exception as exc:
            self.record_error(exc)
            self._sync_counts()
            return False

    def search(
        self,
        query: str,
        top_k: int = 8,
        allowed_page_ids: set[str] | None = None,
        max_per_page: int = 3,
        related_provider: Callable[[str], list[dict]] | None = None,
    ) -> list[SearchHit]:
        if top_k <= 0 or not self._meta_by_page_id:
            return []
        try:
            hits = self._doc_index.search(
                query,
                top_k=top_k,
                allowed_page_ids=allowed_page_ids,
                max_per_page=max_per_page,
                related_provider=related_provider,
            )
        except Exception as exc:
            self.record_error(exc)
            return []
        results: list[SearchHit] = []
        for hit in hits:
            page = self._meta_by_page_id.get(hit.page_id)
            results.append(
                replace(
                    hit,
                    source="wiki",
                    page_type=page.page_type if page is not None else "",
                    wiki_page_id=page.id if page is not None else "",
                )
            )
        return results


class WikiQueryService:
    """Route retrieval between the source index and the published Wiki index."""

    def __init__(
        self,
        settings: Settings,
        source_index: DocumentIndex,
        wiki_index: WikiIndex | None = None,
    ):
        self.settings = settings
        self.source_index = source_index
        self.wiki_index = wiki_index
        self.configured_mode = normalize_query_mode(settings.llm_wiki_query_mode)
        self.mode = effective_query_mode(settings)

    @property
    def effective_mode(self) -> str:
        return self.mode

    @property
    def experimental(self) -> bool:
        return self.mode == "wiki_only"

    @property
    def source_excludes_wiki(self) -> bool:
        return self.mode != "off"

    def refresh_index(self, force: bool = False, now: float | None = None) -> bool:
        if self.mode == "off" or self.wiki_index is None:
            return False
        try:
            return self.wiki_index.refresh(force=force, now=now)
        except Exception as exc:
            self.wiki_index.record_error(exc)
            return False

    def status(self) -> dict:
        if self.wiki_index is not None:
            index = self.wiki_index.health_dict()
        else:
            index = {"ready": False, "pages": 0, "chunks": 0, "error": ""}
        return {
            "configured_mode": self.configured_mode,
            "effective_mode": self.mode,
            "experimental": self.experimental,
            "source_excludes_wiki": self.source_excludes_wiki,
            "index": index,
        }

    def health(self) -> dict:
        return self.status()

    def _search_source(
        self,
        query: str,
        top_k: int,
        allowed_page_ids: set[str] | None,
        max_per_page: int,
        native_search: Callable[[str], list[dict]] | None,
        related_provider: Callable[[str], list[dict]] | None,
    ) -> list[SearchHit]:
        return self.source_index.search(
            query,
            top_k=top_k,
            allowed_page_ids=allowed_page_ids,
            max_per_page=max_per_page,
            native_search=native_search,
            related_provider=related_provider,
        )

    def _search_wiki(
        self,
        query: str,
        top_k: int,
        allowed_page_ids: set[str] | None,
        max_per_page: int,
        related_provider: Callable[[str], list[dict]] | None,
    ) -> list[SearchHit]:
        if self.wiki_index is None:
            return []
        try:
            return self.wiki_index.search(
                query,
                top_k=top_k,
                allowed_page_ids=allowed_page_ids,
                max_per_page=max_per_page,
                related_provider=related_provider,
            )
        except Exception as exc:
            self.wiki_index.record_error(exc)
            return []

    def search(
        self,
        query: str,
        top_k: int = 8,
        allowed_page_ids: set[str] | None = None,
        max_per_page: int = 3,
        native_search: Callable[[str], list[dict]] | None = None,
        related_provider: Callable[[str], list[dict]] | None = None,
    ) -> list[SearchHit]:
        if self.mode == "off":
            return self._search_source(
                query,
                top_k,
                allowed_page_ids,
                max_per_page,
                native_search,
                related_provider,
            )
        if top_k <= 0:
            return []
        if self.mode == "wiki_only":
            return self._search_wiki(
                query,
                top_k,
                allowed_page_ids,
                max_per_page,
                related_provider,
            )
        if self.mode == "fallback":
            wiki_hits = self._search_wiki(
                query,
                top_k,
                allowed_page_ids,
                max_per_page,
                related_provider,
            )
            if wiki_hits:
                return wiki_hits[:top_k]
            return self._search_source(
                query,
                top_k,
                allowed_page_ids,
                max_per_page,
                native_search,
                related_provider,
            )

        wiki_candidates = self._search_wiki(
            query,
            top_k,
            allowed_page_ids,
            max_per_page,
            related_provider,
        )
        source_candidates = self._search_source(
            query,
            top_k,
            allowed_page_ids,
            max_per_page,
            native_search,
            related_provider,
        )
        if not source_candidates:
            return wiki_candidates[:top_k]
        if not wiki_candidates:
            return source_candidates[:top_k]
        wiki_limit = max(1, top_k // 2)
        wiki_part = wiki_candidates[:wiki_limit]
        source_part = source_candidates[: top_k - len(wiki_part)]
        if len(wiki_part) + len(source_part) < top_k:
            extra_needed = top_k - len(wiki_part) - len(source_part)
            extra_wiki = wiki_candidates[len(wiki_part) : len(wiki_part) + extra_needed]
            wiki_part.extend(extra_wiki)
            extra_needed = top_k - len(wiki_part) - len(source_part)
            if extra_needed > 0:
                extra_source = source_candidates[
                    len(source_part) : len(source_part) + extra_needed
                ]
                source_part.extend(extra_source)
        return (wiki_part + source_part)[:top_k]
