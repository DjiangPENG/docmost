import hashlib
import json
import re
from dataclasses import dataclass
from typing import Any

import psycopg

from .canonical import CanonicalDecisions


def normalize_ws(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


@dataclass
class SourcePage:
    id: str
    title: str
    slug_id: str = ""
    space_id: str = ""
    space_slug: str = ""
    workspace_id: str = ""
    parent_page_id: str | None = None
    content: Any = None
    updated_at: float = 0.0

    @property
    def sections(self) -> dict[str, str]:
        return extract_sections(self.content)

    @property
    def text(self) -> str:
        return "\n".join(self.sections.values())


def _decision_tokens(decisions: CanonicalDecisions) -> dict[str, set[str]]:
    return {
        "canonical": {value.strip() for value in decisions.canonical if value.strip()},
        "archived": {value.strip() for value in decisions.archived if value.strip()},
        "pending_cleanup": {
            value.strip() for value in decisions.pending_cleanup if value.strip()
        },
    }


def classify_page(page: SourcePage, decisions: CanonicalDecisions) -> str:
    tokens = _decision_tokens(decisions)
    candidates = {page.id, page.slug_id} - {""}
    for category in ("canonical", "archived", "pending_cleanup"):
        if candidates & tokens[category]:
            return category
    return "uncategorized"


def content_fingerprint(page: SourcePage) -> str:
    payload = f"{page.title}\n{page.text}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _node_text(node: Any) -> str:
    if node is None:
        return ""
    if isinstance(node, str):
        return node
    if isinstance(node, list):
        return "".join(_node_text(child) for child in node)
    if not isinstance(node, dict):
        return ""
    node_type = node.get("type")
    if node_type == "text":
        return str(node.get("text") or "")
    if node_type == "mention":
        attrs = node.get("attrs") or {}
        return str(attrs.get("label") or attrs.get("text") or "")
    if node_type == "hardBreak":
        return "\n"
    content = node.get("content")
    if node_type in ("paragraph", "heading", "codeBlock"):
        return _node_text(content)
    return _node_text(content)


def _parse_content(content: Any) -> Any:
    if content is None:
        return None
    if isinstance(content, dict):
        return content
    if isinstance(content, (bytes, bytearray)):
        content = content.decode("utf-8", errors="replace")
    if isinstance(content, str):
        stripped = content.strip()
        if not stripped:
            return None
        try:
            return json.loads(stripped)
        except Exception:
            return stripped
    if isinstance(content, list):
        return {"type": "doc", "content": content}
    return str(content)


def extract_sections(content: Any) -> dict[str, str]:
    parsed = _parse_content(content)
    if isinstance(parsed, str):
        return {"概述": parsed.strip()} if parsed.strip() else {"概述": ""}
    if not isinstance(parsed, dict):
        return {"概述": ""}

    nodes = parsed.get("content")
    if not isinstance(nodes, list):
        if parsed.get("type") == "doc":
            return {"概述": ""}
        nodes = [parsed]

    from collections import OrderedDict

    ordered: "OrderedDict[str, list[str]]" = OrderedDict()
    ordered["概述"] = []
    current = "概述"
    current_is_heading = False

    def append_ordered(text: str) -> None:
        if not text:
            return
        bucket = ordered.setdefault(current, [])
        if current_is_heading:
            bucket.append(text)
        elif bucket and not bucket[-1].endswith("\n"):
            bucket.append("\n")
            bucket.append(text)
        else:
            bucket.append(text)

    for node in nodes:
        if not isinstance(node, dict):
            continue
        if node.get("type") == "heading":
            heading_text = normalize_ws(_node_text(node))
            current = heading_text or "未命名小节"
            ordered.setdefault(current, [])
            current_is_heading = True
            continue
        text = _node_text(node).strip()
        if text:
            append_ordered(text)
            current_is_heading = False

    result = {name: "".join(parts).strip() for name, parts in ordered.items()}
    if not result.get("概述") and len(result) > 1:
        result.pop("概述")
    return result


def exclude_wiki_subtree(
    pages: list[SourcePage],
    root_title: str,
    space_slug: str = "",
) -> list[SourcePage]:
    title = (root_title or "").strip()
    if not title:
        return list(pages)
    root_ids = {
        page.id
        for page in pages
        if (page.title or "").strip() == title
        and (not space_slug or not page.space_slug or page.space_slug == space_slug)
    }
    excluded = set(root_ids)
    changed = True
    while changed:
        changed = False
        for page in pages:
            if page.parent_page_id and page.parent_page_id in excluded and page.id not in excluded:
                excluded.add(page.id)
                changed = True
    return [page for page in pages if page.id not in excluded]


def source_in_target_space(page: SourcePage, space_slug: str) -> bool:
    if not space_slug:
        return True
    return not page.space_slug or page.space_slug == space_slug


def fetch_source_pages_from_db(database_url: str) -> list[SourcePage]:
    with psycopg.connect(database_url) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT p.id::text, COALESCE(p.title, ''), COALESCE(p.slug_id, ''),
                       COALESCE(p.parent_page_id::text, ''), p.space_id::text,
                       COALESCE(s.slug, ''), p.workspace_id::text,
                       p.content::text, EXTRACT(EPOCH FROM p.updated_at)
                FROM pages p
                LEFT JOIN spaces s ON s.id = p.space_id
                WHERE p.deleted_at IS NULL AND COALESCE(p.is_base, false) = false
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
            SourcePage(
                id=page_id,
                title=title or "Untitled",
                slug_id=slug_id or "",
                parent_page_id=parent_page_id or None,
                space_id=space_id or "",
                space_slug=space_slug or "",
                workspace_id=workspace_id or "",
                content=_parse_content(content),
                updated_at=float(updated_at) if updated_at is not None else 0.0,
            )
        )
    return pages
