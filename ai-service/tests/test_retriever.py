from app.rag.models import Chunk
from app.rag.retriever import Retriever


def _chunk(page_id, text, section="Section", title=None, url=None):
    return Chunk(
        page_id=page_id,
        title=title or page_id,
        section_path=f"{title or page_id} › {section}",
        text=text,
        chunk_index=0,
        url=url or f"/s/space/{page_id}",
    )


def test_space_variant_chinese_query_hits():
    chunks = [
        _chunk("p1", "第 1 天 课程介绍"),
        _chunk("p2", "第 1 天 检索升级"),
        _chunk("p3", "无关内容"),
    ]
    hits = Retriever(chunks).search("第 1 天", top_k=5)
    assert [h.page_id for h in hits[:2]] == ["p1", "p2"]


def test_length_normalization_prefers_short_precise_chunk():
    short = "Milvus 向量数据库。"
    long = "Milvus " + "这是很长的一段背景介绍文字。" * 80
    chunks = [_chunk("long", long), _chunk("short", short)]
    hits = Retriever(chunks).search("Milvus", top_k=2)
    assert hits[0].page_id == "short"


def test_page_quota_and_dedupe():
    chunks = [
        _chunk("p1", f"Milvus 特性 {i}") for i in range(5)
    ] + [_chunk("p2", "Milvus 另一页")]
    chunks.append(_chunk("p1", "Milvus 特性 0"))
    hits = Retriever(chunks).search("Milvus", top_k=10, max_per_page=3)
    assert sum(1 for h in hits if h.page_id == "p1") == 3
    assert any(h.page_id == "p2" for h in hits)
    keys = [(h.page_id, h.section_path, h.text) for h in hits]
    assert len(keys) == len(set(keys))


def test_permission_filter():
    chunks = [_chunk("p1", "Milvus"), _chunk("p2", "Milvus")]
    hits = Retriever(chunks).search("Milvus", allowed_page_ids={"p1"})
    assert [h.page_id for h in hits] == ["p1"]


def test_native_search_merged_after_local():
    chunks = [_chunk("local", "Milvus local result")]
    native = [
        {"id": "native", "title": "Native", "url": "/native", "text": "milvus"}
    ]
    hits = Retriever(chunks).search(
        "Milvus", native_search=lambda q: native
    )
    assert [h.source for h in hits] == ["local", "native"]
    assert hits[1].page_id == "native"
    assert hits[0].section_path and hits[0].url


def test_result_includes_title_path_link():
    chunks = [_chunk("p1", "Milvus", section="存储", title="数据库")]
    hit = Retriever(chunks).search("Milvus")[0]
    assert hit.title == "数据库"
    assert hit.section_path == "数据库 › 存储"
    assert hit.url == "/s/space/p1"
    assert hit.to_source()["page_id"] == "p1"
