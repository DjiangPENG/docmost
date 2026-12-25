from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from typing import Any, Callable
from urllib.parse import unquote, urlparse

import psycopg

KINDS = ("hierarchy", "mention", "link_internal", "link_plain")
_RELATED_KIND_ORDER = {kind: index for index, kind in enumerate(KINDS)}
DEFAULT_RELATED_LIMIT = 5
CACHE_TTL_SECONDS = 120.0

_PAGE_PATH_RE = re.compile(r"/p/([^/?#]+)")


@dataclass(frozen=True)
class LinkPage:
    id: str
    title: str
    slug_id: str = ""
    parent_page_id: str | None = None
    space_id: str = ""
    space_slug: str = ""
    workspace_id: str = ""
    content: Any = None
    updated_at: float = 0.0

    @property
    def url(self) -> str:
        if self.space_slug and self.slug_id:
            return f"/s/{self.space_slug}/p/{self.slug_id}"
        if self.slug_id:
            return f"/p/{self.slug_id}"
        return ""


@dataclass(frozen=True)
class LinkEdge:
    source_page_id: str
    kind: str
    target_page_id: str = ""
    target_slug: str = ""
    raw: str = ""


@dataclass
class LinkHealth:
    pages: int = 0
    edges: int = 0
    by_kind: dict[str, int] = field(default_factory=lambda: {kind: 0 for kind in KINDS})
    dangling: int = 0
    zero_incoming: int = 0
    error: str | None = None
    updated_at: float = 0.0

    def as_dict(self) -> dict:
        return {
            "pages": self.pages,
            "edges": self.edges,
            "by_kind": dict(self.by_kind),
            "dangling": self.dangling,
            "zero_incoming": self.zero_incoming,
            "error": self.error,
            "updated_at": self.updated_at,
        }


