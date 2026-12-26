import hashlib
import json
import re
import uuid
from typing import Any

from .errors import DraftValidationError
from .sources import SourcePage, extract_sections, normalize_ws
from .store import DraftCitation, DraftItem, DraftLink, WikiPage

PAGE_TYPES = (
    "source_summary",
    "entity",
    "concept",
    "comparison",
    "synthesis",
    "index",
)
GENERATION_PAGE_TYPES = (
    "source_summary",
    "entity",
    "concept",
    "comparison",
    "synthesis",
)
MULTI_SOURCE_TYPES = ("entity", "concept", "comparison", "synthesis")
COMPARISON_DIMENSIONS = (
    "定义与定位",
    "核心机制",
    "适用场景",
    "优点",
    "局限与风险",
    "选型建议",
)
KEY_TAKEAWAYS = "Key Takeaways"
CONTRADICTIONS = "Contradictions / Updates"
MIN_QUOTE_LENGTH = 8
CITATION_RATIO_MIN = 0.10
CITATION_RATIO_MAX = 0.60
LINK_KINDS = ("wiki", "source")

_SECRET_PATTERNS = (
    ("api_key", re.compile(r"\bsk-[A-Za-z0-9_-]{12,}\b")),
    ("aws_access_key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("github_token", re.compile(r"\bghp_[A-Za-z0-9]{20,}\b")),
    ("slack_token", re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}\b")),
    ("private_key", re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")),
    (
        "bearer_token",
        re.compile(r"\bBearer\s+[A-Za-z0-9._~+/=-]{8,}", re.IGNORECASE),
    ),
    (
        "credential_assignment",
        re.compile(
            r"(?i)\b(?:password|passwd|secret|token|api[_-]?key)\s*[:=]\s*[\"']?[^\s\"',;]{4,}"
        ),
    ),
)


def _rule_error(code: str, message: str, **extra) -> dict:
    error = {"code": code, "message": message}
    error.update(extra)
    return error


def _rule_result(errors: list[dict]) -> dict:
    return {"ok": not errors, "errors": errors}


def citation_to_dict(citation: DraftCitation) -> dict:
    return {
        "id": citation.id,
        "item_id": citation.item_id,
        "source_page_id": citation.source_page_id,
        "section": citation.section,
        "quote": citation.quote,
        "verified": citation.verified,
        "error": citation.error,
    }


def link_to_dict(link: DraftLink) -> dict:
    return {
        "id": link.id,
        "kind": link.kind,
        "target_page_id": link.target_page_id,
        "target_slug": link.target_slug,
        "label": link.label,
        "resolved": link.resolved,
        "error": link.error,
    }


def item_to_dict(item: DraftItem) -> dict:
    return {
        "id": item.id,
        "section": item.section,
        "text": item.text,
        "side": item.side,
        "conflict_group": item.conflict_group,
    }


def draft_content_hash(page: WikiPage) -> str:
    payload = {
        "title": page.title,
        "slug": page.slug,
        "page_type": page.page_type,
        "summary": page.summary,
        "source_page_ids": list(page.source_page_ids),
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
                "item_id": citation.item_id,
                "source_page_id": citation.source_page_id,
                "section": citation.section,
                "quote": citation.quote,
            }
            for citation in page.citations
        ],
        "links": [
            {
                "kind": link.kind,
                "target_page_id": link.target_page_id,
                "target_slug": link.target_slug,
                "label": link.label,
            }
            for link in page.links
        ],
        "meta": page.meta or {},
    }
    encoded = json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str
    )
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def parse_draft_payload(payload: Any, *, allow_index: bool = False) -> WikiPage:
    if not isinstance(payload, dict):
        raise DraftValidationError("draft payload must be a JSON object")
    required = ("title", "slug", "page_type", "summary", "items", "citations", "links")
    for field in required:
        if field not in payload:
            raise DraftValidationError(f"missing field: {field}")

    title = payload["title"]
    slug = payload["slug"]
    page_type = payload["page_type"]
    summary = payload["summary"]
    if not isinstance(title, str) or not title.strip():
        raise DraftValidationError("title must be a non-empty string")
    if not isinstance(slug, str) or not slug.strip():
        raise DraftValidationError("slug must be a non-empty string")
    if not isinstance(page_type, str):
        raise DraftValidationError("page_type must be a string")
    if page_type == "index":
        if not allow_index:
            raise DraftValidationError(
                "index 页面只能由确定性构建器生成，不能通过生成或导入创建"
            )
    elif page_type not in PAGE_TYPES:
        raise DraftValidationError(f"invalid page_type: {page_type}")
    if not isinstance(summary, str):
        raise DraftValidationError("summary must be a string")

    raw_items = payload["items"]
    raw_citations = payload["citations"]
    raw_links = payload["links"]
    if not isinstance(raw_items, list):
        raise DraftValidationError("items must be a list")
    if not isinstance(raw_citations, list):
        raise DraftValidationError("citations must be a list")
    if not isinstance(raw_links, list):
        raise DraftValidationError("links must be a list")

    items: list[DraftItem] = []
    item_ids: set[str] = set()
    for index, raw in enumerate(raw_items):
        if not isinstance(raw, dict):
            raise DraftValidationError(f"items[{index}] must be an object")
        for field in ("id", "section", "text"):
            if field not in raw:
                raise DraftValidationError(f"missing field: items[{index}].{field}")
        item_id = raw["id"]
        if not isinstance(item_id, str) or not item_id.strip():
            raise DraftValidationError(f"items[{index}].id must be non-empty")
        if item_id in item_ids:
            raise DraftValidationError(f"duplicate item id: {item_id}")
        item_ids.add(item_id)
        if not isinstance(raw["section"], str):
            raise DraftValidationError(f"items[{index}].section must be a string")
        if not isinstance(raw["text"], str) or not raw["text"].strip():
            raise DraftValidationError(f"items[{index}].text must be non-empty")
        side = raw.get("side", "")
        conflict_group = raw.get("conflict_group", "")
        if not isinstance(side, str):
            raise DraftValidationError(f"items[{index}].side must be a string")
        if not isinstance(conflict_group, str):
            raise DraftValidationError(
                f"items[{index}].conflict_group must be a string"
            )
        items.append(
            DraftItem(
                id=item_id,
                section=raw["section"],
                text=raw["text"],
                side=side,
                conflict_group=conflict_group,
            )
        )

    citations: list[DraftCitation] = []
    for index, raw in enumerate(raw_citations):
        if not isinstance(raw, dict):
            raise DraftValidationError(f"citations[{index}] must be an object")
        for field in ("item_id", "source_page_id", "section", "quote"):
            if field not in raw:
                raise DraftValidationError(f"missing field: citations[{index}].{field}")
        if not isinstance(raw["item_id"], str) or raw["item_id"] not in item_ids:
            raise DraftValidationError(
                f"citations[{index}].item_id must reference an existing item"
            )
        for field in ("source_page_id", "section", "quote"):
            if not isinstance(raw[field], str):
                raise DraftValidationError(
                    f"citations[{index}].{field} must be a string"
                )
        if not raw["source_page_id"].strip():
            raise DraftValidationError(
                f"citations[{index}].source_page_id must be non-empty"
            )
        citation_id = raw.get("id", "")
        if not isinstance(citation_id, str):
            citation_id = ""
        citations.append(
            DraftCitation(
                id=citation_id or str(uuid.uuid4()),
                item_id=raw["item_id"],
                source_page_id=raw["source_page_id"].strip(),
                section=raw["section"],
                quote=raw["quote"],
            )
        )

    links: list[DraftLink] = []
    for index, raw in enumerate(raw_links):
        if not isinstance(raw, dict):
            raise DraftValidationError(f"links[{index}] must be an object")
        kind = raw.get("kind")
        if kind not in LINK_KINDS:
            raise DraftValidationError(f"links[{index}].kind must be 'wiki' or 'source'")
        target_page_id = raw.get("target_page_id", "")
        target_slug = raw.get("target_slug", "")
        label = raw.get("label", "")
        if not isinstance(target_page_id, str) or not isinstance(target_slug, str):
            raise DraftValidationError(f"links[{index}] targets must be strings")
        if not isinstance(label, str):
            raise DraftValidationError(f"links[{index}].label must be a string")
        if kind == "wiki" and not target_slug.strip():
            raise DraftValidationError(f"links[{index}].target_slug is required")
        if kind == "source" and not target_page_id.strip():
            raise DraftValidationError(f"links[{index}].target_page_id is required")
        link_id = raw.get("id", "")
        if not isinstance(link_id, str):
            link_id = ""
        links.append(
            DraftLink(
                id=link_id or str(uuid.uuid4()),
                kind=kind,
                target_page_id=target_page_id.strip(),
                target_slug=target_slug.strip(),
                label=label,
            )
        )

    meta = payload.get("meta", {})
    if meta is None:
        meta = {}
    if not isinstance(meta, dict):
        raise DraftValidationError("meta must be an object")

    source_page_ids = payload.get("source_page_ids", [])
    if source_page_ids is None:
        source_page_ids = []
    if not isinstance(source_page_ids, list) or not all(
        isinstance(value, str) for value in source_page_ids
    ):
        raise DraftValidationError("source_page_ids must be a list of strings")
    prompt_version = payload.get("prompt_version", "")
    if not isinstance(prompt_version, str):
        raise DraftValidationError("prompt_version must be a string")

    return WikiPage(
        id="",
        page_type=page_type,
        slug=slug.strip(),
        title=title.strip(),
        summary=summary,
        items=items,
        citations=citations,
        links=links,
        meta=dict(meta),
        source_page_ids=list(source_page_ids),
        prompt_version=prompt_version,
    )


