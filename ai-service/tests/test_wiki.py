import copy
import json
import re

import jwt
import psycopg
from fastapi.testclient import TestClient

from app.config import Settings
from app.links import LinkGraph, LinkPage
from app.main import create_app
from app.rag import DocumentIndex, PageDoc
from app.sessions import MemorySessionStore
from app.wiki import audit
from app.wiki.canonical import load_canonical_decisions

SECRET = "test-secret-with-at-least-32-characters"


def _mention_doc(target_id, slug_id):
    return json.dumps(
        {
            "type": "doc",
            "content": [
                {
                    "type": "paragraph",
                    "content": [
                        {
                            "type": "mention",
                            "attrs": {
                                "entityType": "page",
                                "entityId": target_id,
                                "slugId": slug_id,
                            },
                        }
                    ],
                }
            ],
        }
    )


def test_canonical_decisions_valid_missing_invalid(tmp_path):
    valid = tmp_path / "valid.json"
    valid.write_text(
        json.dumps(
            {
                "space": "general",
                "confirmed_at": "2026-12-20",
                "canonical": ["p1", "p2"],
                "archived": ["p3"],
                "pending_cleanup": [],
            }
        ),
        encoding="utf-8",
    )
    loaded = load_canonical_decisions(valid)
    assert loaded.loaded is True
    assert loaded.error is None
    assert loaded.confirmed_at == "2026-12-20"
    assert loaded.space == "general"
    assert loaded.counts == {"canonical": 2, "archived": 1, "pending_cleanup": 0}
    health = loaded.to_health_dict()
    assert health["loaded"] is True and health["counts"]["canonical"] == 2

    missing = load_canonical_decisions(tmp_path / "missing.json")
    assert missing.loaded is False
    assert missing.error == "missing"
    assert missing.counts == {"canonical": 0, "archived": 0, "pending_cleanup": 0}

    invalid_json = tmp_path / "invalid.json"
    invalid_json.write_text("{bad", encoding="utf-8")
    invalid = load_canonical_decisions(invalid_json)
    assert invalid.loaded is False
    assert invalid.error.startswith("invalid")

    wrong_shape = tmp_path / "shape.json"
    wrong_shape.write_text(json.dumps({"canonical": "not-a-list"}), encoding="utf-8")
    shaped = load_canonical_decisions(wrong_shape)
    assert shaped.loaded is False
    assert shaped.error.startswith("invalid")


def _health_app(tmp_path):
    canonical = tmp_path / "canonical.json"
    canonical.write_text(
        json.dumps(
            {
                "space": "general",
                "confirmed_at": "2026-12-20",
                "canonical": ["p1", "p2"],
                "archived": ["p3"],
                "pending_cleanup": [],
            }
        ),
        encoding="utf-8",
    )
    index = DocumentIndex()
    index.rebuild(
        [
            PageDoc(
                id="p1",
                title="A",
                content="Milvus",
                workspace_id="w1",
                space_id="space1",
                url="/s/general/p/s1",
            )
        ]
    )
    graph = LinkGraph()
    graph.rebuild(
        [
            LinkPage(
                id="p1",
                title="A",
                slug_id="s1",
                space_id="space1",
                space_slug="general",
                workspace_id="w1",
                content=_mention_doc("p2", "s2"),
            ),
            LinkPage(
                id="p2",
                title="B",
                slug_id="s2",
                space_id="space1",
                space_slug="general",
                workspace_id="w1",
            ),
        ]
    )
    app = create_app(
        settings=Settings(app_secret=SECRET, database_url=""),
        role_resolver=lambda uid, wid: "owner",
        index=index,
        link_graph=graph,
        session_store=MemorySessionStore(),
        canonical_path=str(canonical),
    )
    return app, index, graph, canonical


def test_healthz_success_and_legacy_endpoints_unchanged(tmp_path):
    app, index, graph, canonical = _health_app(tmp_path)
    client = TestClient(app)
    resp = client.get("/ai/healthz")
    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is True
    assert body["chunks"] == index.health.chunk_count == 1
    assert body["built"] == index.health.last_success_at
    assert body["index"] == {
        "ready": True,
        "pages": 1,
        "chunks": 1,
        "error": None,
    }
    assert body["links"]["pages"] == 2
    assert body["links"]["edges"] == 1
    assert set(body["links"]["by_kind"]) == {
        "hierarchy",
        "mention",
        "link_internal",
        "link_plain",
    }
    assert body["links"]["dangling"] == 0
    assert body["links"]["zero_incoming"] == 1
    assert body["links"]["error"] is None
    assert body["wiki"] == {
        "loaded": True,
        "space": "general",
        "confirmed_at": "2026-12-20",
        "counts": {"canonical": 2, "archived": 1, "pending_cleanup": 0},
        "path": str(canonical),
        "error": None,
    }
    assert "langfuse" in body

    for path in ("/health", "/ai/health"):
        legacy = client.get(path)
        assert legacy.status_code == 200
        old = legacy.json()
        assert set(old.keys()) == {"status", "service", "observability", "index"}
        assert old["status"] == "ok"
        assert old["service"] == "ai-service"
        assert old["index"]["pages"] == 1


