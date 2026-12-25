import copy
import json
import sys
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).parent))

from test_wiki_phase2 import (  # noqa: E402
    FakeLLM,
    _api_app,
    _settings,
    _source_content,
    _sources,
    _valid_source_summary_payload,
    _valid_synthesis_payload,
    _write_canonical,
    make_token,
)

from app.main import create_app  # noqa: E402
from app.rag import DocumentIndex, PageDoc  # noqa: E402
from app.links import LinkGraph, LinkPage  # noqa: E402
from app.sessions import MemorySessionStore  # noqa: E402
from app.wiki.errors import (  # noqa: E402
    AuditBlockedError,
    DocmostWikiError,
    HumanConflictError,
    PublishError,
    WikiCredentialsError,
    WikiRootNotFoundError,
)
from app.wiki.publisher import HttpDocmostWikiWriter, WikiPublisher  # noqa: E402
from app.wiki.render import (  # noqa: E402
    draft_to_markdown,
    prose_signature,
    render_prosemirror,
)
from app.wiki.rules import draft_content_hash, parse_draft_payload  # noqa: E402
from app.wiki.service import WikiService  # noqa: E402
from app.wiki.store import MemoryWikiStore, WikiPage  # noqa: E402


def _empty_doc():
    return {"type": "doc", "content": [{"type": "paragraph", "content": []}]}


def _normalize_docmost_content(content):
    """Simulate Docmost parseDocumentJson adding non-semantic attrs."""
    if isinstance(content, list):
        return [_normalize_docmost_content(item) for item in content]
    if not isinstance(content, dict):
        return content
    result = copy.deepcopy(content)
    node_type = result.get("type")
    if node_type in ("paragraph", "heading", "blockquote") and isinstance(
        result.get("attrs"), dict
    ):
        result["attrs"].setdefault("textAlign", None)
    elif node_type == "paragraph":
        result["attrs"] = {"textAlign": None}
    if isinstance(result.get("content"), list):
        result["content"] = _normalize_docmost_content(result["content"])
    return result


class FakeDocmostWikiWriter:
    creator_id = "wiki-user"

    def __init__(self):
        self.space_id = "space-1"
        self.space_slug = "general"
        self.root_id = "root-1"
        self.root_title = "Wiki 知识库"
        self.pages = {
            self.root_id: {
                "id": self.root_id,
                "title": self.root_title,
                "slugId": "root-slug",
                "spaceId": self.space_id,
                "parentPageId": None,
                "content": {
                    "type": "doc",
                    "content": [
                        {
                            "type": "paragraph",
                            "content": [{"type": "text", "text": "初始目录"}],
                        }
                    ],
                },
            }
        }
        self.calls = []
        self.has_root = True
        self.fail_readback_after_write_ids = set()
        self.fail_update_once_ids = set()
        self.fail_create_once = False
        self._pending_corrupt_id = None
        self._seq = 0

    def find_root(self, space_slug, root_title):
        self.calls.append(("find_root", space_slug, root_title))
        if not self.has_root:
            raise WikiRootNotFoundError(
                "未找到 Wiki 知识库根页面，请先在目标空间创建并授权专用账号"
            )
        return {
            "id": self.root_id,
            "title": self.root_title,
            "slugId": "root-slug",
            "spaceId": self.space_id,
            "parentPageId": None,
        }

    def get_page(self, page_id):
        self.calls.append(("get_page", page_id))
        page = self.pages.get(page_id)
        if page is None:
            return None
        result = copy.deepcopy(page)
        if self._pending_corrupt_id == page_id:
            self._pending_corrupt_id = None
            result["content"]["content"].append(
                {
                    "type": "paragraph",
                    "content": [{"type": "text", "text": "回读差异"}],
                }
            )
        return result

    def create_page(self, space_id, parent_page_id, title, content):
        self.calls.append(
            ("create_page", space_id, parent_page_id, title, copy.deepcopy(content))
        )
        if self.fail_create_once:
            self.fail_create_once = False
            raise DocmostWikiError("injected create failure")
        self._seq += 1
        page_id = f"doc-{self._seq}"
        page = {
            "id": page_id,
            "title": title,
            "slugId": f"slug-{self._seq}",
            "spaceId": space_id,
            "parentPageId": parent_page_id,
            "content": _normalize_docmost_content(content),
        }
        self.pages[page_id] = page
        if page_id in self.fail_readback_after_write_ids:
            self.fail_readback_after_write_ids.discard(page_id)
            self._pending_corrupt_id = page_id
        return copy.deepcopy(page)

    def update_page(self, page_id, title, content):
        self.calls.append(("update_page", page_id, title, copy.deepcopy(content)))
        if page_id in self.fail_update_once_ids:
            self.fail_update_once_ids.discard(page_id)
            raise DocmostWikiError("injected update failure")
        if page_id not in self.pages:
            raise DocmostWikiError("page not found")
        self.pages[page_id]["title"] = title
        self.pages[page_id]["content"] = _normalize_docmost_content(content)
        if page_id in self.fail_readback_after_write_ids:
            self.fail_readback_after_write_ids.discard(page_id)
            self._pending_corrupt_id = page_id
        return copy.deepcopy(self.pages[page_id])

    def delete_page(self, page_id):
        self.calls.append(("delete_page", page_id))
        self.pages.pop(page_id, None)

    def write_calls(self):
        return [call for call in self.calls if call[0] in ("create_page", "update_page", "delete_page")]