def scan_secrets_in_text(text: str) -> list[dict]:
    findings: list[dict] = []
    if not text:
        return findings
    for name, pattern in _SECRET_PATTERNS:
        for _ in pattern.finditer(text):
            findings.append({"pattern": name, "replacement": "[REDACTED]"})
    return findings


def scan_draft_secrets(page: WikiPage) -> list[dict]:
    targets: list[tuple[str, str]] = [
        ("title", page.title),
        ("summary", page.summary),
    ]
    for index, item in enumerate(page.items):
        targets.append((f"items[{index}].section", item.section))
        targets.append((f"items[{index}].text", item.text))
    for index, citation in enumerate(page.citations):
        targets.append((f"citations[{index}].quote", citation.quote))
    for index, link in enumerate(page.links):
        targets.append((f"links[{index}].label", link.label))
    try:
        meta_text = json.dumps(page.meta or {}, ensure_ascii=False, default=str)
    except Exception:
        meta_text = str(page.meta or {})
    targets.append(("meta", meta_text))

    errors: list[dict] = []
    seen: set[tuple[str, str]] = set()
    for location, text in targets:
        for finding in scan_secrets_in_text(text):
            key = (location, finding["pattern"])
            if key in seen:
                continue
            seen.add(key)
            errors.append(
                _rule_error(
                    "secret_detected",
                    f"secret detected at {location} (pattern {finding['pattern']}) -> [REDACTED]",
                    location=location,
                    pattern=finding["pattern"],
                    replacement="[REDACTED]",
                )
            )
    return errors