def test_healthz_exposes_index_and_link_errors(tmp_path):
    app, index, graph, _ = _health_app(tmp_path)
    client = TestClient(app)
    index.health.last_error = "index db down"
    graph.health.error = "link db down"
    resp = client.get("/ai/healthz")
    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is True
    assert body["index"]["error"] == "index db down"
    assert body["links"]["error"] == "link db down"
    assert client.get("/health").status_code == 200
    assert client.get("/ai/health").status_code == 200


def test_audit_read_only_report_and_cli(tmp_path, monkeypatch):
    executed = []
    page_rows = [
        ("p1", "Intro", "hello Milvus", None, "w1", "space1", "general", "s1", 100.0),
        ("p2", " intro ", "duplicate body", None, "w1", "space1", "general", "s2", 200.0),
        ("p3", "Empty", None, None, "w1", "space1", "general", "s3", 300.0),
        ("p4", "Dup Body", "duplicate body", None, "w1", "space1", "general", "s4", 400.0),
    ]
    link_rows = [
        (
            "p1",
            "Intro",
            "s1",
            None,
            "space1",
            "general",
            "w1",
            _mention_doc("p2", "s2"),
            100.0,
        ),
        ("p2", " intro ", "s2", "p1", "space1", "general", "w1", None, 200.0),
        ("p3", "Empty", "s3", None, "space1", "general", "w1", None, 300.0),
        ("p4", "Dup Body", "s4", None, "space1", "general", "w1", None, 400.0),
    ]
    snapshot = copy.deepcopy((page_rows, link_rows))

    class FakeCursor:
        def __init__(self):
            self.sql = ""

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def execute(self, sql, params=None):
            self.sql = sql
            executed.append(sql)

        def fetchall(self):
            if "parent_page_id" in self.sql:
                return list(link_rows)
            return list(page_rows)

    class FakeConnection:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def cursor(self):
            return FakeCursor()

    monkeypatch.setattr(psycopg, "connect", lambda url: FakeConnection())

    canonical = tmp_path / "canonical.json"
    canonical.write_text(
        json.dumps(
            {
                "space": "general",
                "confirmed_at": "2026-12-20",
                "canonical": ["p1", "p2"],
                "archived": ["p3"],
                "pending_cleanup": [],
            }
        ),
        encoding="utf-8",
    )

    report = audit.run_audit("postgresql://stub", str(canonical))
    assert report["pages"] == 4
    assert report["total_chars"] == 12 + len("duplicate body") * 2
    assert [item["page_id"] for item in report["empty_pages"]] == ["p3"]
    assert report["duplicate_candidates"]["by_title"][0]["key"] == "intro"
    assert {
        item["page_id"]
        for item in report["duplicate_candidates"]["by_content"][0]["pages"]
    } == {"p2", "p4"}
    assert report["links"]["pages"] == 4
    assert report["links"]["edges"] == 2
    assert report["links"]["by_kind"]["hierarchy"] == 1
    assert report["links"]["by_kind"]["mention"] == 1
    assert report["canonical"]["loaded"] is True
    assert report["canonical"]["counts"] == {
        "canonical": 2,
        "archived": 1,
        "pending_cleanup": 0,
    }

    assert len(executed) == 2
    for sql in executed:
        upper = sql.upper()
        assert upper.strip().startswith("SELECT")
        assert not re.search(r"\b(UPDATE|INSERT|DELETE)\b", upper)
    assert (page_rows, link_rows) == snapshot
    report_text = json.dumps(report, ensure_ascii=False)
    assert "hello Milvus" not in report_text
    assert "duplicate body" not in report_text

    missing_report = audit.run_audit("postgresql://stub", str(tmp_path / "missing.json"))
    assert missing_report["canonical"]["loaded"] is False
    assert missing_report["canonical"]["error"] == "missing"

    output = tmp_path / "report.json"
    code = audit.main(
        [
            "--database-url",
            "postgresql://stub",
            "--canonical-file",
            str(canonical),
            "--output",
            str(output),
        ]
    )
    assert code == 0
    cli_report = json.loads(output.read_text(encoding="utf-8"))
    assert cli_report["pages"] == 4
