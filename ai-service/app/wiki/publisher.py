import copy
import re
import time
from typing import Any, Protocol

from .errors import (
    AuditBlockedError,
    DocmostWikiError,
    HumanConflictError,
    PublishError,
    ReadbackMismatchError,
    WikiCredentialsError,
    WikiNotFoundError,
    WikiRootNotFoundError,
    sanitize_error_text,
)
from .render import build_index_content, prose_signature, render_prosemirror
from .rules import draft_content_hash, validate_draft
from .sources import SourcePage
from .store import (
    DraftCitation,
    DraftLink,
    WikiPage,
    WikiRevision,
    WikiStore,
    page_from_draft_snapshot,
    page_to_draft_snapshot,
)


class DocmostWikiWriter(Protocol):
    @property
    def creator_id(self) -> str: ...
    def find_root(self, space_slug: str, root_title: str) -> dict: ...
    def get_page(self, page_id: str) -> dict | None: ...
    def create_page(
        self, space_id: str, parent_page_id: str, title: str, content: dict
    ) -> dict: ...
    def update_page(self, page_id: str, title: str, content: dict) -> dict: ...
    def delete_page(self, page_id: str) -> None: ...


def _field(page: dict | None, *names: str, default: str = "") -> str:
    if not isinstance(page, dict):
        return default
    for name in names:
        value = page.get(name)
        if value is not None and value != "":
            return str(value)
    return default


def _snapshot(page: dict | None) -> dict:
    if page is None:
        return {"exists": False}
    content = page.get("content")
    return {
        "id": _field(page, "id"),
        "title": _field(page, "title"),
        "slugId": _field(page, "slugId", "slug_id"),
        "spaceId": _field(page, "spaceId", "space_id"),
        "content": content if content is not None else {"type": "doc", "content": []},
    }


def _snapshot_exists(snapshot: dict | None) -> bool:
    if not isinstance(snapshot, dict):
        return False
    if "exists" in snapshot:
        return bool(snapshot.get("exists"))
    return bool(snapshot.get("id"))


