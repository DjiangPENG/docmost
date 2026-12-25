import json
from dataclasses import dataclass

import psycopg

from .models import PageDoc


def _content_to_text(row) -> str:
    text_content, content = row
    if text_content:
        return text_content
    if not content:
        return ""
    try:
        parsed = json.loads(content) if isinstance(content, str) else content
    except Exception:
        return str(content)
    parts: list[str] = []

    def walk(node):
        if isinstance(node, dict):
            if node.get("type") == "text" and isinstance(node.get("text"), str):
                parts.append(node["text"])
            for child in node.get("content") or []:
                walk(child)
        elif isinstance(node, list):
            for child in node:
                walk(child)

    walk(parsed)
    return "\n".join(parts)


@dataclass
class _FetchedPage:
    doc: PageDoc
    title: str
    space_slug: str
    parent_page_id: str


def _exclusion_candidates(
    exclude_wiki,
    exclude_wiki_root_title: str | None,
    exclude_wiki_space_slug: str | None,
) -> list[tuple[str, str]]:
    candidates: list[tuple[str, str]] = []
    if exclude_wiki_root_title is not None or exclude_wiki_space_slug is not None:
        candidates.append(
            (
                str(exclude_wiki_root_title or "").strip(),
                str(exclude_wiki_space_slug or "").strip(),
            )
        )
    if isinstance(exclude_wiki, dict):
        candidates.append(
            (
                str(
                    exclude_wiki.get("root_title")
                    or exclude_wiki.get("title")
                    or ""
                ).strip(),
                str(
                    exclude_wiki.get("space_slug") or exclude_wiki.get("space") or ""
                ).strip(),
            )
        )
    elif isinstance(exclude_wiki, (tuple, list)) and len(exclude_wiki) >= 2:
        first = str(exclude_wiki[0] or "").strip()
        second = str(exclude_wiki[1] or "").strip()
        candidates.append((first, second))
        if first and second:
            candidates.append((second, first))
    elif isinstance(exclude_wiki, str) and exclude_wiki.strip():
        candidates.append((exclude_wiki.strip(), ""))
    return [(title, space) for title, space in candidates if title]


def _select_exclusion(
    entries: list[_FetchedPage],
    exclude_wiki,
    exclude_wiki_root_title: str | None,
    exclude_wiki_space_slug: str | None,
) -> tuple[str, str]:
    candidates = _exclusion_candidates(
        exclude_wiki, exclude_wiki_root_title, exclude_wiki_space_slug
    )
    if not candidates:
        return "", ""
    for title, space_slug in candidates:
        if any(
            entry.title.strip() == title
            and (
                not space_slug
                or not entry.space_slug
                or entry.space_slug == space_slug
            )
            for entry in entries
        ):
            return title, space_slug
    return candidates[0]


def _exclude_wiki_entries(
    entries: list[_FetchedPage],
    root_title: str,
    space_slug: str,
) -> list[_FetchedPage]:
    title = (root_title or "").strip()
    if not title:
        return list(entries)
    root_ids = {
        entry.doc.id
        for entry in entries
        if entry.title.strip() == title
        and (
            not space_slug
            or not entry.space_slug
            or entry.space_slug == space_slug
        )
    }
    excluded = set(root_ids)
    changed = True
    while changed:
        changed = False
        for entry in entries:
            if (
                entry.parent_page_id
                and entry.parent_page_id in excluded
                and entry.doc.id not in excluded
            ):
                excluded.add(entry.doc.id)
                changed = True
    return [entry for entry in entries if entry.doc.id not in excluded]


def fetch_pages_from_db(
    database_url: str,
    exclude_wiki=None,
    *,
    exclude_wiki_root_title: str | None = None,
    exclude_wiki_space_slug: str | None = None,
) -> list[PageDoc]:
    with psycopg.connect(database_url) as conn:
        with conn.cursor() as cur:
            if (
                exclude_wiki is not None
                or exclude_wiki_root_title is not None
                or exclude_wiki_space_slug is not None
            ):
                cur.execute(
                    """
                    SELECT p.id::text, COALESCE(p.title, ''), p.text_content, p.content::text,
                           p.workspace_id::text, p.space_id::text, COALESCE(s.slug, ''),
                           p.slug_id, EXTRACT(EPOCH FROM p.updated_at),
                           p.parent_page_id::text
                    FROM pages p
                    LEFT JOIN spaces s ON s.id = p.space_id
                    WHERE p.deleted_at IS NULL AND COALESCE(p.is_base, false) = false
                    """
                )
            else:
                cur.execute(
                    """
                    SELECT p.id::text, COALESCE(p.title, ''), p.text_content, p.content::text,
                           p.workspace_id::text, p.space_id::text, COALESCE(s.slug, ''),
                           p.slug_id, EXTRACT(EPOCH FROM p.updated_at)
                    FROM pages p
                    LEFT JOIN spaces s ON s.id = p.space_id
                    WHERE p.deleted_at IS NULL AND COALESCE(p.is_base, false) = false
                    """
                )
            rows = cur.fetchall()
    entries: list[_FetchedPage] = []
    for row in rows:
        if len(row) >= 10:
            (
                page_id,
                title,
                text_content,
                content,
                workspace_id,
                space_id,
                space_slug,
                slug_id,
                updated_at,
                parent_page_id,
            ) = row[:10]
        else:
            (
                page_id,
                title,
                text_content,
                content,
                workspace_id,
                space_id,
                space_slug,
                slug_id,
                updated_at,
            ) = row[:9]
            parent_page_id = None
        text = _content_to_text((text_content, content))
        url = f"/s/{space_slug}/p/{slug_id}" if space_slug and slug_id else f"/p/{slug_id}"
        doc = PageDoc(
            id=page_id,
            title=title or "Untitled",
            content=text or "",
            workspace_id=workspace_id,
            space_id=space_id,
            url=url,
            updated_at=float(updated_at) if updated_at is not None else 0.0,
        )
        entries.append(
            _FetchedPage(
                doc=doc,
                title=title or "Untitled",
                space_slug=space_slug or "",
                parent_page_id=str(parent_page_id or ""),
            )
        )
    if exclude_wiki is not None or exclude_wiki_root_title is not None:
        root_title, target_space = _select_exclusion(
            entries,
            exclude_wiki,
            exclude_wiki_root_title,
            exclude_wiki_space_slug,
        )
        entries = _exclude_wiki_entries(entries, root_title, target_space)
    return [entry.doc for entry in entries]
