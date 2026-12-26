import time
from typing import Callable

from ..agent.llm import build_chat_request
from ..config import Settings
from .canonical import load_canonical_decisions
from .errors import (
    AuditBlockedError,
    CanonicalSourceError,
    DraftGenerationError,
    DraftValidationError,
    WikiDisabledError,
    WikiError,
    WikiNotFoundError,
    sanitize_error_text,
)
from .generator import (
    GenerationBudget,
    build_generation_messages,
    finalize_generated_draft,
    parse_generated_draft,
)
from .publisher import HttpDocmostWikiWriter, WikiPublisher
from .render import draft_to_markdown
from .rules import (
    MULTI_SOURCE_TYPES,
    citation_to_dict,
    draft_content_hash,
    item_to_dict,
    link_to_dict,
    parse_draft_payload,
    validate_draft,
)
from .sources import (
    SourcePage,
    classify_page,
    content_fingerprint,
    exclude_wiki_subtree,
    fetch_source_pages_from_db,
    source_in_target_space,
)
from .store import (
    DraftCitation,
    DraftLink,
    MemoryWikiStore,
    PostgresWikiStore,
    SourceRecord,
    WikiPage,
    WikiStore,
)


def _default_llm(settings: Settings):
    def call(messages: list[dict], tool_specs: list[dict], thinking_level: str = "none") -> dict:
        if not settings.llm_base_url:
            raise RuntimeError("LLM_BASE_URL is not configured")
        import httpx

        url = settings.llm_base_url.rstrip("/") + "/chat/completions"
        payload = build_chat_request(
            settings.llm_model,
            messages,
            thinking_level=thinking_level,
            max_tokens=min(settings.max_output_tokens, 8192),
        )
        if tool_specs:
            payload["tools"] = tool_specs
        headers = {"Authorization": f"Bearer {settings.llm_api_key}"}
        try:
            response = httpx.post(url, json=payload, headers=headers, timeout=300)
            response.raise_for_status()
        except httpx.HTTPError as exc:
            raise RuntimeError(f"LLM request failed: {exc}") from exc
        data = response.json()
        message = data["choices"][0]["message"]
        calls = []
        for call_item in message.get("tool_calls") or []:
            function = call_item.get("function", {})
            calls.append(
                {
                    "id": call_item.get("id"),
                    "name": function.get("name", ""),
                    "arguments": function.get("arguments", "{}"),
                }
            )
        return {
            "content": message.get("content") or "",
            "reasoning_content": message.get("reasoning_content"),
            "tool_calls": calls,
            "usage": data.get("usage") or {},
        }

    return call