def _publish_service(tmp_path, writer, *, llm=None, sources=None, **settings_overrides):
    from test_wiki_phase2 import _service

    service, store, page_sources = _service(
        tmp_path,
        writer=writer,
        llm=llm or FakeLLM([]),
        sources=sources,
        **settings_overrides,
    )
    return service, store, page_sources


def _import_and_approve(service, payload, actor="reviewer"):
    imported = service.import_draft(payload)
    service.approve_draft(imported["id"], actor=actor)
    return imported["id"]


def _seed_approved(store, payload):
    page = parse_draft_payload(payload)
    created = store.create_draft(page)
    store.approve_draft(created.id, draft_content_hash(created), "tester")
    return created.id


def _walk_mentions(node, output):
    if isinstance(node, dict):
        if node.get("type") == "mention":
            output.append(node)
        for child in node.get("content") or []:
            _walk_mentions(child, output)
    elif isinstance(node, list):
        for child in node:
            _walk_mentions(child, output)


def _find_page(writer, doc_id):
    return writer.pages[doc_id]


def test_render_prosemirror_mentions_signature_and_markdown():
    payload = _valid_synthesis_payload(
        links=[
            {"kind": "wiki", "target_slug": "docker-target", "label": "相关 Wiki"},
            {"kind": "source", "target_page_id": "s1", "label": "Docker 来源"},
        ]
    )
    page = parse_draft_payload(payload)
    sources = {source.id: source for source in _sources()[:2]}
    targets = {
        "docker-target": {
            "page_id": "doc-target",
            "slug_id": "slug-target",
            "label": "目标 Wiki",
        }
    }
    content = render_prosemirror(
        page, source_pages=sources, wiki_targets=targets, creator_id="wiki-user"
    )
    assert content["type"] == "doc"
    headings = [
        node["content"][0]["text"]
        for node in content["content"]
        if node.get("type") == "heading"
    ]
    assert headings == ["概述", "实践", "相关页面"]
    mentions = []
    _walk_mentions(content, mentions)
    assert len(mentions) == 6  # 4 citations + 2 links
    for node in mentions:
        attrs = node["attrs"]
        assert attrs["entityType"] == "page"
        assert attrs["entityId"] and attrs["slugId"] and attrs["label"]
        assert attrs["creatorId"] == "wiki-user"
    citation_mentions = mentions[:4]
    assert {m["attrs"]["entityId"] for m in citation_mentions} == {"s1", "s2"}
    assert {m["attrs"]["slugId"] for m in citation_mentions} == {
        "slug-s1",
        "slug-s2",
    }
    assert {m["attrs"]["label"] for m in citation_mentions} == {
        "Docker 基础",
        "Kubernetes 编排",
    }
    wiki_link_mention = mentions[4]
    assert wiki_link_mention["attrs"]["entityId"] == "doc-target"
    assert wiki_link_mention["attrs"]["slugId"] == "slug-target"
    assert wiki_link_mention["attrs"]["label"] == "相关 Wiki"
    source_link_mention = mentions[5]
    assert source_link_mention["attrs"]["entityId"] == "s1"
    assert source_link_mention["attrs"]["label"] == "Docker 来源"

    blockquotes = [
        node for node in content["content"] if node.get("type") == "blockquote"
    ]
    assert len(blockquotes) == 4
    assert "Docker 是一个容器化平台" in json.dumps(blockquotes[0], ensure_ascii=False)

    sig = prose_signature(content)
    extra_attrs = copy.deepcopy(content)
    for node in extra_attrs["content"]:
        if node.get("type") == "paragraph":
            node.setdefault("attrs", {})["textAlign"] = "left"
    assert prose_signature(extra_attrs) == sig
    altered = copy.deepcopy(content)
    altered["content"][1]["content"][0]["text"] = "changed"
    assert prose_signature(altered) != sig
    mention_altered = copy.deepcopy(content)
    for node in mention_altered["content"]:
        if node.get("type") == "paragraph":
            node["attrs"] = {"extra": "ignored"}
            break
    assert prose_signature(mention_altered) == sig
    mention_label_changed = copy.deepcopy(content)
    for node in mention_label_changed["content"]:
        if node.get("type") == "paragraph" and node.get("content"):
            for child in node["content"]:
                if child.get("type") == "mention":
                    child["attrs"]["label"] = "changed"
                    break
    assert prose_signature(mention_label_changed) != sig

    markdown = draft_to_markdown(page, source_pages=sources)
    assert markdown.startswith("# Docker 与 Kubernetes")
    assert "## 概述" in markdown
    assert "Docker 是容器化平台" in markdown
    assert "Docker 是一个容器化平台" in markdown
    assert "Docker 基础" in markdown
    assert "## 相关页面" in markdown