def _normalize_sources(canonical_sources) -> dict[str, SourcePage]:
    if canonical_sources is None:
        return {}
    if isinstance(canonical_sources, dict):
        return {str(key): value for key, value in canonical_sources.items()}
    return {source.id: source for source in canonical_sources}


def _check_citations(
    page: WikiPage, sources: dict[str, SourcePage]
) -> tuple[list[DraftCitation], list[dict], list[dict]]:
    checked: list[DraftCitation] = []
    rule_errors: list[dict] = []
    errors: list[dict] = []
    for index, citation in enumerate(page.citations):
        code = None
        source = sources.get(citation.source_page_id)
        if source is None:
            code = "source_not_canonical"
        else:
            sections = extract_sections(source.content)
            if citation.section not in sections:
                code = "section_missing"
            else:
                norm_quote = normalize_ws(citation.quote)
                if len(norm_quote) < MIN_QUOTE_LENGTH:
                    code = "quote_too_short"
                elif norm_quote not in normalize_ws(sections[citation.section]):
                    code = "quote_not_verbatim"
        verified = code is None
        checked.append(
            DraftCitation(
                id=citation.id,
                item_id=citation.item_id,
                source_page_id=citation.source_page_id,
                section=citation.section,
                quote=citation.quote,
                verified=verified,
                error=code,
            )
        )
        if code is not None:
            error = _rule_error(
                code,
                f"citation[{index}] failed validation: {code}",
                citation_index=index,
            )
            rule_errors.append(error)
            errors.append({**error, "rule": "citations"})

    cited_item_ids = {citation.item_id for citation in page.citations}
    for item in page.items:
        if item.id not in cited_item_ids:
            error = _rule_error(
                "missing_citation",
                f"item {item.id} has no citation",
                item_id=item.id,
            )
            rule_errors.append(error)
            errors.append({**error, "rule": "citations"})
    return checked, rule_errors, errors


