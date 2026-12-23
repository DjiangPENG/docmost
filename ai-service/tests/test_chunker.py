from app.rag.chunker import chunk_page
from app.rag.models import PageDoc


def test_chunks_carry_bookmark_paths_and_respect_size():
    content = (
        "# 概述\n"
        + "这是概述内容。" * 20
        + "\n## 安装\n"
        + "安装步骤说明。" * 10
        + "\n### 配置\n"
        + "配置项说明。"
    )
    page = PageDoc(id="p1", title="第 6 天 Milvus", content=content)
    chunks = chunk_page(page)
    assert chunks
    paths = {c.section_path for c in chunks}
    assert any(p == "第 6 天 Milvus › 概述" for p in paths)
    assert any(p == "第 6 天 Milvus › 概述 › 安装 › 配置" for p in paths)
    assert all(len(c.text) <= 600 for c in chunks)


def test_long_paragraph_splits_on_sentence_boundaries():
    sentence = "这是一个包含中文标点的完整句子。"
    page = PageDoc(id="p1", title="页面", content=sentence * 100)
    chunks = chunk_page(page)
    assert len(chunks) > 1
    assert all(len(c.text) <= 600 for c in chunks)
    assert all(c.text.endswith("。") for c in chunks)


def test_page_without_headings_still_chunks():
    page = PageDoc(id="p1", title="纯文本文档", content="只有普通段落文本。")
    chunks = chunk_page(page)
    assert len(chunks) == 1
    assert chunks[0].section_path == "纯文本文档"
    assert chunks[0].text == "只有普通段落文本。"