def test_publish_new_page_success_and_index_rebuild(tmp_path):
    writer = FakeDocmostWikiWriter()
    service, store, _ = _publish_service(tmp_path, writer)
    page_id = _import_and_approve(service, _valid_synthesis_payload())
    result = service.publish([page_id], actor="admin@example.com")

    assert result["status"] == "published"
    assert result["published"][0]["page_id"] == page_id
    doc_id = result["published"][0]["docmost_page_id"]
    assert doc_id.startswith("doc-")
    assert result["published"][0]["docmost_slug_id"].startswith("slug-")
    assert result["index"]["updated"] is True
    assert result["index"]["page_id"] == "root-1"
    assert result["index"]["pages"] == 1

    create_calls = [c for c in writer.calls if c[0] == "create_page"]
    assert len(create_calls) == 1
    assert create_calls[0][1] == "space-1"
    assert create_calls[0][2] == "root-1"
    assert create_calls[0][3] == "Docker 与 Kubernetes"
    assert create_calls[0][4]["type"] == "doc"
    assert (
        writer.pages[doc_id]["parentPageId"] == "root-1"
    )
    mentions = []
    _walk_mentions(writer.pages[doc_id]["content"], mentions)
    assert len(mentions) == 4
    assert all(m["attrs"]["creatorId"] == "wiki-user" for m in mentions)

    stored = store.get_page(page_id)
    assert stored.status == "published"
    assert stored.docmost_page_id == doc_id
    assert stored.docmost_space_id == "space-1"
    assert stored.docmost_slug_id == writer.pages[doc_id]["slugId"]
    assert stored.published_content_hash == prose_signature(
        writer.pages[doc_id]["content"]
    )
    assert stored.published_at is not None
    revisions = store.list_revisions(page_id)
    assert len(revisions) == 1
    rev = revisions[0]
    assert rev.event == "publish" and rev.status == "succeeded"
    assert rev.content_revision == stored.revision
    assert rev.before_snapshot == {"exists": False}
    assert rev.after_snapshot["id"] == doc_id
    assert rev.draft_snapshot["title"] == "Docker 与 Kubernetes"
    assert rev.created_by == "admin@example.com"

    root_content = writer.pages["root-1"]["content"]
    root_mentions = []
    _walk_mentions(root_content, root_mentions)
    assert len(root_mentions) == 1
    attrs = root_mentions[0]["attrs"]
    assert attrs["entityId"] == doc_id
    assert attrs["slugId"] == stored.docmost_slug_id
    assert attrs["label"] == "Docker 与 Kubernetes"
    assert attrs["creatorId"] == "wiki-user"
    root_updates = [c for c in writer.calls if c[0] == "update_page" and c[1] == "root-1"]
    assert len(root_updates) == 1

    # Publishing v2 with identical slug/title keeps index signature unchanged -> skip root write
    v2_payload = _valid_synthesis_payload(summary="更新后的摘要，标题与 slug 不变。")
    service.revise_draft(page_id, v2_payload)
    service.approve_draft(page_id, actor="reviewer")
    result2 = service.publish([page_id], actor="admin@example.com")
    assert result2["index"]["updated"] is False
    root_updates = [c for c in writer.calls if c[0] == "update_page" and c[1] == "root-1"]
    assert len(root_updates) == 1
    assert store.get_page(page_id).revision == 2


def test_publish_batch_topological_order_mentions_and_cycle_rejected(tmp_path):
    writer = FakeDocmostWikiWriter()
    service, store, _ = _publish_service(tmp_path, writer)
    beta_payload = _valid_synthesis_payload(
        title="Beta 编排",
        slug="beta-entity",
        page_type="entity",
    )
    alpha_payload = _valid_synthesis_payload(
        title="Alpha 概念",
        slug="alpha-concept",
        page_type="concept",
        links=[
            {"kind": "wiki", "target_slug": "beta-entity", "label": "Beta 页面"}
        ],
    )
    beta_id = _import_and_approve(service, beta_payload)
    alpha_id = _import_and_approve(service, alpha_payload)

    result = service.publish([alpha_id, beta_id], actor="admin")
    assert result["status"] == "published"
    create_calls = [c for c in writer.calls if c[0] == "create_page"]
    assert [c[3] for c in create_calls] == ["Beta 编排", "Alpha 概念"]
    alpha_doc = store.get_page(alpha_id).docmost_page_id
    beta_doc = store.get_page(beta_id).docmost_page_id
    store_alpha = store.get_page(alpha_id)
    store_beta = store.get_page(beta_id)
    alpha_mentions = []
    _walk_mentions(writer.pages[alpha_doc]["content"], alpha_mentions)
    beta_mentions = [m for m in alpha_mentions if m["attrs"]["entityId"] == beta_doc]
    assert len(beta_mentions) == 1
    assert beta_mentions[0]["attrs"]["slugId"] == store_beta.docmost_slug_id
    assert beta_mentions[0]["attrs"]["label"] == "Beta 页面"
    assert beta_mentions[0]["attrs"]["creatorId"] == "wiki-user"
    index_mentions = []
    _walk_mentions(writer.pages["root-1"]["content"], index_mentions)
    assert [m["attrs"]["label"] for m in index_mentions] == ["Alpha 概念", "Beta 编排"]

    cycle_writer = FakeDocmostWikiWriter()
    cycle_service, cycle_store, _ = _publish_service(tmp_path, cycle_writer)
    cycle_a = _valid_synthesis_payload(
        slug="cycle-a",
        title="Cycle A",
        links=[{"kind": "wiki", "target_slug": "cycle-b"}],
    )
    cycle_b = _valid_synthesis_payload(
        slug="cycle-b",
        title="Cycle B",
        links=[{"kind": "wiki", "target_slug": "cycle-a"}],
    )
    cyc_a_id = _seed_approved(cycle_store, cycle_a)
    cyc_b_id = _seed_approved(cycle_store, cycle_b)
    with pytest.raises(PublishError, match="循环"):
        cycle_service.publish([cyc_a_id, cyc_b_id], actor="admin")
    assert cycle_writer.calls == []
    assert cycle_store.get_page(cyc_a_id).status == "approved"
    assert cycle_store.get_page(cyc_b_id).status == "approved"


