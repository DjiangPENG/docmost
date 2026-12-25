import json

from app.links import (
    KINDS,
    LinkGraph,
    LinkPage,
    extract_slug_id,
    fetch_link_pages_from_db,
    parse_page_edges,
)


def _doc(*nodes):
    return {"type": "doc", "content": list(nodes)}


def _paragraph(*content):
    return {"type": "paragraph", "content": list(content)}


def _text(text, href=None):
    node = {"type": "text", "text": text}
    if href is not None:
        node["marks"] = [{"type": "link", "attrs": {"href": href}}]
    return node


def _mention(entity_type="page", entity_id="", slug_id="", label="页面"):
    attrs = {"entityType": entity_type, "label": label}
    if entity_id:
        attrs["entityId"] = entity_id
    if slug_id:
        attrs["slugId"] = slug_id
    return {"type": "mention", "attrs": attrs}


def _page(page_id, title, slug_id="", parent=None, workspace="w1", content=None):
    return LinkPage(
        id=page_id,
        title=title,
        slug_id=slug_id,
        parent_page_id=parent,
        space_id="space1",
        space_slug="general",
        workspace_id=workspace,
        content=content,
    )


def test_extract_slug_id_variants():
    assert extract_slug_id("/s/general/p/My-Page-abc123") == "abc123"
    assert extract_slug_id("https://docs.example.test/s/general/p/abc123xyz") == "abc123xyz"
    assert extract_slug_id("/p/abc123xyz") == "abc123xyz"
    assert extract_slug_id("https://example.com/docs") == ""
    assert extract_slug_id("") == ""


def test_parse_edges_four_kinds_and_filters():
    p1 = _page(
        "p1",
        "A",
        "s1",
        content=json.dumps(
            _doc(
                _paragraph(_mention("page", "p2", "s2")),
                _paragraph(_mention("user", "u1")),
                _paragraph(_mention("page", "p1", "s1")),
                _paragraph(_mention("page", "bogus-id", "s2")),
                _paragraph(_text("内部链接", "/s/general/p/B-s2")),
                _paragraph(_text("外部链接", "https://example.com/x")),
            )
        ),
    )
    p2 = _page("p2", "B", "s2", parent="p1")
    pages = {"p1": p1, "p2": p2}
    slug_index = {("w1", "s1"): "p1", ("w1", "s2"): "p2"}

    edges, dangling = parse_page_edges(p1, pages, slug_index)
    assert not dangling
    by_kind = {kind: 0 for kind in KINDS}
    for edge in edges:
        by_kind[edge.kind] += 1
    assert by_kind == {
        "hierarchy": 0,
        "mention": 2,
        "link_internal": 1,
        "link_plain": 1,
    }
    assert all(edge.source_page_id == "p1" for edge in edges)
    assert all(edge.target_page_id == "p2" for edge in edges if edge.kind != "link_plain")

    graph = LinkGraph()
    graph.rebuild([p1, p2], now=100.0)
    health = graph.health_dict()
    assert health["pages"] == 2
    assert health["edges"] == 5
    assert health["by_kind"] == {
        "hierarchy": 1,
        "mention": 2,
        "link_internal": 1,
        "link_plain": 1,
    }
    assert sum(health["by_kind"].values()) == health["edges"]
    assert health["dangling"] == 0
    assert health["zero_incoming"] == 1


def test_dangling_dedupe_and_zero_incoming():
    p1 = _page(
        "p1",
        "引用缺失页",
        "s1",
        parent="missing-parent",
        content=json.dumps(
            _doc(
                _paragraph(_mention("page", "missing-uuid")),
                _paragraph(_mention("page", "", "nosuchslug")),
                _paragraph(_text("a", "/s/general/p/Missing-missingSlug")),
                _paragraph(_text("b", "/p/goneSlug")),
                _paragraph(_text("c", "/s/general/p/also-goneSlug")),
            )
        ),
    )
    p2 = _page("p2", "孤立页", "s2")
    graph = LinkGraph()
    graph.rebuild([p1, p2])
    health = graph.health_dict()
    assert health["dangling"] == 5
    assert health["zero_incoming"] == 2
    assert health["edges"] == 5