def fetch_link_pages_from_db(database_url: str) -> list[LinkPage]:
    with psycopg.connect(database_url) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT p.id::text, COALESCE(p.title, ''), COALESCE(p.slug_id, ''),
                       p.parent_page_id::text, p.space_id::text, COALESCE(s.slug, ''),
                       p.workspace_id::text, p.content::text, EXTRACT(EPOCH FROM p.updated_at)
                FROM pages p
                LEFT JOIN spaces s ON s.id = p.space_id
                WHERE p.deleted_at IS NULL
                """
            )
            rows = cur.fetchall()
    pages = []
    for row in rows:
        (
            page_id,
            title,
            slug_id,
            parent_page_id,
            space_id,
            space_slug,
            workspace_id,
            content,
            updated_at,
        ) = row
        pages.append(
            LinkPage(
                id=page_id,
                title=title or "Untitled",
                slug_id=slug_id or "",
                parent_page_id=parent_page_id or None,
                space_id=space_id or "",
                space_slug=space_slug or "",
                workspace_id=workspace_id or "",
                content=content,
                updated_at=float(updated_at) if updated_at is not None else 0.0,
            )
        )
    return pages


def extract_slug_id(href: str) -> str:
    if not href:
        return ""
    parsed = urlparse(href)
    path = parsed.path if (parsed.scheme or parsed.netloc) else href.split("?", 1)[0].split("#", 1)[0]
    match = _PAGE_PATH_RE.search(path)
    if not match:
        return ""
    slug = unquote(match.group(1))
    parts = slug.split("-")
    return parts[-1] if len(parts) > 1 else slug


def _parse_content(content: Any) -> Any:
    if content is None:
        return None
    if isinstance(content, (dict, list)):
        return content
    if isinstance(content, (bytes, bytearray)):
        content = content.decode("utf-8", errors="replace")
    if isinstance(content, str):
        text = content.strip()
        if not text:
            return None
        return json.loads(text)
    raise ValueError(f"unsupported content type: {type(content).__name__}")


def _walk_edges(
    node: Any,
    source_id: str,
    workspace_id: str,
    pages_by_id: dict[str, LinkPage],
    slug_index: dict[tuple[str, str], str],
    edges: list[LinkEdge],
    dangling: set[str],
) -> None:
    if isinstance(node, list):
        for item in node:
            _walk_edges(item, source_id, workspace_id, pages_by_id, slug_index, edges, dangling)
        return
    if not isinstance(node, dict):
        return

    node_type = node.get("type")
    raw_attrs = node.get("attrs")
    attrs = raw_attrs if isinstance(raw_attrs, dict) else {}

    if node_type == "mention" and attrs.get("entityType") == "page":
        entity_id = attrs.get("entityId") or ""
        slug_id = attrs.get("slugId") or ""
        target = pages_by_id.get(entity_id) if entity_id else None
        if target is not None and target.workspace_id != workspace_id:
            target = None
        if target is None and slug_id:
            target_id = slug_index.get((workspace_id, slug_id))
            target = pages_by_id.get(target_id) if target_id else None
        if target is not None:
            if target.id != source_id:
                edges.append(
                    LinkEdge(
                        source_page_id=source_id,
                        kind="mention",
                        target_page_id=target.id,
                        target_slug=target.slug_id,
                        raw=entity_id or slug_id,
                    )
                )
        else:
            reference = slug_id or entity_id
            if reference:
                edges.append(
                    LinkEdge(
                        source_page_id=source_id,
                        kind="mention",
                        target_slug=reference,
                        raw=entity_id or slug_id,
                    )
                )
                dangling.add(f"mention:{reference}")

    if node_type == "text":
        for mark in node.get("marks") or []:
            if not isinstance(mark, dict) or mark.get("type") != "link":
                continue
            raw_mark_attrs = mark.get("attrs")
            mark_attrs = raw_mark_attrs if isinstance(raw_mark_attrs, dict) else {}
            href = mark_attrs.get("href") or ""
            if not isinstance(href, str) or not href.strip():
                continue
            href = href.strip()
            slug_id = extract_slug_id(href)
            if slug_id:
                target_id = slug_index.get((workspace_id, slug_id))
                target = pages_by_id.get(target_id) if target_id else None
                if target is not None:
                    if target.id != source_id:
                        edges.append(
                            LinkEdge(
                                source_page_id=source_id,
                                kind="link_internal",
                                target_page_id=target.id,
                                target_slug=target.slug_id,
                                raw=href,
                            )
                        )
                else:
                    edges.append(
                        LinkEdge(
                            source_page_id=source_id,
                            kind="link_internal",
                            target_slug=slug_id,
                            raw=href,
                        )
                    )
                    dangling.add(f"slug:{slug_id}")
            else:
                edges.append(LinkEdge(source_page_id=source_id, kind="link_plain", raw=href))

    for child in node.get("content") or []:
        _walk_edges(child, source_id, workspace_id, pages_by_id, slug_index, edges, dangling)


def parse_page_edges(
    page: LinkPage,
    pages_by_id: dict[str, LinkPage],
    slug_index: dict[tuple[str, str], str],
) -> tuple[list[LinkEdge], set[str]]:
    edges: list[LinkEdge] = []
    dangling: set[str] = set()
    parsed = _parse_content(page.content)
    if parsed is not None:
        _walk_edges(
            parsed,
            page.id,
            page.workspace_id,
            pages_by_id,
            slug_index,
            edges,
            dangling,
        )
    return edges, dangling


class LinkGraph:
    """In-memory read-only page link graph."""

    def __init__(self, cache_ttl: float = CACHE_TTL_SECONDS):
        self.cache_ttl = cache_ttl
        self._pages: dict[str, LinkPage] = {}
        self._outgoing: dict[str, list[LinkEdge]] = {}
        self._incoming: dict[str, list[LinkEdge]] = {}
        self._edges: list[LinkEdge] = []
        self.parse_errors: dict[str, str] = {}
        self._last_checked = 0.0
        self._health = LinkHealth()

    @property
    def health(self) -> LinkHealth:
        return self._health

    @property
    def edges(self) -> list[LinkEdge]:
        return list(self._edges)

    def health_dict(self) -> dict:
        return self._health.as_dict()

    def rebuild(self, pages: list[LinkPage], now: float | None = None) -> None:
        current = time.time() if now is None else now
        pages_by_id = {page.id: page for page in pages}
        slug_index = {
            (page.workspace_id, page.slug_id): page.id
            for page in pages
            if page.slug_id
        }
        edges: list[LinkEdge] = []
        dangling: set[str] = set()
        parse_errors: dict[str, str] = {}

        for page in pages:
            if page.parent_page_id:
                parent = pages_by_id.get(page.parent_page_id)
                if parent is None or parent.workspace_id != page.workspace_id:
                    dangling.add(f"page:{page.parent_page_id}")
                elif parent.id != page.id:
                    edges.append(
                        LinkEdge(
                            source_page_id=parent.id,
                            kind="hierarchy",
                            target_page_id=page.id,
                            target_slug=page.slug_id,
                            raw=page.parent_page_id,
                        )
                    )
            try:
                page_edges, page_dangling = parse_page_edges(page, pages_by_id, slug_index)
            except Exception as exc:
                parse_errors[page.id] = str(exc)
                continue
            edges.extend(page_edges)
            dangling.update(page_dangling)

        unique: dict[tuple[str, str, str, str, str], LinkEdge] = {}
        for edge in edges:
            key = (
                edge.source_page_id,
                edge.kind,
                edge.target_page_id,
                edge.target_slug,
                edge.raw,
            )
            if key not in unique:
                unique[key] = edge
        deduped = list(unique.values())

        outgoing = {page_id: [] for page_id in pages_by_id}
        incoming = {page_id: [] for page_id in pages_by_id}
        incoming_ids: set[str] = set()
        by_kind = {kind: 0 for kind in KINDS}
        for edge in deduped:
            by_kind[edge.kind] = by_kind.get(edge.kind, 0) + 1
            if edge.source_page_id in outgoing:
                outgoing[edge.source_page_id].append(edge)
            if edge.target_page_id and edge.target_page_id in incoming:
                incoming[edge.target_page_id].append(edge)
                incoming_ids.add(edge.target_page_id)

        self._pages = pages_by_id
        self._outgoing = outgoing
        self._incoming = incoming
        self._edges = deduped
        self.parse_errors = parse_errors
        self._last_checked = current
        self._health = LinkHealth(
            pages=len(pages_by_id),
            edges=len(deduped),
            by_kind=by_kind,
            dangling=len(dangling),
            zero_incoming=sum(1 for page_id in pages_by_id if page_id not in incoming_ids),
            error=None,
            updated_at=current,
        )

    def refresh(
        self,
        fetch_pages: Callable[[], list[LinkPage]],
        now: float | None = None,
        force: bool = False,
    ) -> bool:
        current = time.time() if now is None else now
        if not force and current - self._last_checked < self.cache_ttl:
            return False
        try:
            self.rebuild(fetch_pages(), now=current)
            return True
        except Exception as exc:
            self._health.error = str(exc)
            return False

    def related(
        self,
        page_id: str,
        allowed_page_ids: set[str] | None = None,
        limit: int = DEFAULT_RELATED_LIMIT,
    ) -> list[dict]:
        if limit <= 0:
            return []
        page = self._pages.get(page_id)
        if page is None:
            return []

        candidates: list[tuple[int, int, str, str, str, str]] = []
        for edge in self._incoming.get(page_id, []):
            related_id = edge.source_page_id
            related_page = self._pages.get(related_id)
            if related_page is None:
                continue
            candidates.append(
                (
                    0,
                    _RELATED_KIND_ORDER.get(edge.kind, len(KINDS)),
                    related_page.title.casefold(),
                    related_id,
                    edge.kind,
                    "incoming",
                )
            )
        for edge in self._outgoing.get(page_id, []):
            if not edge.target_page_id:
                continue
            related_id = edge.target_page_id
            related_page = self._pages.get(related_id)
            if related_page is None:
                continue
            candidates.append(
                (
                    1,
                    _RELATED_KIND_ORDER.get(edge.kind, len(KINDS)),
                    related_page.title.casefold(),
                    related_id,
                    edge.kind,
                    "outgoing",
                )
            )
        candidates.sort()

        related: list[dict] = []
        seen: set[str] = set()
        for _, _, _, related_id, kind, relation in candidates:
            if related_id in seen or related_id == page_id:
                continue
            related_page = self._pages.get(related_id)
            if related_page is None or related_page.workspace_id != page.workspace_id:
                continue
            if allowed_page_ids is not None and related_id not in allowed_page_ids:
                continue
            seen.add(related_id)
            related.append(
                {
                    "page_id": related_id,
                    "title": related_page.title,
                    "url": related_page.url,
                    "relation": relation,
                    "kind": kind,
                }
            )
            if len(related) >= limit:
                break
        return related
