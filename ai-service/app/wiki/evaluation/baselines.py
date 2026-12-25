from __future__ import annotations

import hashlib
import math
from collections import Counter, defaultdict

from ...rag.chunker import chunk_page
from ...rag.index import DocumentIndex
from ...rag.models import SearchHit
from ...rag.tokenizer import tokenize
from .schemas import SUPPORTED_BASELINES

HASH_DIM = 256
BASELINE_IDS = tuple(SUPPORTED_BASELINES)


def _hash_terms(terms: list[str]) -> dict[int, float]:
    counts = Counter(terms)
    vector: dict[int, float] = defaultdict(float)
    for token, count in counts.items():
        digest = hashlib.blake2b(token.encode("utf-8"), digest_size=8).digest()
        value = int.from_bytes(digest, "big")
        index = value % HASH_DIM
        sign = 1.0 if (value >> 8) & 1 else -1.0
        vector[index] += sign * float(count)
    norm = math.sqrt(sum(component * component for component in vector.values()))
    if norm:
        for key in list(vector):
            vector[key] /= norm
    return dict(vector)


def _cosine(left: dict[int, float], right: dict[int, float]) -> float:
    if len(left) > len(right):
        left, right = right, left
    return sum(value * right.get(key, 0.0) for key, value in left.items())


class HashEmbeddingIndex:
    """Deterministic in-memory feature-hash cosine retriever; no vector DB."""

    def __init__(self, source_docs):
        self.chunks = []
        for page in sorted(source_docs, key=lambda item: item.id):
            self.chunks.extend(chunk_page(page))
        self._vectors = [_hash_terms(tokenize(chunk.text)) for chunk in self.chunks]

    def search(
        self,
        query: str,
        top_k: int = 8,
        *,
        max_per_page: int = 3,
    ) -> list[SearchHit]:
        if top_k <= 0 or not self.chunks:
            return []
        query_vector = _hash_terms(tokenize(query))
        if not query_vector:
            return []
        candidates: list[tuple[float, int]] = []
        for idx, vector in enumerate(self._vectors):
            score = _cosine(query_vector, vector)
            if score > 0:
                candidates.append((score, idx))
        candidates.sort(key=lambda item: (-item[0], item[1]))
        hits: list[SearchHit] = []
        per_page: dict[str, int] = defaultdict(int)
        seen: set[tuple[str, str, str]] = set()
        for score, idx in candidates:
            chunk = self.chunks[idx]
            if per_page[chunk.page_id] >= max_per_page:
                continue
            key = (chunk.page_id, chunk.section_path, chunk.text)
            if key in seen:
                continue
            seen.add(key)
            per_page[chunk.page_id] += 1
            hits.append(
                SearchHit(
                    page_id=chunk.page_id,
                    title=chunk.title,
                    section_path=chunk.section_path,
                    url=chunk.url,
                    text=chunk.text,
                    score=float(score),
                    source="local",
                    workspace_id=chunk.workspace_id,
                    space_id=chunk.space_id,
                )
            )
            if len(hits) >= top_k:
                break
        return hits


def lexical_search(
    query: str,
    source_index: DocumentIndex,
    *,
    top_k: int = 8,
    max_per_page: int = 3,
) -> list[SearchHit]:
    return source_index.search(
        query,
        top_k=top_k,
        max_per_page=max_per_page,
        native_search=None,
        related_provider=None,
    )


def format_extractive_answer(hit: SearchHit, max_chars: int = 4000) -> str:
    label = hit.section_path or hit.title or "source"
    citation = f"[{label}]({hit.url})" if hit.url else label
    body = (hit.text or "").strip()
    prefix = citation + ("\n" if body else "")
    remaining = max(0, max_chars - len(prefix))
    return (prefix + body[:remaining])[:max_chars]


def baseline_search(
    baseline_id: str,
    query: str,
    *,
    source_index: DocumentIndex,
    source_docs,
    top_k: int = 8,
    hash_index: HashEmbeddingIndex | None = None,
) -> list[SearchHit]:
    if baseline_id == "lexical_top1":
        return lexical_search(query, source_index, top_k=top_k)
    if baseline_id == "hash_embedding_top1":
        index = hash_index or HashEmbeddingIndex(source_docs)
        return index.search(query, top_k=top_k)
    raise ValueError(f"unsupported baseline: {baseline_id}")


def baseline_answer(
    baseline_id: str,
    hits: list[SearchHit],
    *,
    max_chars: int = 4000,
) -> str:
    if baseline_id not in BASELINE_IDS:
        raise ValueError(f"unsupported baseline: {baseline_id}")
    if not hits:
        return ""
    return format_extractive_answer(hits[0], max_chars=max_chars)