def test_corrupt_page_is_isolated():
    p1 = _page(
        "p1",
        "A",
        "s1",
        content=json.dumps(_doc(_paragraph(_mention("page", "p2", "s2")))),
    )
    p2 = _page("p2", "损坏页", "s2", content="{not-json")
    p3 = _page("p3", "正常页", "s3", content=json.dumps(_doc(_paragraph(_text("链接", "/p/s1")))))
    graph = LinkGraph()
    graph.rebuild([p1, p2, p3])
    assert "p2" in graph.parse_errors
    assert "p1" not in graph.parse_errors
    health = graph.health_dict()
    assert health["pages"] == 3
    assert health["edges"] == 2
    assert health["error"] is None


def test_related_order_dedupe_limit_permissions_and_workspace():
    members = [_page(f"r{i}", f"相关{i}", f"rs{i}") for i in range(6)]
    center = _page("center", "中心", "center1")
    center_mentions = {}
    for member in members:
        center_mentions[member.id] = _page(
            member.id,
            member.title,
            member.slug_id,
            workspace="w1",
            content=json.dumps(
                _doc(_paragraph(_mention("page", "center", "center1")))
            ),
        )
    center = _page(
        "center",
        "中心",
        "center1",
        content=json.dumps(
            _doc(
                _paragraph(_mention("page", "r0", "rs0")),
                _paragraph(_mention("page", "r1", "rs1")),
            )
        ),
    )
    other_ws = _page(
        "other",
        "外部工作区",
        "otherSlug",
        workspace="w2",
        content=json.dumps(_doc(_paragraph(_mention("page", "center", "center1")))),
    )
    center_mentions["center"] = center
    center_mentions["other"] = other_ws
    graph = LinkGraph()
    graph.rebuild(list(center_mentions.values()))

    all_related = graph.related("center", allowed_page_ids=None, limit=5)
    assert len(all_related) == 5
    assert all(item["page_id"] != "center" and item["page_id"] != "other" for item in all_related)
    assert len({item["page_id"] for item in all_related}) == 5
    assert all_related[0]["relation"] == "incoming"
    assert all_related[0]["kind"] == "mention"
    assert all(item["url"].startswith("/s/general/p/") for item in all_related)

    filtered = graph.related("center", allowed_page_ids={"r4"}, limit=5)
    assert [item["page_id"] for item in filtered] == ["r4"]

    assert graph.related("center", allowed_page_ids=set()) == []
    assert graph.related("center", allowed_page_ids=None, limit=2) == all_related[:2]
    assert graph.related("no-such-page") == []


def test_related_dedupes_same_page_in_both_directions():
    a = _page(
        "a",
        "A",
        "sa",
        content=json.dumps(_doc(_paragraph(_mention("page", "b", "sb")))),
    )
    b = _page(
        "b",
        "B",
        "sb",
        content=json.dumps(_doc(_paragraph(_mention("page", "a", "sa")))),
    )
    graph = LinkGraph()
    graph.rebuild([a, b])
    related = graph.related("a", allowed_page_ids=None)
    assert related == [
        {
            "page_id": "b",
            "title": "B",
            "url": "/s/general/p/sb",
            "relation": "incoming",
            "kind": "mention",
        }
    ]


def test_refresh_cache_and_failure_keeps_previous_graph():
    p1 = _page("p1", "A", "s1", content=json.dumps(_doc(_paragraph(_text("x", "/p/s2")))))
    p2 = _page("p2", "B", "s2")
    calls = {"count": 0}

    def fetch():
        calls["count"] += 1
        return [p1, p2]

    graph = LinkGraph(cache_ttl=120)
    assert graph.refresh(fetch, now=1000.0) is True
    assert graph.refresh(fetch, now=1050.0) is False
    assert calls["count"] == 1

    def broken():
        raise RuntimeError("db down")

    assert graph.refresh(broken, now=1200.0) is False
    assert graph.health.error == "db down"
    assert graph.health.edges == 1
    assert graph.related("p1", allowed_page_ids=None)[0]["page_id"] == "p2"

    assert graph.refresh(fetch, now=1300.0, force=True) is True
    assert graph.health.error is None