class WikiService:
    def __init__(
        self,
        settings: Settings,
        *,
        store: WikiStore | None = None,
        source_provider: Callable[[], list[SourcePage]] | None = None,
        llm: Callable[[list[dict], list[dict], str], dict] | None = None,
        writer=None,
        canonical_path: str | None = None,
    ):
        self.settings = settings
        if store is not None:
            self.store = store
        elif settings.database_url:
            self.store = PostgresWikiStore(settings.database_url)
        else:
            self.store = MemoryWikiStore()
        self.source_provider = source_provider
        self.llm = llm or _default_llm(settings)
        self.writer = writer
        self.canonical_path = canonical_path
        self.last_error: str | None = None

    def _secrets(self) -> tuple[str, ...]:
        return (
            self.settings.docmost_wiki_password,
            self.settings.llm_api_key,
            self.settings.app_secret,
            self.settings.editing_proxy_token,
            self.settings.docmost_wiki_email,
        )

    def _safe(self, value) -> str:
        return sanitize_error_text(value, self._secrets())

    def record_error(self, exc) -> None:
        self.last_error = self._safe(exc)

    def _require_enabled(self) -> None:
        if not self.settings.llm_wiki_enabled:
            raise WikiDisabledError("LLM Wiki 功能未启用（LLM_WIKI_ENABLED=false）")

    def _decisions(self, *, require_canonical: bool = False):
        decisions = load_canonical_decisions(self.canonical_path)
        if not decisions.loaded:
            raise CanonicalSourceError(
                f"规范页决定文件无效或缺失: {decisions.error}"
            )
        if require_canonical and not decisions.canonical:
            raise CanonicalSourceError("规范页决定文件 canonical 列表为空")
        return decisions

    def _space_slug(self, decisions) -> str:
        return decisions.space or self.settings.llm_wiki_space

    def _load_source_pages(self, decisions) -> list[SourcePage]:
        try:
            if self.source_provider is not None:
                pages = self.source_provider() or []
            else:
                if not self.settings.database_url:
                    raise CanonicalSourceError("DATABASE_URL 未配置，无法读取源页")
                pages = fetch_source_pages_from_db(self.settings.database_url)
        except CanonicalSourceError:
            raise
        except Exception as exc:
            raise CanonicalSourceError(f"读取源页失败: {self._safe(exc)}") from exc
        pages = list(pages)
        return exclude_wiki_subtree(
            pages,
            self.settings.llm_wiki_root_title,
            self._space_slug(decisions),
        )

    def _canonical_sources(self, decisions) -> dict[str, SourcePage]:
        if not decisions.canonical:
            raise CanonicalSourceError("规范页决定文件 canonical 列表为空")
        pages = self._load_source_pages(decisions)
        target_space = self._space_slug(decisions)
        sources: dict[str, SourcePage] = {}
        for page in pages:
            if classify_page(page, decisions) == "canonical" and source_in_target_space(
                page, target_space
            ):
                sources[page.id] = page
        if not sources:
            raise CanonicalSourceError("当前没有可用的规范源页")
        return sources

    def _budget(self, budget: GenerationBudget | None) -> GenerationBudget:
        if budget is not None:
            return budget
        return GenerationBudget(
            self.settings.llm_wiki_max_calls,
            self.settings.llm_wiki_max_tokens,
        )

    def _call_llm(self, messages: list[dict], budget: GenerationBudget) -> str:
        budget.before_call()
        prompt_text = "\n".join(str(message.get("content") or "") for message in messages)
        try:
            response = self.llm(messages, [], "none")
        except WikiError:
            raise
        except Exception as exc:
            raise DraftGenerationError(f"LLM 调用失败: {self._safe(exc)}") from exc
        if not isinstance(response, dict):
            raise DraftGenerationError("LLM 返回结构无效")
        budget.record_response(response, request_text=prompt_text)
        content = response.get("content")
        if not isinstance(content, str):
            raise DraftGenerationError("LLM 未返回文本内容")
        return content

    def _page_summary(self, page: WikiPage) -> dict:
        return {
            "id": page.id,
            "status": page.status,
            "revision": page.revision,
            "page_type": page.page_type,
            "slug": page.slug,
            "title": page.title,
            "prompt_version": page.prompt_version,
            "source_page_ids": list(page.source_page_ids),
            "created_at": page.created_at,
            "updated_at": page.updated_at,
        }

    def _page_export_dict(self, page: WikiPage) -> dict:
        return {
            "id": page.id,
            "status": page.status,
            "revision": page.revision,
            "page_type": page.page_type,
            "slug": page.slug,
            "title": page.title,
            "summary": page.summary,
            "items": [item_to_dict(item) for item in page.items],
            "citations": [citation_to_dict(citation) for citation in page.citations],
            "links": [link_to_dict(link) for link in page.links],
            "meta": page.meta,
            "source_page_ids": list(page.source_page_ids),
            "prompt_version": page.prompt_version,
            "human_edited": page.human_edited,
            "human_conflict": page.human_conflict,
            "docmost_page_id": page.docmost_page_id,
            "docmost_slug_id": page.docmost_slug_id,
            "docmost_space_id": page.docmost_space_id,
            "approved_content_hash": page.approved_content_hash,
            "approved_at": page.approved_at,
            "approved_by": page.approved_by,
            "published_content_hash": page.published_content_hash,
            "published_at": page.published_at,
            "created_at": page.created_at,
            "updated_at": page.updated_at,
            "content_hash": draft_content_hash(page),
        }

    def _persist_validation(self, page_id: str, validation: dict) -> None:
        citations = [
            DraftCitation(
                id=str(item.get("id") or ""),
                item_id=str(item.get("item_id") or ""),
                source_page_id=str(item.get("source_page_id") or ""),
                section=str(item.get("section") or ""),
                quote=str(item.get("quote") or ""),
                verified=bool(item.get("verified")),
                error=item.get("error"),
            )
            for item in validation.get("citations") or []
        ]
        links = [
            DraftLink(
                id=str(item.get("id") or ""),
                kind=str(item.get("kind") or "wiki"),
                target_page_id=str(item.get("target_page_id") or ""),
                target_slug=str(item.get("target_slug") or ""),
                label=str(item.get("label") or ""),
                resolved=bool(item.get("resolved")),
                error=item.get("error"),
            )
            for item in validation.get("links") or []
        ]
        self.store.set_citations_validation(page_id, citations)
        self.store.set_links_resolution(page_id, links)

    def sync_sources(self) -> dict:
        decisions = self._decisions(require_canonical=False)
        pages = self._load_source_pages(decisions)
        now = time.time()
        records: list[SourceRecord] = []
        categories = {
            "canonical": 0,
            "archived": 0,
            "pending_cleanup": 0,
            "uncategorized": 0,
        }
        for page in pages:
            category = classify_page(page, decisions)
            categories[category] += 1
            records.append(
                SourceRecord(
                    page_id=page.id,
                    workspace_id=page.workspace_id,
                    space_id=page.space_id,
                    space_slug=page.space_slug,
                    title=page.title,
                    slug_id=page.slug_id,
                    content_hash=content_fingerprint(page),
                    source_updated_at=page.updated_at,
                    category=category,
                    synced_at=now,
                    created_at=now,
                )
            )
        self.store.upsert_sources(records)
        sources = self.store.list_sources()
        pending = [
            source.page_id
            for source in sources
            if source.processed_hash != source.content_hash
        ]
        return {
            "synced": len(records),
            "categories": categories,
            "pending": pending,
            "pending_count": len(pending),
        }

    def generate_source_summary(
        self,
        source_page_id: str,
        *,
        slug: str | None = None,
        title: str | None = None,
        budget: GenerationBudget | None = None,
        actor: str = "",
    ) -> dict:
        self._require_enabled()
        decisions = self._decisions(require_canonical=True)
        sources = self._canonical_sources(decisions)
        source = sources.get(source_page_id)
        if source is None:
            raise CanonicalSourceError(
                f"来源页不是当前规范来源: {source_page_id}"
            )
        messages = build_generation_messages(
            mode="source_summary",
            prompt_version=self.settings.llm_wiki_prompt_version,
            source_pages=[source],
            source_page_id=source_page_id,
        )
        active_budget = self._budget(budget)
        content = self._call_llm(messages, active_budget)
        draft = parse_generated_draft(content)
        draft = finalize_generated_draft(
            draft,
            mode="source_summary",
            prompt_version=self.settings.llm_wiki_prompt_version,
            requested_page_type="source_summary",
            source_pages=[source],
            source_page_id=source_page_id,
        )
        if slug:
            draft.slug = slug.strip()
        if title:
            draft.title = title.strip()
        page = self.store.create_draft(draft)
        cited_ids = sorted(
            {
                citation.source_page_id
                for citation in page.citations
                if citation.source_page_id in sources
            }
        )
        if cited_ids:
            self.store.mark_sources_processed(cited_ids)
        return self._page_summary(page)

    def generate_topic(
        self,
        topic: str,
        page_type: str = "synthesis",
        *,
        slug: str | None = None,
        title: str | None = None,
        source_page_ids: list[str] | None = None,
        budget: GenerationBudget | None = None,
        actor: str = "",
    ) -> dict:
        self._require_enabled()
        if page_type not in MULTI_SOURCE_TYPES:
            raise DraftGenerationError(
                f"主题生成仅支持 entity/concept/comparison/synthesis，收到: {page_type}"
            )
        if not topic or not topic.strip():
            raise DraftGenerationError("主题不能为空")
        decisions = self._decisions(require_canonical=True)
        sources = self._canonical_sources(decisions)
        selected_ids = list(source_page_ids or [])
        if selected_ids:
            missing = [source_id for source_id in selected_ids if source_id not in sources]
            if missing:
                raise CanonicalSourceError(
                    f"所选来源页不在当前规范来源集合: {', '.join(missing)}"
                )
            prompt_sources = [sources[source_id] for source_id in selected_ids]
        else:
            prompt_sources = [sources[key] for key in sorted(sources)]
        messages = build_generation_messages(
            mode="topic",
            prompt_version=self.settings.llm_wiki_prompt_version,
            source_pages=prompt_sources,
            topic=topic.strip(),
            page_type=page_type,
        )
        active_budget = self._budget(budget)
        content = self._call_llm(messages, active_budget)
        draft = parse_generated_draft(content)
        draft = finalize_generated_draft(
            draft,
            mode="topic",
            prompt_version=self.settings.llm_wiki_prompt_version,
            requested_page_type=page_type,
            source_pages=prompt_sources,
            selected_source_ids=selected_ids or None,
        )
        if slug:
            draft.slug = slug.strip()
        if title:
            draft.title = title.strip()
        page = self.store.create_draft(draft)
        cited_ids = sorted(
            {
                citation.source_page_id
                for citation in page.citations
                if citation.source_page_id in sources
            }
        )
        if cited_ids:
            self.store.mark_sources_processed(cited_ids)
        return self._page_summary(page)

    def import_draft(self, payload: dict, *, actor: str = "") -> dict:
        self._require_enabled()
        draft = parse_draft_payload(payload)
        if not draft.prompt_version:
            draft.prompt_version = payload.get("prompt_version") or "manual"
        if not draft.source_page_ids:
            draft.source_page_ids = sorted(
                {
                    citation.source_page_id
                    for citation in draft.citations
                    if citation.source_page_id
                }
            )
        page = self.store.create_draft(draft)
        return self._page_summary(page)

    def revise_draft(self, page_id: str, payload: dict, *, actor: str = "") -> dict:
        self._require_enabled()
        existing = self.store.get_page(page_id)
        if existing is None:
            raise WikiNotFoundError(f"Wiki 草稿不存在: {page_id}")
        revised = parse_draft_payload(payload)
        if "source_page_ids" not in payload:
            revised.source_page_ids = list(existing.source_page_ids)
        if "prompt_version" not in payload:
            revised.prompt_version = existing.prompt_version
        updated = self.store.update_draft(page_id, revised)
        return self._page_summary(updated)

    def export_draft(
        self,
        page_id: str,
        format: str = "json",
        *,
        source_pages: dict[str, SourcePage] | None = None,
    ):
        page = self.store.get_page(page_id)
        if page is None:
            raise WikiNotFoundError(f"Wiki 草稿不存在: {page_id}")
        if format == "json":
            return self._page_export_dict(page)
        if format == "markdown":
            return draft_to_markdown(page, source_pages=source_pages)
        raise DraftValidationError(f"unsupported export format: {format}")

    def list_drafts(self, status: str | None = None) -> list[dict]:
        return [
            self._page_summary(page)
            for page in self.store.list_pages(status=status)
        ]

    def audit_draft(
        self,
        page_id: str,
        *,
        same_batch_slugs: set[str] | None = None,
    ) -> dict:
        page = self.store.get_page(page_id)
        if page is None:
            raise WikiNotFoundError(f"Wiki 草稿不存在: {page_id}")
        decisions = self._decisions(require_canonical=True)
        sources = self._canonical_sources(decisions)
        validation = validate_draft(
            page,
            sources,
            wiki_pages=self.store.list_pages(),
            same_batch_slugs=same_batch_slugs,
        )
        self._persist_validation(page_id, validation)
        return {"page_id": page_id, "revision": page.revision, **validation}

    def approve_draft(self, page_id: str, *, actor: str = "") -> dict:
        self._require_enabled()
        result = self.audit_draft(page_id)
        if not result["ok"]:
            raise AuditBlockedError("草稿审计未通过，无法批准", result["errors"])
        page = self.store.get_page(page_id)
        if page is None:
            raise WikiNotFoundError(f"Wiki 草稿不存在: {page_id}")
        content_hash = draft_content_hash(page)
        approved = self.store.approve_draft(
            page_id, content_hash, actor or "unknown", now=time.time()
        )
        summary = self._page_summary(approved)
        summary["approved_content_hash"] = approved.approved_content_hash
        summary["approved_at"] = approved.approved_at
        summary["approved_by"] = approved.approved_by
        return summary

    def _get_writer(self):
        if self.writer is not None:
            return self.writer
        return HttpDocmostWikiWriter(
            self.settings.docmost_url,
            self.settings.docmost_wiki_email,
            self.settings.docmost_wiki_password,
        )

    def publish(self, page_ids: list[str] | str, *, actor: str = "") -> dict:
        self._require_enabled()
        decisions = self._decisions(require_canonical=True)
        sources = self._canonical_sources(decisions)
        writer = self._get_writer()
        publisher = WikiPublisher(self.store, writer, self.settings)
        return publisher.publish(page_ids, canonical_sources=sources, actor=actor)

    def rollback(self, page_id: str, to_revision: int, *, actor: str = "") -> dict:
        self._require_enabled()
        writer = self._get_writer()
        publisher = WikiPublisher(self.store, writer, self.settings)
        return publisher.rollback(page_id, to_revision, actor=actor)

    def rebuild_index(self, *, actor: str = "") -> dict:
        self._require_enabled()
        writer = self._get_writer()
        publisher = WikiPublisher(self.store, writer, self.settings)
        return publisher.rebuild_index(actor=actor)

    def health(self) -> dict:
        counts = {
            "source_pages": 0,
            "canonical_sources": 0,
            "draft_pages": 0,
            "approved_pages": 0,
            "published_pages": 0,
            "items": 0,
            "citations": 0,
            "links": 0,
            "revisions": 0,
        }
        human_conflict = 0
        last_error = self.last_error
        try:
            counts = self.store.counts()
            human_conflict = sum(
                1
                for page in self.store.list_pages()
                if page.human_conflict
            )
        except Exception as exc:
            if last_error is None:
                last_error = self._safe(exc)
        return {
            "enabled": bool(self.settings.llm_wiki_enabled),
            "prompt_version": self.settings.llm_wiki_prompt_version,
            "schema_ready": bool(getattr(self.store, "schema_ready", False)),
            "counts": counts,
            "human_conflict": human_conflict,
            "credentials_configured": bool(
                self.settings.docmost_wiki_email
                and self.settings.docmost_wiki_password
            ),
            "last_error": last_error,
        }
