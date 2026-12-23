from app.rag.index import DocumentIndex
from app.rag.models import PageDoc


def test_refresh_incremental_and_delete_cleanup():
    calls = {"count": 0}
    pages = [PageDoc(id="p1", title="A", content="Milvus store")]

    def fetch():
        calls["count"] += 1
        return list(pages)

    idx = DocumentIndex(cache_ttl=120)
    assert idx.refresh(fetch, now=1000.0) is True
    assert len(idx.search("Milvus")) == 1
    # Within 120s cache window no refresh happens.
    assert idx.refresh(fetch, now=1050.0) is False
    assert calls["count"] == 1
    # After TTL, unchanged pages still work.
    assert idx.refresh(fetch, now=1200.0) is True
    pages[0] = PageDoc(id="p1", title="A", content="Milvus store updated")
    assert idx.refresh(fetch, now=1400.0) is True
    assert "updated" in idx.search("updated")[0].text
    pages.clear()
    assert idx.refresh(fetch, now=1600.0) is True
    assert idx.search("Milvus") == []
    assert idx.health.page_count == 0


def test_refresh_failure_exposes_error_and_keeps_previous_index():
    idx = DocumentIndex(cache_ttl=0)
    idx.rebuild([PageDoc(id="p1", title="A", content="Milvus")])

    def broken_fetch():
        raise RuntimeError("docmost api down")

    assert idx.refresh(broken_fetch, force=True) is False
    assert idx.health.last_error == "docmost api down"
    assert len(idx.search("Milvus")) == 1


def test_upsert_and_remove_trigger_sync_rebuild():
    idx = DocumentIndex()
    idx.rebuild([])
    idx.upsert_page(PageDoc(id="p1", title="A", content="new content"))
    assert len(idx.search("content")) == 1
    idx.remove_page("p1")
    assert idx.search("content") == []