def test_publish_rejects_unapproved_hash_mismatch_audit_failure_and_credentials(tmp_path):
    writer = FakeDocmostWikiWriter()
    service, store, _ = _publish_service(tmp_path, writer)
    imported = service.import_draft(_valid_synthesis_payload())
    with pytest.raises(PublishError, match="尚未批准"):
        service.publish([imported["id"]], actor="admin")
    assert writer.write_calls() == []

    service.approve_draft(imported["id"], actor="reviewer")
    stored = store.get_page(imported["id"])
    tampered = copy.deepcopy(stored)
    tampered.title = "被篡改的标题"
    store.restore_page(tampered)
    with pytest.raises(PublishError, match="批准哈希"):
        service.publish([imported["id"]], actor="admin")
    assert writer.write_calls() == []

    bad_link_payload = _valid_synthesis_payload(
        slug="bad-link",
        links=[{"kind": "wiki", "target_slug": "missing-target"}],
    )
    bad_id = _seed_approved(store, bad_link_payload)
    with pytest.raises(AuditBlockedError):
        service.publish([bad_id], actor="admin")
    assert writer.write_calls() == []

    no_creds_writer = FakeDocmostWikiWriter()
    no_creds_service, no_creds_store, _ = _publish_service(
        tmp_path,
        no_creds_writer,
        docmost_wiki_email="",
        docmost_wiki_password="",
    )
    no_creds_id = _import_and_approve(no_creds_service, _valid_synthesis_payload())
    with pytest.raises(WikiCredentialsError):
        no_creds_service.publish([no_creds_id], actor="admin")
    assert no_creds_writer.calls == []

    missing_root_writer = FakeDocmostWikiWriter()
    missing_root_writer.has_root = False
    root_service, root_store, _ = _publish_service(tmp_path, missing_root_writer)
    root_id = _import_and_approve(root_service, _valid_synthesis_payload())
    with pytest.raises(WikiRootNotFoundError):
        root_service.publish([root_id], actor="admin")
    assert missing_root_writer.write_calls() == []


def test_publish_readback_failure_auto_restores_new_and_existing_pages(tmp_path):
    writer = FakeDocmostWikiWriter()
    service, store, _ = _publish_service(tmp_path, writer)
    page_id = _import_and_approve(service, _valid_synthesis_payload())
    writer.fail_readback_after_write_ids.add("doc-1")
    with pytest.raises(PublishError, match="回读"):
        service.publish([page_id], actor="admin")

    assert "doc-1" not in writer.pages
    delete_calls = [c for c in writer.calls if c[0] == "delete_page"]
    assert ("delete_page", "doc-1") in delete_calls
    stored = store.get_page(page_id)
    assert stored.status == "approved"
    assert stored.docmost_page_id == ""
    failed_revisions = store.list_revisions(page_id)
    assert len(failed_revisions) == 1
    assert failed_revisions[0].status == "failed"
    assert failed_revisions[0].before_snapshot == {"exists": False}
    assert failed_revisions[0].error
    root_updates = [c for c in writer.calls if c[0] == "update_page" and c[1] == "root-1"]
    assert root_updates == []

    # Successful publish v1, then update v2 whose readback fails -> restore v1
    writer2 = FakeDocmostWikiWriter()
    service2, store2, _ = _publish_service(tmp_path, writer2)
    page_id2 = _import_and_approve(service2, _valid_synthesis_payload())
    service2.publish([page_id2], actor="admin")
    doc_id = store2.get_page(page_id2).docmost_page_id
    v1_sig = prose_signature(writer2.pages[doc_id]["content"])
    v1_title = writer2.pages[doc_id]["title"]
    service2.revise_draft(
        page_id2, _valid_synthesis_payload(title="Docker 与 Kubernetes v2")
    )
    service2.approve_draft(page_id2, actor="reviewer")
    writer2.fail_readback_after_write_ids.add(doc_id)
    with pytest.raises(PublishError, match="回读"):
        service2.publish([page_id2], actor="admin")

    assert writer2.pages[doc_id]["title"] == v1_title
    assert prose_signature(writer2.pages[doc_id]["content"]) == v1_sig
    stored2 = store2.get_page(page_id2)
    assert stored2.status == "approved"
    assert stored2.title == "Docker 与 Kubernetes v2"
    assert stored2.published_content_hash == v1_sig
    revs2 = store2.list_revisions(page_id2)
    assert revs2[-1].status == "failed"
    assert revs2[-1].content_revision == 2
    assert revs2[-1].error

    # Update raising once -> failed revision, store remains approved, restore attempted
    writer2.fail_update_once_ids.add(doc_id)
    with pytest.raises(PublishError, match="injected update failure"):
        service2.publish([page_id2], actor="admin")
    assert writer2.pages[doc_id]["title"] == v1_title
    assert store2.get_page(page_id2).status == "approved"
    assert store2.list_revisions(page_id2)[-1].status == "failed"

    # New page create writes then readback failure deletes; create failure leaves no page
    writer3 = FakeDocmostWikiWriter()
    service3, store3, _ = _publish_service(tmp_path, writer3)
    page_id3 = _import_and_approve(service3, _valid_synthesis_payload())
    writer3.fail_create_once = True
    with pytest.raises(PublishError, match="injected create failure"):
        service3.publish([page_id3], actor="admin")
    assert store3.get_page(page_id3).status == "approved"
    assert store3.list_revisions(page_id3)[-1].status == "failed"
    assert [c for c in writer3.calls if c[0] == "create_page"]
    assert not [c for c in writer3.calls if c[0] == "delete_page"]