class WikiPublisher:
    def __init__(self, store: WikiStore, writer: DocmostWikiWriter, settings):
        self.store = store
        self.writer = writer
        self.settings = settings

    def _secrets(self) -> tuple[str, ...]:
        return (
            self.settings.docmost_wiki_password,
            self.settings.docmost_wiki_email,
        )

    def _safe(self, value) -> str:
        return sanitize_error_text(value, self._secrets())

    def _require_credentials(self) -> None:
        if not self.settings.docmost_wiki_email or not self.settings.docmost_wiki_password:
            raise WikiCredentialsError(
                "Wiki 专用账号凭据未配置（DOCMOST_WIKI_EMAIL/DOCMOST_WIKI_PASSWORD）"
            )

    def _creator(self) -> str:
        try:
            return str(self.writer.creator_id or "")
        except Exception as exc:
            raise DocmostWikiError(self._safe(f"无法获取 Wiki 专用账号标识: {exc}")) from exc

    def _roots(self) -> dict:
        try:
            root = self.writer.find_root(
                self.settings.llm_wiki_space, self.settings.llm_wiki_root_title
            )
        except WikiRootNotFoundError:
            raise
        except Exception as exc:
            raise DocmostWikiError(self._safe(f"无法定位 Wiki 根页面: {exc}")) from exc
        if not isinstance(root, dict) or not _field(root, "id"):
            raise WikiRootNotFoundError(
                "未找到 Wiki 知识库根页面，请先在目标空间创建并授权专用账号"
            )
        return root

    def _restore_snapshot(self, snapshot: dict) -> None:
        page_id = _field(snapshot, "id")
        if not page_id:
            raise PublishError("restore snapshot missing page id")
        content = snapshot.get("content") or {"type": "doc", "content": []}
        self.writer.update_page(page_id, _field(snapshot, "title"), content)
        readback = self.writer.get_page(page_id)
        if readback is None:
            raise ReadbackMismatchError("restore readback missing page")
        if prose_signature(readback.get("content")) != prose_signature(content):
            raise ReadbackMismatchError("restore readback signature mismatch")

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

    def _topological_order(self, pages: list[WikiPage]) -> list[WikiPage]:
        by_slug: dict[str, WikiPage] = {}
        for page in pages:
            if page.slug in by_slug:
                raise PublishError(f"发布批次中存在重复 slug: {page.slug}")
            by_slug[page.slug] = page
        dependencies: dict[str, set[str]] = {}
        for page in pages:
            deps: set[str] = set()
            for link in page.links:
                if link.kind != "wiki":
                    continue
                target = by_slug.get(link.target_slug)
                if target is not None and target.id != page.id:
                    deps.add(target.id)
            dependencies[page.id] = deps
        ordered: list[WikiPage] = []
        emitted: set[str] = set()
        while len(ordered) < len(pages):
            ready = [
                page
                for page in pages
                if page.id not in emitted and dependencies[page.id] <= emitted
            ]
            if not ready:
                raise PublishError("发布批次存在循环 Wiki 链接依赖，已拒绝写入")
            ready.sort(key=lambda page: (page.slug, page.title, page.id))
            chosen = ready[0]
            ordered.append(chosen)
            emitted.add(chosen.id)
        return ordered

    def _target_map(self) -> dict[str, dict]:
        targets: dict[str, dict] = {}
        for wiki_page in self.store.list_pages(status="published"):
            if wiki_page.docmost_page_id:
                targets[wiki_page.slug] = {
                    "page_id": wiki_page.docmost_page_id,
                    "slug_id": wiki_page.docmost_slug_id,
                    "label": wiki_page.title,
                }
        return targets

    def _rebuild_index(self, *, creator_id: str, root: dict | None = None) -> dict:
        published = self.store.list_pages(status="published")
        expected = build_index_content(published, creator_id=creator_id)
        expected_sig = prose_signature(expected)
        root = root or self._roots()
        root_id = _field(root, "id")
        current = self.writer.get_page(root_id)
        if current is None:
            raise PublishError("Wiki 根页面不存在，无法重建 index")
        current_sig = prose_signature(current.get("content"))
        if current_sig == expected_sig:
            return {
                "updated": False,
                "page_id": root_id,
                "signature": expected_sig,
                "pages": len([p for p in published if p.page_type != "index"]),
            }
        before = _snapshot(current)
        title = _field(current, "title") or self.settings.llm_wiki_root_title
        try:
            self.writer.update_page(root_id, title, expected)
            readback = self.writer.get_page(root_id)
            if readback is None:
                raise ReadbackMismatchError("index readback missing root page")
            if prose_signature(readback.get("content")) != expected_sig:
                raise ReadbackMismatchError("index readback signature mismatch")
            return {
                "updated": True,
                "page_id": root_id,
                "signature": expected_sig,
                "pages": len([p for p in published if p.page_type != "index"]),
            }
        except Exception as exc:
            restore_error = None
            try:
                self._restore_snapshot(before)
            except Exception as restore_exc:
                restore_error = self._safe(restore_exc)
            message = self._safe(f"index 重建失败: {exc}")
            if restore_error:
                message += f"; root restore failed: {restore_error}"
            raise PublishError(message) from exc

    def rebuild_index(self, *, actor: str = "") -> dict:
        self._require_credentials()
        root = self._roots()
        creator_id = self._creator()
        result = self._rebuild_index(creator_id=creator_id, root=root)
        result["actor"] = actor
        return result

    def _publish_one(
        self,
        page: WikiPage,
        *,
        root_id: str,
        space_id: str,
        targets: dict[str, dict],
        sources: dict[str, SourcePage],
        creator_id: str,
        actor: str,
        now: float,
    ) -> dict:
        before_snapshot = None
        created_id = ""
        try:
            current = None
            if page.docmost_page_id:
                current = self.writer.get_page(page.docmost_page_id)
                if current is None:
                    raise PublishError(
                        f"Wiki 页面在 Docmost 中不存在: {page.docmost_page_id}"
                    )
                current_space = _field(current, "spaceId", "space_id")
                if current_space and space_id and current_space != space_id:
                    raise PublishError("Wiki 页面不在目标空间的 Wiki 子树内")
                if page.docmost_page_id == root_id:
                    raise PublishError("不允许覆盖 Wiki 根页面")
                parent_page_id = _field(current, "parentPageId", "parent_page_id")
                if parent_page_id and parent_page_id != root_id:
                    raise PublishError("Wiki 页面不在 Wiki 知识库根页面子树内")
                if page.human_conflict:
                    raise HumanConflictError(
                        "检测到人工编辑冲突标记，已拒绝覆盖 Docmost 页面"
                    )
                if page.published_content_hash:
                    current_sig = prose_signature(current.get("content"))
                    if current_sig != page.published_content_hash:
                        self.store.set_human_conflict(page.id, True, True)
                        raise HumanConflictError(
                            "检测到 Docmost 页面被人工编辑，已拒绝覆盖并标记冲突"
                        )
                else:
                    self.store.set_human_conflict(page.id, True, True)
                    raise HumanConflictError(
                        "已发布页面缺少上次发布签名，已拒绝覆盖并标记冲突"
                    )

            content = render_prosemirror(
                page,
                source_pages=sources,
                wiki_targets=targets,
                creator_id=creator_id,
            )
            expected_sig = prose_signature(content)
            before_snapshot = _snapshot(current) if current is not None else {"exists": False}

            if current is not None:
                docmost_page_id = page.docmost_page_id
                self.writer.update_page(docmost_page_id, page.title, content)
            else:
                created = self.writer.create_page(
                    space_id, root_id, page.title, content
                )
                docmost_page_id = _field(created, "id")
                if not docmost_page_id:
                    raise PublishError("Docmost 创建页面未返回页面标识")
                created_id = docmost_page_id

            readback = self.writer.get_page(docmost_page_id)
            if readback is None:
                raise ReadbackMismatchError("写后回读未找到页面")
            readback_sig = prose_signature(readback.get("content"))
            if readback_sig != expected_sig:
                raise ReadbackMismatchError("写后回读内容签名与预期不一致")
            readback_title = _field(readback, "title")
            if readback_title and readback_title != page.title:
                raise ReadbackMismatchError("写后回读标题与预期不一致")
            slug_id = _field(readback, "slugId", "slug_id") or page.docmost_slug_id
            readback_space = _field(readback, "spaceId", "space_id") or space_id
            after_snapshot = _snapshot(readback)

            updated_page = self.store.mark_published(
                page.id,
                docmost_page_id,
                slug_id,
                readback_space,
                readback_sig,
                now=now,
            )
            self.store.add_revision(
                WikiRevision(
                    id="",
                    wiki_page_id=page.id,
                    event="publish",
                    content_revision=page.revision,
                    target_revision=None,
                    status="succeeded",
                    before_snapshot=before_snapshot,
                    draft_snapshot=page_to_draft_snapshot(page),
                    after_snapshot=after_snapshot,
                    docmost_page_id=docmost_page_id,
                    error="",
                    created_by=actor,
                    created_at=now,
                )
            )
            return {
                "page": updated_page,
                "docmost_page_id": docmost_page_id,
                "docmost_slug_id": slug_id,
                "space_id": readback_space,
                "before_snapshot": before_snapshot,
            }
        except HumanConflictError:
            raise
        except Exception as exc:
            rollback_error = None
            if before_snapshot is not None:
                if _snapshot_exists(before_snapshot):
                    try:
                        self._restore_snapshot(before_snapshot)
                    except Exception as restore_exc:
                        rollback_error = self._safe(restore_exc)
                elif created_id:
                    try:
                        self.writer.delete_page(created_id)
                    except Exception as restore_exc:
                        rollback_error = self._safe(restore_exc)
            error_text = self._safe(exc)
            if rollback_error:
                error_text += f"; auto rollback failed: {rollback_error}"
            self.store.add_revision(
                WikiRevision(
                    id="",
                    wiki_page_id=page.id,
                    event="publish",
                    content_revision=page.revision,
                    target_revision=None,
                    status="failed",
                    before_snapshot=before_snapshot,
                    draft_snapshot=page_to_draft_snapshot(page),
                    after_snapshot=None,
                    docmost_page_id=page.docmost_page_id or created_id,
                    error=error_text,
                    created_by=actor,
                    created_at=now,
                )
            )
            if isinstance(exc, PublishError):
                raise PublishError(error_text) from exc
            raise PublishError(error_text) from exc

    def _restore_batch_pages(self, records: list[dict]) -> list[str]:
        errors: list[str] = []
        for record in reversed(records):
            before = record["before_snapshot"]
            try:
                if _snapshot_exists(before):
                    self._restore_snapshot(before)
                else:
                    self.writer.delete_page(record["docmost_page_id"])
            except Exception as exc:
                errors.append(
                    f"{record['page_id']}: {self._safe(exc)}"
                )
                continue
            try:
                original = record["original_page"]
                self.store.restore_page(original)
            except Exception as exc:
                errors.append(f"{record['page_id']}: {self._safe(exc)}")
        return errors

    def publish(
        self,
        page_ids: list[str] | str,
        *,
        canonical_sources: dict[str, SourcePage] | list[SourcePage],
        actor: str = "",
    ) -> dict:
        if isinstance(page_ids, str):
            page_ids = [page_ids]
        ids = [str(page_id) for page_id in page_ids if str(page_id)]
        if not ids:
            raise PublishError("发布批次至少需要一个 Wiki 页面")
        if len(set(ids)) != len(ids):
            raise PublishError("发布批次包含重复页面")
        if isinstance(canonical_sources, dict):
            sources = canonical_sources
        else:
            sources = {source.id: source for source in canonical_sources}
        self._require_credentials()

        pages: list[WikiPage] = []
        originals: dict[str, WikiPage] = {}
        for page_id in ids:
            page = self.store.get_page(page_id)
            if page is None:
                raise WikiNotFoundError(f"Wiki 草稿不存在: {page_id}")
            pages.append(page)
            originals[page.id] = copy.deepcopy(page)

        same_batch_slugs = {page.slug for page in pages}
        wiki_pages = self.store.list_pages()
        all_errors: list[dict] = []
        for page in pages:
            if page.status != "approved":
                raise PublishError(f"Wiki 页面尚未批准: {page.slug} ({page.status})")
            expected_hash = draft_content_hash(page)
            if page.approved_content_hash != expected_hash:
                raise PublishError(
                    f"Wiki 页面批准哈希与当前草稿不一致，请重新审计并批准: {page.slug}"
                )
            validation = validate_draft(
                page,
                sources,
                wiki_pages=wiki_pages,
                same_batch_slugs=same_batch_slugs,
            )
            self._persist_validation(page.id, validation)
            if not validation["ok"]:
                all_errors.extend(
                    [
                        {**error, "page_id": page.id, "slug": page.slug}
                        for error in validation["errors"]
                    ]
                )
        if all_errors:
            raise AuditBlockedError("发布前审计未通过", all_errors)

        ordered = self._topological_order(pages)
        root = self._roots()
        root_id = _field(root, "id")
        space_id = _field(root, "spaceId", "space_id")
        if not space_id:
            raise PublishError("Wiki 根页面缺少空间标识")
        creator_id = self._creator()
        targets = self._target_map()
        now = time.time()
        records: list[dict] = []
        try:
            for page in ordered:
                record = self._publish_one(
                    page,
                    root_id=root_id,
                    space_id=space_id,
                    targets=targets,
                    sources=sources,
                    creator_id=creator_id,
                    actor=actor,
                    now=now,
                )
                updated = record["page"]
                targets[page.slug] = {
                    "page_id": record["docmost_page_id"],
                    "slug_id": record["docmost_slug_id"],
                    "label": updated.title,
                }
                records.append(
                    {
                        "page_id": page.id,
                        "slug": page.slug,
                        "title": page.title,
                        "content_revision": page.revision,
                        "docmost_page_id": record["docmost_page_id"],
                        "docmost_slug_id": record["docmost_slug_id"],
                        "before_snapshot": record["before_snapshot"],
                        "original_page": originals[page.id],
                        "was_new": not bool(originals[page.id].docmost_page_id),
                    }
                )
            index_result = self._rebuild_index(creator_id=creator_id, root=root)
            return {
                "status": "published",
                "published": [
                    {
                        "page_id": record["page_id"],
                        "slug": record["slug"],
                        "title": record["title"],
                        "content_revision": record["content_revision"],
                        "docmost_page_id": record["docmost_page_id"],
                        "docmost_slug_id": record["docmost_slug_id"],
                    }
                    for record in records
                ],
                "index": index_result,
            }
        except HumanConflictError:
            self._restore_batch_pages(records)
            raise
        except Exception as exc:
            batch_errors = self._restore_batch_pages(records)
            message = self._safe(exc)
            if batch_errors:
                message += "; batch restore failed: " + "; ".join(batch_errors)
            if isinstance(exc, ReadbackMismatchError):
                raise ReadbackMismatchError(message) from exc
            if isinstance(exc, PublishError):
                raise PublishError(message) from exc
            raise PublishError(message) from exc

    def rollback(
        self,
        page_id: str,
        to_revision: int,
        *,
        canonical_sources: dict[str, SourcePage] | list[SourcePage] | None = None,
        actor: str = "",
    ) -> dict:
        self._require_credentials()
        page = self.store.get_page(page_id)
        if page is None:
            raise WikiNotFoundError(f"Wiki 页面不存在: {page_id}")
        target = self.store.find_revision(page_id, int(to_revision))
        if target is None or not target.after_snapshot or not target.draft_snapshot:
            raise PublishError(f"未找到可回滚的修订: {to_revision}")
        if target.after_snapshot.get("exists") is False:
            raise PublishError("目标修订没有可回滚的 Docmost 页面快照")
        if not page.docmost_page_id:
            raise PublishError("Wiki 页面尚未发布到 Docmost，无法回滚")

        current = self.writer.get_page(page.docmost_page_id)
        if current is None:
            raise PublishError("Wiki 页面在 Docmost 中不存在，无法回滚")
        if page.human_conflict:
            raise HumanConflictError("检测到人工编辑冲突标记，已拒绝回滚覆盖")
        if page.published_content_hash:
            current_sig = prose_signature(current.get("content"))
            if current_sig != page.published_content_hash:
                self.store.set_human_conflict(page.id, True, True)
                raise HumanConflictError(
                    "检测到 Docmost 页面被人工编辑，已拒绝回滚并标记冲突"
                )

        target_content = target.after_snapshot.get("content")
        expected_sig = prose_signature(target_content)
        target_title = (
            _field(target.after_snapshot, "title")
            or str(target.draft_snapshot.get("title") or page.title)
        )
        before_snapshot = _snapshot(current)
        old_page = copy.deepcopy(page)
        now = time.time()
        wrote = False
        readback_snapshot: dict | None = None
        try:
            self.writer.update_page(page.docmost_page_id, target_title, target_content)
            wrote = True
            readback = self.writer.get_page(page.docmost_page_id)
            if readback is None:
                raise ReadbackMismatchError("回滚后回读未找到页面")
            readback_sig = prose_signature(readback.get("content"))
            if readback_sig != expected_sig:
                raise ReadbackMismatchError("回滚后回读内容签名与目标修订不一致")
            readback_snapshot = _snapshot(readback)
            restored = page_from_draft_snapshot(old_page, target.draft_snapshot)
            restored.title = str(target.draft_snapshot.get("title") or restored.title)
            restored.status = "published"
            restored.revision = old_page.revision + 1
            restored.docmost_page_id = old_page.docmost_page_id
            restored.docmost_slug_id = _field(
                readback, "slugId", "slug_id"
            ) or old_page.docmost_slug_id
            restored.docmost_space_id = _field(
                readback, "spaceId", "space_id"
            ) or old_page.docmost_space_id
            restored.approved_content_hash = ""
            restored.approved_at = None
            restored.approved_by = ""
            restored.human_edited = False
            restored.human_conflict = False
            restored.published_content_hash = expected_sig
            restored.published_at = now
            restored.updated_at = now
            before_index = copy.deepcopy(restored)
            self.store.restore_page(restored)
        except Exception as exc:
            restore_error = None
            if wrote:
                try:
                    self._restore_snapshot(before_snapshot)
                except Exception as restore_exc:
                    restore_error = self._safe(restore_exc)
            error_text = self._safe(exc)
            if restore_error:
                error_text += f"; auto rollback failed: {restore_error}"
            self.store.add_revision(
                WikiRevision(
                    id="",
                    wiki_page_id=page_id,
                    event="rollback",
                    content_revision=int(to_revision),
                    target_revision=old_page.revision,
                    status="failed",
                    before_snapshot=before_snapshot,
                    draft_snapshot=target.draft_snapshot,
                    after_snapshot=None,
                    docmost_page_id=page.docmost_page_id,
                    error=error_text,
                    created_by=actor,
                    created_at=now,
                )
            )
            raise PublishError(error_text) from exc

        try:
            creator_id = self._creator()
            index_result = self._rebuild_index(creator_id=creator_id)
        except Exception as exc:
            restore_error = None
            try:
                self._restore_snapshot(before_snapshot)
                self.store.restore_page(old_page)
            except Exception as restore_exc:
                restore_error = self._safe(restore_exc)
            error_text = self._safe(f"回滚后 index 重建失败: {exc}")
            if restore_error:
                error_text += f"; restore failed: {restore_error}"
            self.store.restore_page(old_page)
            self.store.add_revision(
                WikiRevision(
                    id="",
                    wiki_page_id=page_id,
                    event="rollback",
                    content_revision=int(to_revision),
                    target_revision=old_page.revision,
                    status="failed",
                    before_snapshot=before_snapshot,
                    draft_snapshot=target.draft_snapshot,
                    after_snapshot=None,
                    docmost_page_id=page.docmost_page_id,
                    error=error_text,
                    created_by=actor,
                    created_at=now,
                )
            )
            raise PublishError(error_text) from exc

        self.store.add_revision(
            WikiRevision(
                id="",
                wiki_page_id=page_id,
                event="rollback",
                content_revision=int(to_revision),
                target_revision=old_page.revision,
                status="succeeded",
                before_snapshot=before_snapshot,
                draft_snapshot=target.draft_snapshot,
                after_snapshot=readback_snapshot,
                docmost_page_id=page.docmost_page_id,
                error="",
                created_by=actor,
                created_at=now,
            )
        )
        return {
            "status": "published",
            "page_id": page_id,
            "to_revision": int(to_revision),
            "revision": before_index.revision,
            "docmost_page_id": page.docmost_page_id,
            "title": before_index.title,
            "content_revision": int(to_revision),
            "index": index_result,
        }


