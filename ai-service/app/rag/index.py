import hashlib
import time
from typing import Callable

from .chunker import chunk_page
from .models import Chunk, IndexHealth, PageDoc
from .retriever import Retriever

CACHE_TTL_SECONDS = 120.0


def _content_hash(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


class DocumentIndex:
    """In-memory document index with incremental refresh and error reporting."""

    def __init__(self, cache_ttl: float = CACHE_TTL_SECONDS):
        self.cache_ttl = cache_ttl
        self._pages: dict[str, tuple[str, PageDoc]] = {}
        self._chunks_by_page: dict[str, list[Chunk]] = {}
        self._retriever = Retriever([])
        self._last_checked = 0.0
        self._health = IndexHealth()

    @property
    def health(self) -> IndexHealth:
        return self._health

    def rebuild(self, pages: list[PageDoc]) -> None:
        self._pages.clear()
        self._chunks_by_page.clear()
        for page in pages:
            self._upsert_page(page)
        self._rebuild_retriever()
        now = time.time()
        self._last_checked = now
        self._health = IndexHealth(
            ready=True,
            last_success_at=now,
            last_error=None,
            page_count=len(self._pages),
            chunk_count=len(self._retriever.chunks),
        )

    def _upsert_page(self, page: PageDoc) -> None:
        digest = _content_hash(page.content)
        existing = self._pages.get(page.id)
        if existing and existing[0] == digest and existing[1].updated_at == page.updated_at:
            return
        self._pages[page.id] = (digest, page)
        self._chunks_by_page[page.id] = chunk_page(page)

    def _rebuild_retriever(self) -> None:
        chunks: list[Chunk] = []
        for page_chunks in self._chunks_by_page.values():
            chunks.extend(page_chunks)
        self._retriever = Retriever(chunks)

    def upsert_page(self, page: PageDoc) -> None:
        self._upsert_page(page)
        self._rebuild_retriever()
        self._health.page_count = len(self._pages)
        self._health.chunk_count = len(self._retriever.chunks)

    def remove_page(self, page_id: str) -> None:
        if page_id in self._pages:
            self._pages.pop(page_id, None)
            self._chunks_by_page.pop(page_id, None)
            self._rebuild_retriever()
            self._health.page_count = len(self._pages)
            self._health.chunk_count = len(self._retriever.chunks)

    def refresh(
        self,
        fetch_pages: Callable[[], list[PageDoc]],
        now: float | None = None,
        force: bool = False,
    ) -> bool:
        current = time.time() if now is None else now
        if not force and current - self._last_checked < self.cache_ttl:
            return False
        try:
            pages = fetch_pages()
            current_ids = {p.id for p in pages}
            for page_id in list(self._pages):
                if page_id not in current_ids:
                    self.remove_page(page_id)
            for page in pages:
                self._upsert_page(page)
            self._rebuild_retriever()
            self._last_checked = current
            self._health = IndexHealth(
                ready=True,
                last_success_at=current,
                last_error=None,
                page_count=len(self._pages),
                chunk_count=len(self._retriever.chunks),
            )
            return True
        except Exception as exc:  # keep previous index on refresh failure
            self._health.last_error = str(exc)
            return False

    def search(
        self,
        query: str,
        top_k: int = 8,
        allowed_page_ids: set[str] | None = None,
        max_per_page: int = 3,
        native_search: Callable[[str], list[dict]] | None = None,
        related_provider: Callable[[str], list[dict]] | None = None,
    ):
        return self._retriever.search(
            query,
            top_k=top_k,
            allowed_page_ids=allowed_page_ids,
            max_per_page=max_per_page,
            native_search=native_search,
            related_provider=related_provider,
        )