def test_publish_batch_failure_restores_previously_created_pages(tmp_path):
    writer = FakeDocmostWikiWriter()
    service, store, _ = _publish_service(tmp_path, writer)
    prior_id = _import_and_approve(
        service,
        _valid_synthesis_payload(slug="alpha-prior", title="Alpha Prior"),
    )
    failing_id = _import_and_approve(
        service,
        _valid_synthesis_payload(slug="beta-fail", title="Beta Fail"),
    )
    writer.fail_readback_after_write_ids.add("doc-2")
    with pytest.raises(PublishError, match="回读"):
        service.publish([prior_id, failing_id], actor="admin")

    assert "doc-1" not in writer.pages
    assert "doc-2" not in writer.pages
    assert ("delete_page", "doc-1") in writer.calls
    assert ("delete_page", "doc-2") in writer.calls
    assert store.get_page(prior_id).status == "approved"
    assert store.get_page(prior_id).docmost_page_id == ""
    assert store.get_page(failing_id).status == "approved"
    assert store.get_page(failing_id).docmost_page_id == ""
    failed = [r for r in store.list_revisions(failing_id) if r.status == "failed"]
    assert len(failed) == 1


def test_human_conflict_detection_blocks_publish_and_rollback(tmp_path):
    writer = FakeDocmostWikiWriter()
    service, store, _ = _publish_service(tmp_path, writer)
    page_id = _import_and_approve(service, _valid_synthesis_payload())
    service.publish([page_id], actor="admin")
    doc_id = store.get_page(page_id).docmost_page_id
    # Simulate manual edit in Docmost
    writer.pages[doc_id]["content"]["content"].append(
        {
            "type": "paragraph",
            "content": [{"type": "text", "text": "人工编辑内容"}],
        }
    )
    edited_content = copy.deepcopy(writer.pages[doc_id]["content"])
    edited_title = writer.pages[doc_id]["title"]

    service.revise_draft(
        page_id, _valid_synthesis_payload(title="Docker 与 Kubernetes v2")
    )
    service.approve_draft(page_id, actor="reviewer")
    before_writes = len(writer.write_calls())
    with pytest.raises(HumanConflictError):
        service.publish([page_id], actor="admin")
    assert len(writer.write_calls()) == before_writes
    assert writer.pages[doc_id]["title"] == edited_title
    assert writer.pages[doc_id]["content"] == edited_content
    stored = store.get_page(page_id)
    assert stored.human_edited is True
    assert stored.human_conflict is True
    assert stored.status == "approved"

    # Rollback conflict detection (fresh page with v1/v2 published, then human edit)
    writer2 = FakeDocmostWikiWriter()
    service2, store2, _ = _publish_service(tmp_path, writer2)
    page2 = _import_and_approve(service2, _valid_synthesis_payload())
    service2.publish([page2], actor="admin")
    doc2 = store2.get_page(page2).docmost_page_id
    service2.revise_draft(
        page2, _valid_synthesis_payload(title="Docker 与 Kubernetes v2")
    )
    service2.approve_draft(page2, actor="reviewer")
    service2.publish([page2], actor="admin")
    writer2.pages[doc2]["content"]["content"].append(
        {
            "type": "paragraph",
            "content": [{"type": "text", "text": "人工编辑 v2"}],
        }
    )
    before_writes2 = len(writer2.write_calls())
    with pytest.raises(HumanConflictError):
        service2.rollback(page2, 1, actor="admin")
    assert len(writer2.write_calls()) == before_writes2
    assert store2.get_page(page2).human_conflict is True
    assert store2.get_page(page2).status == "published"
    assert store2.get_page(page2).title == "Docker 与 Kubernetes v2"