def test_fetch_link_pages_from_db_is_read_only(monkeypatch):
    executed = []

    class FakeCursor:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def execute(self, sql, params=None):
            executed.append(sql)

        def fetchall(self):
            return [
                (
                    "p1",
                    "标题",
                    "s1",
                    None,
                    "space1",
                    "general",
                    "w1",
                    json.dumps(_doc()),
                    123.0,
                )
            ]

    class FakeConnection:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def cursor(self):
            return FakeCursor()

    monkeypatch.setattr("app.links.psycopg.connect", lambda url: FakeConnection())
    pages = fetch_link_pages_from_db("postgresql://example")
    assert len(executed) == 1
    import re

    sql = executed[0].upper()
    assert sql.strip().startswith("SELECT")
    assert not re.search(r"\b(UPDATE|INSERT|DELETE)\b", sql)
    assert pages[0].id == "p1" and pages[0].space_slug == "general"


def test_create_app_refreshes_link_graph_with_isolation(monkeypatch):
    import time

    import jwt
    from fastapi.testclient import TestClient

    from app.config import Settings
    from app.main import create_app
    from app.rag import DocumentIndex, PageDoc
    from app.sessions import MemorySessionStore

    secret = "test-secret-with-at-least-32-characters"
    pages = [
        PageDoc(
            id="p1",
            title="A",
            content="Milvus store",
            workspace_id="w1",
            space_id="s1",
            url="/s/s1/p/p1",
        )
    ]
    link_pages = [
        _page(
            "p1",
            "A",
            "s1",
            content=json.dumps(_doc(_paragraph(_text("x", "/p/s2")))),
        ),
        _page("p2", "B", "s2"),
    ]
    fail_links = {"value": False}

    def fetch_links():
        if fail_links["value"]:
            raise RuntimeError("link db down")
        return list(link_pages)

    monkeypatch.setattr("app.main.fetch_pages_from_db", lambda url: list(pages))
    monkeypatch.setattr("app.main.fetch_link_pages_from_db", lambda url: fetch_links())
    app = create_app(
        settings=Settings(app_secret=secret, database_url="postgresql://stub"),
        role_resolver=lambda uid, wid: "owner",
        index=DocumentIndex(cache_ttl=120),
        link_graph=LinkGraph(cache_ttl=120),
        session_store=MemorySessionStore(),
    )
    now = int(time.time())
    token = jwt.encode(
        {
            "sub": "admin",
            "email": "admin@example.com",
            "workspaceId": "w1",
            "type": "access",
            "iss": "Docmost",
            "iat": now,
            "exp": now + 3600,
        },
        secret,
        algorithm="HS256",
    )
    headers = {"Authorization": f"Bearer {token}"}
    with TestClient(app) as client:
        assert app.state.index.health.page_count == 1
        assert app.state.link_graph.health.pages == 2
        assert app.state.link_graph.health.edges == 1

        fail_links["value"] = True
        resp = client.post("/ai/index/refresh", headers=headers)
        assert resp.status_code == 200
        body = resp.json()
        assert body["refreshed"] is True
        assert body["links"]["error"] == "link db down"
        assert app.state.link_graph.health.edges == 1

        fail_links["value"] = False
        link_pages[0] = _page(
            "p1",
            "A",
            "s1",
            content=json.dumps(
                _doc(
                    _paragraph(_text("x", "/p/s2")),
                    _paragraph(_text("y", "https://example.com")),
                )
            ),
        )
        resp = client.post("/ai/index/refresh", headers=headers)
        assert resp.status_code == 200
        assert resp.json()["links"]["error"] is None
        assert app.state.link_graph.health.edges == 2

