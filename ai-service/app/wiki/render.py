import hashlib
import json
from typing import Any

from .errors import PublishError
from .sources import SourcePage
from .store import WikiPage


def _text_node(text: str) -> dict:
    return {"type": "text", "text": text}


def _paragraph(content: list[dict] | str) -> dict:
    if isinstance(content, str):
        content = [_text_node(content)] if content else []
    return {"type": "paragraph", "content": content}


def _heading(level: int, text: str) -> dict:
    return {
        "type": "heading",
        "attrs": {"level": level},
        "content": [_text_node(text)] if text else [],
    }


def _mention_node(
    entity_id: str,
    slug_id: str,
    label: str,
    creator_id: str,
) -> dict:
    return {
        "type": "mention",
        "attrs": {
            "id": entity_id or slug_id,
            "label": label,
            "entityType": "page",
            "entityId": entity_id,
            "slugId": slug_id,
            "creatorId": creator_id,
        },
    }


def _side_prefix(side: str) -> str:
    normalized = (side or "").strip()
    if normalized == "left":
        return "左侧："
    if normalized == "right":
        return "右侧："
    if normalized:
        return f"{normalized}："
    return ""


def _target_info(target: Any) -> dict:
    if isinstance(target, WikiPage):
        return {
            "page_id": target.docmost_page_id or target.id,
            "slug_id": target.docmost_slug_id or target.slug,
            "label": target.title,
        }
    if isinstance(target, dict):
        return {
            "page_id": str(
                target.get("page_id")
                or target.get("docmost_page_id")
                or target.get("id")
                or ""
            ),
            "slug_id": str(
                target.get("slug_id")
                or target.get("docmost_slug_id")
                or target.get("slugId")
                or target.get("target_slug")
                or ""
            ),
            "label": str(
                target.get("label") or target.get("title") or target.get("slug") or ""
            ),
        }
    return {"page_id": "", "slug_id": "", "label": ""}


def _source_info(source: SourcePage | None, page_id: str) -> dict:
    if source is not None:
        return {
            "page_id": source.id,
            "slug_id": source.slug_id,
            "label": source.title,
        }
    return {"page_id": page_id, "slug_id": "", "label": page_id}


def render_prosemirror(
    page: WikiPage,
    *,
    source_pages: dict[str, SourcePage] | list[SourcePage] | None = None,
    wiki_targets: dict[str, Any] | None = None,
    creator_id: str = "",
) -> dict:
    if isinstance(source_pages, dict):
        sources = source_pages
    else:
        sources = {source.id: source for source in (source_pages or [])}
    targets = wiki_targets or {}

    content: list[dict] = []
    if page.summary.strip():
        content.append(_paragraph(page.summary.strip()))

    section_order: list[str] = []
    for item in page.items:
        section = item.section.strip()
        if section not in section_order:
            section_order.append(section)

    citations_by_item: dict[str, list] = {}
    for citation in page.citations:
        citations_by_item.setdefault(citation.item_id, []).append(citation)

    for section in section_order:
        if section:
            content.append(_heading(2, section))
        for item in page.items:
            if item.section.strip() != section:
                continue
            text = f"{_side_prefix(item.side)}{item.text}"
            content.append(_paragraph(text))
            for citation in citations_by_item.get(item.id, []):
                source = sources.get(citation.source_page_id)
                info = _source_info(source, citation.source_page_id)
                quote_nodes: list[dict] = [
                    _text_node(f"{citation.quote} — "),
                    _mention_node(
                        info["page_id"],
                        info["slug_id"],
                        info["label"],
                        creator_id,
                    ),
                ]
                content.append(
                    {
                        "type": "blockquote",
                        "content": [_paragraph(quote_nodes)],
                    }
                )

    if page.links:
        content.append(_heading(2, "相关页面"))
        for link in page.links:
            if link.kind == "wiki":
                target = targets.get(link.target_slug)
                if target is None:
                    raise PublishError(
                        f"unresolved wiki link target for slug: {link.target_slug}"
                    )
                info = _target_info(target)
                label = link.label or info["label"] or link.target_slug
            else:
                source = sources.get(link.target_page_id)
                if source is None:
                    raise PublishError(
                        f"unresolved source link target: {link.target_page_id}"
                    )
                info = _source_info(source, link.target_page_id)
                label = link.label or info["label"]
            content.append(
                _paragraph(
                    [
                        _mention_node(
                            info["page_id"],
                            info["slug_id"],
                            label,
                            creator_id,
                        )
                    ]
                )
            )

    if not content:
        content.append(_paragraph(""))
    return {"type": "doc", "content": content}