def test_publish_v1_v2_v3_rollback_v1_and_rollback_failure_restores(tmp_path):
    writer = FakeDocmostWikiWriter()
    service, store, _ = _publish_service(tmp_path, writer)
    page_id = _import_and_approve(
        service,
        _valid_synthesis_payload(slug="docker-synthesis", title="Docker 综合 v1"),
    )
    result1 = service.publish([page_id], actor="admin")
    doc_id = result1["published"][0]["docmost_page_id"]
    v1_content = copy.deepcopy(writer.pages[doc_id]["content"])
    v1_sig = prose_signature(v1_content)
    v1_title = writer.pages[doc_id]["title"]

    service.revise_draft(
        page_id,
        _valid_synthesis_payload(
            slug="docker-synthesis",
            title="Docker 综合 v2",
            summary="v2 摘要。",
        ),
    )
    service.approve_draft(page_id, actor="reviewer")
    result2 = service.publish([page_id], actor="admin")
    assert result2["index"]["updated"] is True
    v2_content = copy.deepcopy(writer.pages[doc_id]["content"])
    v2_sig = prose_signature(v2_content)
    assert v2_sig != v1_sig

    root_index_mentions = []
    _walk_mentions(writer.pages["root-1"]["content"], root_index_mentions)
    assert root_index_mentions[0]["attrs"]["label"] == "Docker 综合 v2"

    # v3 same title/slug: index content unchanged -> root write skipped
    service.revise_draft(
        page_id,
        _valid_synthesis_payload(
            slug="docker-synthesis",
            title="Docker 综合 v2",
            summary="v3 摘要，标题与 slug 保持不变。",
        ),
    )
    service.approve_draft(page_id, actor="reviewer")
    result3 = service.publish([page_id], actor="admin")
    assert result3["index"]["updated"] is False
    v3_content = copy.deepcopy(writer.pages[doc_id]["content"])
    v3_sig = prose_signature(v3_content)
    assert v3_sig != v2_sig

    # Rollback to v1
    rollback_result = service.rollback(page_id, 1, actor="admin")
    assert rollback_result["status"] == "published"
    assert rollback_result["to_revision"] == 1
    assert rollback_result["revision"] == 4
    assert writer.pages[doc_id]["title"] == v1_title
    assert prose_signature(writer.pages[doc_id]["content"]) == v1_sig
    restored = store.get_page(page_id)
    assert restored.status == "published"
    assert restored.title == v1_title
    assert restored.revision == 4
    assert restored.published_content_hash == v1_sig
    assert restored.approved_content_hash == ""
    revisions = store.list_revisions(page_id)
    last = revisions[-1]
    assert last.event == "rollback"
    assert last.status == "succeeded"
    assert last.content_revision == 1
    assert last.target_revision == 3
    assert prose_signature(last.before_snapshot["content"]) == v3_sig
    assert prose_signature(last.after_snapshot["content"]) == v1_sig
    assert last.draft_snapshot["title"] == "Docker 综合 v1"
    root_mentions = []
    _walk_mentions(writer.pages["root-1"]["content"], root_mentions)
    assert root_mentions[0]["attrs"]["label"] == "Docker 综合 v1"

    # Rollback failure restores pre-rollback Docmost content and store stays v1 published
    service.revise_draft(
        page_id,
        _valid_synthesis_payload(
            slug="docker-synthesis",
            title="Docker 综合 v4",
            summary="v4 摘要。",
        ),
    )
    service.approve_draft(page_id, actor="reviewer")
    service.publish([page_id], actor="admin")
    before_rollback_content = copy.deepcopy(writer.pages[doc_id]["content"])
    before_rollback_sig = prose_signature(before_rollback_content)
    before_rollback_page = store.get_page(page_id)
    writer.fail_readback_after_write_ids.add(doc_id)
    with pytest.raises(PublishError, match="回读"):
        service.rollback(page_id, 1, actor="admin")
    assert prose_signature(writer.pages[doc_id]["content"]) == before_rollback_sig
    after_failed = store.get_page(page_id)
    assert after_failed.status == before_rollback_page.status
    assert after_failed.title == before_rollback_page.title
    assert after_failed.published_content_hash == before_rollback_page.published_content_hash
    failed = store.list_revisions(page_id)[-1]
    assert failed.event == "rollback"
    assert failed.status == "failed"
    assert failed.content_revision == 1
    assert failed.error


def test_index_rebuild_failure_restores_root_and_published_batch(tmp_path):
    writer = FakeDocmostWikiWriter()
    service, store, _ = _publish_service(tmp_path, writer)
    page_id = _import_and_approve(service, _valid_synthesis_payload())
    initial_root_sig = prose_signature(writer.pages["root-1"]["content"])
    writer.fail_readback_after_write_ids.add("root-1")
    with pytest.raises(PublishError, match="index"):
        service.publish([page_id], actor="admin")
    assert prose_signature(writer.pages["root-1"]["content"]) == initial_root_sig
    assert "doc-1" not in writer.pages
    stored = store.get_page(page_id)
    assert stored.status == "approved"
    assert stored.docmost_page_id == ""
    root_updates = [
        c for c in writer.calls if c[0] == "update_page" and c[1] == "root-1"
    ]
    # first update writes index, restore writes original content
    assert len(root_updates) == 2


def test_draft_workflow_isolated_from_docmost_index_link_graph_and_sources(tmp_path):
    writer = FakeDocmostWikiWriter()
    index = DocumentIndex()
    index.rebuild(
        [
            PageDoc(
                id="p1",
                title="索引中的源页",
                content="独立检索内容，不包含草稿标题。",
                workspace_id="w1",
                space_id="space1",
                url="/s/general/p/s1",
            )
        ]
    )
    link_graph = LinkGraph()
    link_graph.rebuild(
        [
            LinkPage(
                id="p1",
                title="索引中的源页",
                slug_id="s1",
                space_id="space1",
                space_slug="general",
                workspace_id="w1",
            )
        ]
    )
    llm = FakeLLM([_valid_source_summary_payload()])
    sources = _sources()
    source_snapshot = copy.deepcopy(sources)
    canonical = _write_canonical(tmp_path)
    store = MemoryWikiStore()
    service = WikiService(
        _settings(),
        store=store,
        source_provider=lambda: list(sources),
        llm=llm,
        writer=writer,
        canonical_path=str(canonical),
    )
    app = create_app(
        settings=service.settings,
        role_resolver=lambda uid, wid: "owner",
        index=index,
        link_graph=link_graph,
        session_store=MemorySessionStore(),
        canonical_path=str(canonical),
        wiki_service=service,
        wiki_canonical_path=str(canonical),
    )
    client = TestClient(app)
    token = make_token(sub="u1", email="admin@example.com")
    headers = {"Authorization": f"Bearer {token}"}
    index_before = index.health.chunk_count
    links_before = link_graph.health_dict()

    generated = client.post(
        "/ai/wiki/generate",
        json={"source_page_id": "s1"},
        headers=headers,
    )
    assert generated.status_code == 200
    page_id = generated.json()["id"]
    assert client.post(f"/ai/wiki/drafts/{page_id}/audit", headers=headers).status_code == 200
    assert client.post(f"/ai/wiki/drafts/{page_id}/approve", headers=headers).status_code == 200

    assert writer.calls == []
    assert index.health.chunk_count == index_before
    assert index.search("Docker 基础摘要") == []
    assert index.search("容器镜像让应用交付保持一致") == []
    assert link_graph.health_dict()["pages"] == links_before["pages"]
    assert link_graph.health_dict()["edges"] == links_before["edges"]
    assert sources == source_snapshot
    assert store.get_page(page_id).status == "approved"
    assert store.get_page(page_id).docmost_page_id == ""