def _resolve_links(
    page: WikiPage,
    sources: dict[str, SourcePage],
    wiki_pages: list[WikiPage] | None,
    same_batch_slugs: set[str] | None,
) -> tuple[list[DraftLink], list[dict]]:
    allowed_wiki = {
        wiki_page.slug: wiki_page
        for wiki_page in (wiki_pages or [])
        if wiki_page.status in ("approved", "published")
    }
    batch_slugs = set(same_batch_slugs or set())
    checked: list[DraftLink] = []
    errors: list[dict] = []
    for index, link in enumerate(page.links):
        resolved = False
        error = None
        if link.kind == "wiki":
            slug = link.target_slug.strip()
            if not slug:
                error = "wiki_target_missing"
            elif slug in allowed_wiki or slug in batch_slugs:
                resolved = True
            else:
                error = "wiki_target_unresolved"
        elif link.kind == "source":
            if link.target_page_id.strip() in sources:
                resolved = True
            else:
                error = "source_target_unresolved"
        else:
            error = "invalid_link_kind"
        checked.append(
            DraftLink(
                id=link.id,
                kind=link.kind,
                target_page_id=link.target_page_id,
                target_slug=link.target_slug,
                label=link.label,
                resolved=resolved,
                error=error,
            )
        )
        if error:
            rule_error = _rule_error(
                error,
                f"link[{index}] cannot be resolved: {error}",
                link_index=index,
            )
            errors.append(rule_error)
    return checked, errors