def draft_to_markdown(
    page: WikiPage,
    *,
    source_pages: dict[str, SourcePage] | list[SourcePage] | None = None,
) -> str:
    if isinstance(source_pages, dict):
        sources = source_pages
    else:
        sources = {source.id: source for source in (source_pages or [])}
    lines: list[str] = [f"# {page.title}", ""]
    if page.summary.strip():
        lines.extend([page.summary.strip(), ""])

    section_order: list[str] = []
    for item in page.items:
        section = item.section.strip()
        if section not in section_order:
            section_order.append(section)
    citations_by_item: dict[str, list] = {}
    for citation in page.citations:
        citations_by_item.setdefault(citation.item_id, []).append(citation)

    for section in section_order:
        if section:
            lines.extend([f"## {section}", ""])
        for item in page.items:
            if item.section.strip() != section:
                continue
            lines.append(f"- {_side_prefix(item.side)}{item.text}")
            for citation in citations_by_item.get(item.id, []):
                source = sources.get(citation.source_page_id)
                label = source.title if source is not None else citation.source_page_id
                lines.append(f"  > {citation.quote} — {label}")
            lines.append("")

    if page.links:
        lines.extend(["## 相关页面", ""])
        for link in page.links:
            if link.kind == "wiki":
                target = link.label or link.target_slug
                lines.append(f"- [{target}](/wiki/{link.target_slug})")
            else:
                source = sources.get(link.target_page_id)
                label = link.label or (
                    source.title if source is not None else link.target_page_id
                )
                lines.append(f"- [{label}](/p/{link.target_page_id})")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def _parse_content(content: Any) -> Any:
    if isinstance(content, str):
        try:
            return json.loads(content)
        except Exception:
            return None
    return content


def prose_projection(content: Any) -> Any:
    content = _parse_content(content)
    if isinstance(content, list):
        return [prose_projection(item) for item in content]
    if not isinstance(content, dict):
        return None
    node_type = str(content.get("type") or "")
    projected: dict[str, Any] = {"type": node_type}
    if node_type == "text":
        projected["text"] = str(content.get("text") or "")
        return projected
    if node_type == "mention":
        attrs = content.get("attrs") or {}
        projected["attrs"] = {
            key: str(attrs.get(key) or "")
            for key in ("entityType", "entityId", "slugId", "label")
        }
        return projected
    if node_type == "heading":
        attrs = content.get("attrs") or {}
        try:
            level = int(attrs.get("level") or 1)
        except Exception:
            level = 1
        projected["attrs"] = {"level": level}
    child_content = content.get("content")
    if isinstance(child_content, list):
        projected["content"] = [
            item
            for item in (prose_projection(child) for child in child_content)
            if item is not None
        ]
    return projected


def prose_signature(content: Any) -> str:
    projected = prose_projection(content)
    encoded = json.dumps(
        projected, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    )
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def build_index_content(
    pages: list[WikiPage],
    *,
    creator_id: str = "",
    exclude_page_id: str | None = None,
) -> dict:
    published = [
        page
        for page in pages
        if page.status == "published"
        and page.page_type != "index"
        and (exclude_page_id is None or page.id != exclude_page_id)
    ]
    published.sort(key=lambda page: (page.slug, page.title, page.id))
    content: list[dict] = [_heading(2, "目录")]
    for page in published:
        entity_id = page.docmost_page_id or page.id
        slug_id = page.docmost_slug_id or page.slug
        content.append(
            _paragraph(
                [
                    _mention_node(
                        entity_id,
                        slug_id,
                        page.title,
                        creator_id,
                    )
                ]
            )
        )
    return {"type": "doc", "content": content}
