import json
import re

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


def fetch_pages_from_db(database_url: str) -> list[PageDoc]:
    with psycopg.connect(database_url) as conn:
        with conn.cursor() as cur:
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
    pages = []
    for row in rows:
        page_id, title, text_content, content, workspace_id, space_id, space_slug, slug_id, updated_at = row
        text = _content_to_text((text_content, content))
        url = f"/s/{space_slug}/p/{slug_id}" if space_slug and slug_id else f"/p/{slug_id}"
        pages.append(
            PageDoc(
                id=page_id,
                title=title or "Untitled",
                content=text or "",
                workspace_id=workspace_id,
                space_id=space_id,
                url=url,
                updated_at=float(updated_at) if updated_at is not None else 0.0,
            )
        )
    return pages