def validate_draft(
    page: WikiPage,
    canonical_sources,
    *,
    wiki_pages: list[WikiPage] | None = None,
    same_batch_slugs: set[str] | None = None,
) -> dict:
    sources = _normalize_sources(canonical_sources)
    rules: dict[str, dict] = {}
    all_errors: list[dict] = []

    def add_rule(name: str, errors: list[dict]) -> None:
        rules[name] = _rule_result(errors)
        for error in errors:
            all_errors.append({**error, "rule": name})

    page_type_errors: list[dict] = []
    if page.page_type == "index":
        page_type_errors.append(
            _rule_error(
                "index_not_allowed",
                "index 页面只能由确定性构建器生成",
            )
        )
    elif page.page_type not in PAGE_TYPES:
        page_type_errors.append(
            _rule_error("invalid_page_type", f"unknown page_type: {page.page_type}")
        )
    add_rule("page_type", page_type_errors)

    checked_citations, citation_rule_errors, citation_flat_errors = _check_citations(
        page, sources
    )
    rules["citations"] = _rule_result(citation_rule_errors)
    all_errors.extend(citation_flat_errors)

    canonical_cited_ids = {
        citation.source_page_id
        for citation in page.citations
        if citation.source_page_id in sources
    }
    source_count_errors: list[dict] = []
    if page.page_type == "source_summary":
        if len(canonical_cited_ids) != 1:
            source_count_errors.append(
                _rule_error(
                    "source_count",
                    "source_summary 必须且只能引用 1 个规范源页",
                    count=len(canonical_cited_ids),
                )
            )
    elif page.page_type in MULTI_SOURCE_TYPES:
        if len(canonical_cited_ids) < 2:
            source_count_errors.append(
                _rule_error(
                    "source_count",
                    f"{page.page_type} 至少需要 2 个不同的规范源页",
                    count=len(canonical_cited_ids),
                )
            )
    add_rule("source_count", source_count_errors)

    sections_order: list[str] = []
    for item in page.items:
        section = item.section.strip()
        if section and section not in sections_order:
            sections_order.append(section)
    summary_errors: list[dict] = []
    if page.page_type == "source_summary":
        last_section = page.items[-1].section.strip() if page.items else ""
        if KEY_TAKEAWAYS not in sections_order:
            summary_errors.append(
                _rule_error(
                    "missing_key_takeaways",
                    "source_summary 缺少 Key Takeaways 小节",
                )
            )
        elif last_section != KEY_TAKEAWAYS:
            summary_errors.append(
                _rule_error(
                    "key_takeaways_not_last",
                    "source_summary 的 Key Takeaways 必须是正文最后一个小节",
                )
            )
        if (
            CONTRADICTIONS in sections_order
            and KEY_TAKEAWAYS in sections_order
            and sections_order.index(CONTRADICTIONS) > sections_order.index(KEY_TAKEAWAYS)
        ):
            summary_errors.append(
                _rule_error(
                    "contradictions_after_key_takeaways",
                    "Contradictions / Updates 必须位于 Key Takeaways 之前",
                )
            )
    add_rule("source_summary_structure", summary_errors)

    conflict_errors: list[dict] = []
    conflict_groups: dict[str, list[DraftItem]] = {}
    for item in page.items:
        group = item.conflict_group.strip()
        if group:
            conflict_groups.setdefault(group, []).append(item)
    if conflict_groups:
        if CONTRADICTIONS not in sections_order:
            conflict_errors.append(
                _rule_error(
                    "missing_contradictions_section",
                    "存在冲突组时必须包含 Contradictions / Updates 小节",
                )
            )
        verified_by_item: dict[str, set[str]] = {}
        for citation in checked_citations:
            if citation.verified and citation.source_page_id in sources:
                verified_by_item.setdefault(citation.item_id, set()).add(
                    citation.source_page_id
                )
        for group, items in sorted(conflict_groups.items()):
            group_sources: set[str] = set()
            for item in items:
                group_sources |= verified_by_item.get(item.id, set())
            if len(group_sources) < 2:
                conflict_errors.append(
                    _rule_error(
                        "conflict_sources_insufficient",
                        f"冲突组 {group} 需要至少两个不同规范来源的已验证引用",
                        conflict_group=group,
                    )
                )
    add_rule("conflicts", conflict_errors)

    comparison_errors: list[dict] = []
    citation_ratio = 0.0
    if page.page_type == "comparison":
        used_dimensions: set[str] = set()
        sides_by_dimension: dict[str, set[str]] = {}
        total_left = 0
        total_right = 0
        for item in page.items:
            section = item.section.strip()
            if section not in COMPARISON_DIMENSIONS:
                comparison_errors.append(
                    _rule_error(
                        "invalid_comparison_dimension",
                        f"非固定对比维度: {section or '(empty)'}",
                        dimension=section,
                    )
                )
                continue
            used_dimensions.add(section)
            side = item.side.strip()
            if side not in ("left", "right"):
                comparison_errors.append(
                    _rule_error(
                        "invalid_comparison_side",
                        f"对比条目的 side 必须是 left 或 right: {side or '(empty)'}",
                        dimension=section,
                    )
                )
                continue
            sides_by_dimension.setdefault(section, set()).add(side)
            if side == "left":
                total_left += 1
            else:
                total_right += 1
        if len(used_dimensions) < 4:
            comparison_errors.append(
                _rule_error(
                    "comparison_dimensions_insufficient",
                    "对比页至少需要覆盖 4 个固定维度",
                    count=len(used_dimensions),
                )
            )
        for dimension in sorted(used_dimensions):
            sides = sides_by_dimension.get(dimension, set())
            if not {"left", "right"} <= sides:
                comparison_errors.append(
                    _rule_error(
                        "comparison_side_missing",
                        f"对比维度 {dimension} 必须同时包含 left 与 right 条目",
                        dimension=dimension,
                    )
                )
        if total_left < 2:
            comparison_errors.append(
                _rule_error(
                    "comparison_left_insufficient",
                    "对比页左侧条目总数至少为 2",
                    count=total_left,
                )
            )
        if total_right < 2:
            comparison_errors.append(
                _rule_error(
                    "comparison_right_insufficient",
                    "对比页右侧条目总数至少为 2",
                    count=total_right,
                )
            )
    add_rule("comparison_dimensions", comparison_errors)

    ratio_errors: list[dict] = []
    if page.page_type == "comparison":
        total_length = sum(len(item.text) for item in page.items)
        verified_quotes = {
            (
                citation.source_page_id,
                citation.section,
                normalize_ws(citation.quote),
            )
            for citation in checked_citations
            if citation.verified
        }
        cited_length = sum(len(quote) for _, _, quote in verified_quotes)
        citation_ratio = cited_length / total_length if total_length else 0.0
        if not (
            CITATION_RATIO_MIN - 1e-9
            <= citation_ratio
            <= CITATION_RATIO_MAX + 1e-9
        ):
            ratio_errors.append(
                _rule_error(
                    "citation_ratio_out_of_range",
                    f"对比页引用占比 {citation_ratio:.4f} 不在 [{CITATION_RATIO_MIN}, {CITATION_RATIO_MAX}] 内",
                    ratio=round(citation_ratio, 6),
                )
            )
    add_rule("citation_ratio", ratio_errors)

    secret_errors = scan_draft_secrets(page)
    add_rule("secrets", secret_errors)

    checked_links, link_errors = _resolve_links(
        page, sources, wiki_pages, same_batch_slugs
    )
    add_rule("links", link_errors)

    ok = all(rule["ok"] for rule in rules.values())
    return {
        "ok": ok,
        "can_publish": ok,
        "content_hash": draft_content_hash(page),
        "citation_ratio": round(citation_ratio, 6),
        "rules": rules,
        "errors": all_errors,
        "citations": [citation_to_dict(citation) for citation in checked_citations],
        "links": [link_to_dict(link) for link in checked_links],
    }