class HttpDocmostWikiWriter:
    """Dedicated-account Docmost JSON writer limited to the Wiki subtree."""

    def __init__(
        self,
        base_url: str,
        email: str,
        password: str,
        *,
        timeout: float = 30.0,
    ):
        self.base_url = base_url.rstrip("/")
        self.email = email
        self.password = password
        self.timeout = timeout
        self._token = ""
        self._creator_id = ""
        self._space_id = ""
        self._root: dict | None = None

    def _secrets(self) -> tuple[str, ...]:
        return (self.password, self._token, self.email)

    def _safe(self, value) -> str:
        return sanitize_error_text(value, self._secrets())

    def _post_raw(self, path: str, payload: dict, *, auth: bool = True, token: str = ""):
        import httpx

        headers = {"accept": "application/json"}
        if auth:
            headers.update(
                {
                    "content-type": "application/json",
                    "authorization": f"Bearer {token or self._token}",
                    "cookie": f"authToken={token or self._token}",
                }
            )
        else:
            headers["content-type"] = "application/json"
        return httpx.post(
            f"{self.base_url}{path}",
            headers=headers,
            json=payload,
            timeout=self.timeout,
        )

    @staticmethod
    def _unwrap_response(response) -> Any:
        if response.status_code >= 400:
            raise DocmostWikiError(
                f"Docmost API error (HTTP {response.status_code})"
            )
        try:
            data = response.json()
        except Exception:
            return None
        if isinstance(data, dict) and "data" in data:
            return data.get("data")
        return data

    @staticmethod
    def _extract_token(response) -> str:
        try:
            headers = response.headers
            cookies = headers.get_list("set-cookie") if hasattr(headers, "get_list") else []
            if not cookies:
                single = headers.get("set-cookie")
                if single:
                    cookies = [single]
            for cookie in cookies:
                match = re.search(r"authToken=([^;,\s]+)", cookie)
                if match:
                    return match.group(1)
        except Exception:
            pass
        try:
            payload = response.json()
            if isinstance(payload, dict):
                for value in (
                    payload.get("token"),
                    payload.get("authToken"),
                    (payload.get("data") or {}).get("token")
                    if isinstance(payload.get("data"), dict)
                    else None,
                ):
                    if isinstance(value, str) and value:
                        return value
        except Exception:
            pass
        return ""

    def _login(self) -> None:
        try:
            response = self._post_raw(
                "/api/auth/login",
                {"email": self.email, "password": self.password},
                auth=False,
            )
        except Exception as exc:
            raise DocmostWikiError(self._safe(f"Docmost 登录请求失败: {exc}")) from exc
        if response.status_code >= 400:
            raise DocmostWikiError(
                f"Wiki 专用账号登录失败 (HTTP {response.status_code})"
            )
        token = self._extract_token(response)
        if not token:
            raise DocmostWikiError("Wiki 专用账号登录未返回会话令牌")
        self._token = token
        try:
            me_response = self._post_raw(
                "/api/users/me", {}, token=self._token
            )
            data = self._unwrap_response(me_response) or {}
            user = data.get("user") if isinstance(data, dict) else None
            if isinstance(user, dict):
                self._creator_id = str(user.get("id") or "")
        except Exception as exc:
            raise DocmostWikiError(self._safe(f"无法读取 Wiki 专用账号信息: {exc}")) from exc
        if not self._creator_id:
            raise DocmostWikiError("无法获取 Wiki 专用账号用户标识")

    def _post(self, path: str, payload: dict, *, allow_retry: bool = True) -> Any:
        if not self._token:
            self._login()
        try:
            response = self._post_raw(path, payload)
        except Exception as exc:
            raise DocmostWikiError(self._safe(f"Docmost 请求失败: {exc}")) from exc
        if response.status_code == 401 and allow_retry:
            self._token = ""
            self._login()
            response = self._post_raw(path, payload)
        return self._unwrap_response(response)

    @property
    def creator_id(self) -> str:
        if not self._token:
            self._login()
        return self._creator_id

    def _space(self, space_slug: str) -> dict:
        if self._space_id:
            return {"id": self._space_id}
        data = self._post("/api/spaces", {"limit": 100})
        items: list = []
        if isinstance(data, list):
            items = data
        elif isinstance(data, dict):
            items = data.get("items") or data.get("spaces") or []
        for item in items:
            if isinstance(item, dict) and str(item.get("slug") or "") == space_slug:
                self._space_id = str(item.get("id") or "")
                return item
        raise DocmostWikiError(f"未找到 Docmost 目标空间: {space_slug}")

    def find_root(self, space_slug: str, root_title: str) -> dict:
        space = self._space(space_slug)
        space_id = str(space.get("id") or "")
        if not space_id:
            raise DocmostWikiError(f"Docmost 目标空间缺少标识: {space_slug}")
        data = self._post(
            "/api/pages/sidebar-pages", {"spaceId": space_id, "limit": 100}
        )
        items: list = []
        if isinstance(data, list):
            items = data
        elif isinstance(data, dict):
            items = data.get("items") or data.get("children") or []
        for item in items:
            if not isinstance(item, dict):
                continue
            parent = item.get("parentPageId")
            if parent:
                continue
            if str(item.get("title") or "").strip() == root_title.strip():
                self._root = item
                return item
        raise WikiRootNotFoundError(
            "未找到 Wiki 知识库根页面，请先在目标空间创建并授权专用账号"
        )

    def get_page(self, page_id: str) -> dict | None:
        if not self._token:
            self._login()
        response = self._post_raw(
            "/api/pages/info", {"pageId": page_id, "format": "json"}
        )
        if response.status_code == 404:
            return None
        if response.status_code == 401:
            self._token = ""
            self._login()
            response = self._post_raw(
                "/api/pages/info", {"pageId": page_id, "format": "json"}
            )
            if response.status_code == 404:
                return None
        try:
            data = self._unwrap_response(response)
        except DocmostWikiError as exc:
            raise DocmostWikiError(self._safe(exc)) from exc
        return data if isinstance(data, dict) else None

    def create_page(
        self,
        space_id: str,
        parent_page_id: str,
        title: str,
        content: dict,
    ) -> dict:
        payload = {
            "spaceId": space_id,
            "parentPageId": parent_page_id,
            "title": title,
            "content": content,
            "format": "json",
        }
        data = self._post("/api/pages/create", payload)
        if not isinstance(data, dict):
            raise DocmostWikiError("Docmost 创建页面返回结构无效")
        return data

    def update_page(self, page_id: str, title: str, content: dict) -> dict:
        payload = {
            "pageId": page_id,
            "title": title,
            "content": content,
            "format": "json",
            "operation": "replace",
        }
        data = self._post("/api/pages/update", payload)
        if not isinstance(data, dict):
            raise DocmostWikiError("Docmost 更新页面返回结构无效")
        return data

    def delete_page(self, page_id: str) -> None:
        self._post(
            "/api/pages/delete",
            {"pageId": page_id, "permanentlyDelete": False},
        )
