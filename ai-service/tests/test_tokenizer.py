from app.rag.tokenizer import normalize_for_bigrams, tokenize


def test_chinese_digit_bigrams_remove_spaces():
    tokens = tokenize("第 1 天")
    assert "第1" in tokens
    assert "1天" in tokens
    assert normalize_for_bigrams("第 1 天") == "第1天"


def test_english_and_number_tokens():
    tokens = tokenize("Milvus 2026 version 3")
    assert "milvus" in tokens
    assert "2026" in tokens
    assert "version" in tokens
    assert "3" in tokens