def test_admin_api_publish_and_rollback_success(tmp_path):
    writer = FakeDocmostWikiWriter()
    app, service, store = _api_app(tmp_path, writer=writer)
    client = TestClient(app)
    token = make_token(sub="u1", email="admin@example.com")
    headers = {"Authorization": f"Bearer {token}"}

    imported = client.post(
        "/ai/wiki/import",
        json={"draft": _valid_source_summary_payload()},
        headers=headers,
    )
    assert imported.status_code == 200
    page_id = imported.json()["id"]
    assert client.post(f"/ai/wiki/drafts/{page_id}/approve", headers=headers).status_code == 200
    publish_resp = client.post(
        "/ai/wiki/publish",
        json={"page_ids": [page_id]},
        headers=headers,
    )
    assert publish_resp.status_code == 200
    publish_body = publish_resp.json()
    assert publish_body["status"] == "published"
    assert publish_body["published"][0]["page_id"] == page_id
    assert publish_body["published"][0]["docmost_page_id"].startswith("doc-")
    assert publish_body["index"]["updated"] is True
    doc_id = publish_body["published"][0]["docmost_page_id"]
    v1_title = writer.pages[doc_id]["title"]

    assert client.post(
        f"/ai/wiki/drafts/{page_id}/revise",
        json=_valid_source_summary_payload(title="Docker 基础摘要 v2"),
        headers=headers,
    ).status_code == 200
    assert client.post(f"/ai/wiki/drafts/{page_id}/approve", headers=headers).status_code == 200
    publish2 = client.post(
        "/ai/wiki/publish",
        json={"page_id": page_id},
        headers=headers,
    )
    assert publish2.status_code == 200
    assert writer.pages[doc_id]["title"] == "Docker 基础摘要 v2"

    rollback_resp = client.post(
        f"/ai/wiki/drafts/{page_id}/rollback",
        json={"to_revision": 1},
        headers=headers,
    )
    assert rollback_resp.status_code == 200
    rollback_body = rollback_resp.json()
    assert rollback_body["status"] == "published"
    assert rollback_body["to_revision"] == 1
    assert writer.pages[doc_id]["title"] == v1_title
    assert store.get_page(page_id).status == "published"

    # Error mapping: unapproved page publish -> 400, missing page -> 404
    imported2 = client.post(
        "/ai/wiki/import",
        json={"draft": _valid_synthesis_payload()},
        headers=headers,
    )
    unapproved_id = imported2.json()["id"]
    assert (
        client.post(
            "/ai/wiki/publish",
            json={"page_ids": [unapproved_id]},
            headers=headers,
        ).status_code
        == 400
    )
    assert (
        client.post(
            "/ai/wiki/publish",
            json={"page_ids": ["does-not-exist"]},
            headers=headers,
        ).status_code
        == 404
    )
    assert (
        client.post(
            "/ai/wiki/drafts/does-not-exist/rollback",
            json={"to_revision": 1},
            headers=headers,
        ).status_code
        == 404
    )


def test_http_docmost_wiki_writer_login_root_crud_retry_and_errors(monkeypatch):
    requests = []
    state = {"login_count": 0, "token": "", "info_401_once": False}

    class FakeResponse:
        def __init__(self, status=200, payload=None, headers=None):
            self.status_code = status
            self._payload = payload
            self.headers = httpx.Headers(headers or {})

        def json(self):
            if self._payload is None:
                return {}
            return self._payload

        @property
        def text(self):
            return json.dumps(self._payload or {})

    def fake_post(url, headers=None, json=None, timeout=None):
        requests.append(
            {
                "url": url,
                "headers": dict(headers or {}),
                "json": copy.deepcopy(json),
                "timeout": timeout,
            }
        )
        path = url.split("http://docmost:3000", 1)[-1]
        if path == "/api/auth/login":
            state["login_count"] += 1
            token = f"token-{state['login_count']}"
            state["token"] = token
            return FakeResponse(
                200,
                headers={"set-cookie": f"authToken={token}; Path=/; HttpOnly"},
            )
        if path == "/api/users/me":
            assert headers["authorization"] == f"Bearer {state['token']}"
            return FakeResponse(200, {"data": {"user": {"id": "wiki-user"}}})
        if path == "/api/spaces":
            return FakeResponse(
                200,
                {"data": {"items": [{"id": "space-1", "slug": "general"}]}},
            )
        if path == "/api/pages/sidebar-pages":
            return FakeResponse(
                200,
                {
                    "data": {
                        "items": [
                            {
                                "id": "root-1",
                                "title": "Wiki 知识库",
                                "parentPageId": None,
                                "spaceId": "space-1",
                                "slugId": "root-slug",
                            }
                        ]
                    }
                },
            )
        if path == "/api/pages/info":
            if json.get("pageId") == "missing":
                return FakeResponse(404, {"error": "not found"})
            if state["info_401_once"]:
                state["info_401_once"] = False
                return FakeResponse(401, {"error": "expired"})
            return FakeResponse(
                200,
                {
                    "data": {
                        "id": json["pageId"],
                        "title": "Updated",
                        "slugId": "slug-x",
                        "spaceId": "space-1",
                        "content": {"type": "doc", "content": []},
                    }
                },
            )
        if path == "/api/pages/create":
            return FakeResponse(
                200,
                {
                    "data": {
                        "id": "doc-new",
                        "title": json["title"],
                        "slugId": "slug-new",
                        "spaceId": json["spaceId"],
                        "content": json["content"],
                    }
                },
            )
        if path == "/api/pages/update":
            return FakeResponse(
                200,
                {
                    "data": {
                        "id": json["pageId"],
                        "title": json["title"],
                        "slugId": "slug-x",
                        "spaceId": "space-1",
                        "content": json["content"],
                    }
                },
            )
        if path == "/api/pages/delete":
            return FakeResponse(200, {"data": {}})
        if path == "/api/pages/fail":
            return FakeResponse(500, {"error": "secret token-1"})
        raise AssertionError(f"unexpected path {path}")

    monkeypatch.setattr(httpx, "post", fake_post)
    writer = HttpDocmostWikiWriter(
        "http://docmost:3000/", "wiki@example.com", "super-secret-pass"
    )
    root = writer.find_root("general", "Wiki 知识库")
    assert root["id"] == "root-1"
    assert writer.creator_id == "wiki-user"
    login_req = next(r for r in requests if r["url"].endswith("/api/auth/login"))
    assert login_req["json"] == {
        "email": "wiki@example.com",
        "password": "super-secret-pass",
    }
    api_requests = [
        r
        for r in requests
        if not r["url"].endswith("/api/auth/login")
        and not r["url"].endswith("/api/users/me")
    ]
    assert api_requests
    for request in api_requests:
        assert request["headers"]["authorization"] == "Bearer token-1"
        assert request["headers"]["cookie"] == "authToken=token-1"
    spaces_req = next(r for r in requests if r["url"].endswith("/api/spaces"))
    assert spaces_req["json"] == {"limit": 100}
    sidebar_req = next(
        r for r in requests if r["url"].endswith("/api/pages/sidebar-pages")
    )
    assert sidebar_req["json"] == {"spaceId": "space-1", "limit": 100}

    assert writer.get_page("missing") is None
    page = writer.get_page("doc-1")
    assert page["id"] == "doc-1"
    info_req = [r for r in requests if r["url"].endswith("/api/pages/info")][-1]
    assert info_req["json"] == {"pageId": "doc-1", "format": "json"}

    content = {"type": "doc", "content": []}
    created = writer.create_page("space-1", "root-1", "标题", content)
    assert created["id"] == "doc-new"
    create_req = next(r for r in requests if r["url"].endswith("/api/pages/create"))
    assert create_req["json"] == {
        "spaceId": "space-1",
        "parentPageId": "root-1",
        "title": "标题",
        "content": content,
        "format": "json",
    }
    updated = writer.update_page("doc-1", "新标题", content)
    assert updated["id"] == "doc-1"
    update_req = next(r for r in requests if r["url"].endswith("/api/pages/update"))
    assert update_req["json"] == {
        "pageId": "doc-1",
        "title": "新标题",
        "content": content,
        "format": "json",
        "operation": "replace",
    }
    writer.delete_page("doc-1")
    delete_req = next(r for r in requests if r["url"].endswith("/api/pages/delete"))
    assert delete_req["json"] == {"pageId": "doc-1", "permanentlyDelete": False}

    # 401 triggers one re-login and retry
    state["info_401_once"] = True
    assert writer.get_page("doc-2")["id"] == "doc-2"
    assert state["login_count"] == 2
    assert state["token"] == "token-2"

    # HTTP errors never leak password or session tokens
    with pytest.raises(DocmostWikiError) as excinfo:
        writer._post("/api/pages/fail", {})
    message = str(excinfo.value)
    assert "super-secret-pass" not in message
    assert "token-2" not in message
    assert "token-1" not in message

    # Login failure also sanitized
    def fail_login(url, headers=None, json=None, timeout=None):
        requests.append({"url": url, "headers": headers, "json": json, "timeout": timeout})
        return FakeResponse(401, {"error": "bad super-secret-pass"})

    monkeypatch.setattr(httpx, "post", fail_login)
    failing = HttpDocmostWikiWriter(
        "http://docmost:3000", "wiki@example.com", "super-secret-pass"
    )
    with pytest.raises(DocmostWikiError) as login_exc:
        failing._login()
    assert "super-secret-pass" not in str(login_exc.value)
    assert "bad" not in str(login_exc.value)

    # Root missing guidance
    state["login_count"] = 0
    state["token"] = ""
    state["info_401_once"] = False

    def no_root_post(url, headers=None, json=None, timeout=None):
        requests.append({"url": url, "headers": headers, "json": json, "timeout": timeout})
        path = url.split("http://docmost:3000", 1)[-1]
        if path == "/api/auth/login":
            return FakeResponse(200, headers={"set-cookie": "authToken=tok-root; Path=/"})
        if path == "/api/users/me":
            return FakeResponse(200, {"data": {"user": {"id": "wiki-user"}}})
        if path == "/api/spaces":
            return FakeResponse(
                200, {"data": {"items": [{"id": "space-1", "slug": "general"}]}}
            )
        if path == "/api/pages/sidebar-pages":
            return FakeResponse(200, {"data": {"items": []}})
        raise AssertionError(path)

    monkeypatch.setattr(httpx, "post", no_root_post)
    writer_no_root = HttpDocmostWikiWriter(
        "http://docmost:3000", "wiki@example.com", "super-secret-pass"
    )
    with pytest.raises(WikiRootNotFoundError) as root_exc:
        writer_no_root.find_root("general", "Wiki 知识库")
    assert "Wiki 知识库" in str(root_exc.value) or "根页面" in str(root_exc.value)
    assert "super-secret-pass" not in str(root_exc.value)
    assert "tok-root" not in str(root_exc.value)
