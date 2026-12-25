import math
from collections import defaultdict
from dataclasses import dataclass, replace
from typing import Callable

from .models import Chunk, SearchHit
from .tokenizer import term_frequencies, tokenize


@dataclass
class _Posting:
    chunk_idx: int
    tf: int


class Retriever:
    """In-memory BM25-style retriever with page quota and dedupe."""

    def __init__(self, chunks: list[Chunk]):
        self.chunks = list(chunks)
        self.postings: dict[str, list[_Posting]] = defaultdict(list)
        self.doc_lengths: list[int] = []
        self.term_cache: list[dict[str, int]] = []
        for idx, chunk in enumerate(self.chunks):
            tf_map = dict(term_frequencies(chunk.text))
            self.term_cache.append(tf_map)
            self.doc_lengths.append(sum(tf_map.values()))
            for term, count in tf_map.items():
                self.postings[term].append(_Posting(idx, count))
        self.avgdl = (
            sum(self.doc_lengths) / len(self.doc_lengths) if self.doc_lengths else 0.0
        )

    def _bm25_score(self, terms: list[str], idx: int) -> float:
        n_docs = len(self.chunks)
        avgdl = self.avgdl or 1.0
        dl = self.doc_lengths[idx]
        k1, b = 1.5, 0.75
        score = 0.0
        tf_map = self.term_cache[idx]
        for term in set(terms):
            tf = tf_map.get(term, 0)
            if not tf:
                continue
            df = len(self.postings.get(term, []))
            idf = math.log(1 + (n_docs - df + 0.5) / (df + 0.5))
            score += idf * (tf * (k1 + 1)) / (tf + k1 * (1 - b + b * dl / avgdl))
        return score

    def search(
        self,
        query: str,
        top_k: int = 8,
        allowed_page_ids: set[str] | None = None,
        max_per_page: int = 3,
        native_search: Callable[[str], list[dict]] | None = None,
        related_provider: Callable[[str], list[dict]] | None = None,
    ) -> list[SearchHit]:
        terms = tokenize(query)
        candidates: list[tuple[float, int]] = []
        if terms:
            candidate_indices = set()
            for term in set(terms):
                for posting in self.postings.get(term, []):
                    candidate_indices.add(posting.chunk_idx)
            for idx in candidate_indices:
                chunk = self.chunks[idx]
                if allowed_page_ids is not None and chunk.page_id not in allowed_page_ids:
                    continue
                score = self._bm25_score(terms, idx)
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
            dedupe_key = (chunk.page_id, chunk.section_path, chunk.text)
            if dedupe_key in seen:
                continue
            seen.add(dedupe_key)
            per_page[chunk.page_id] += 1
            hits.append(
                SearchHit(
                    page_id=chunk.page_id,
                    title=chunk.title,
                    section_path=chunk.section_path,
                    url=chunk.url,
                    text=chunk.text,
                    score=score,
                    source="local",
                    workspace_id=chunk.workspace_id,
                    space_id=chunk.space_id,
                )
            )
            if len(hits) >= top_k:
                break

        if native_search is not None and len(hits) < top_k:
            for item in native_search(query):
                if len(hits) >= top_k:
                    break
                page_id = item.get("page_id") or item.get("id") or ""
                if allowed_page_ids is not None and page_id not in allowed_page_ids:
                    continue
                hits.append(
                    SearchHit(
                        page_id=page_id,
                        title=item.get("title", ""),
                        section_path=item.get("section_path", item.get("title", "")),
                        url=item.get("url", ""),
                        text=item.get("text", ""),
                        score=float(item.get("score", 0.0)),
                        source="native",
                        workspace_id=item.get("workspace_id", ""),
                        space_id=item.get("space_id", ""),
                    )
                )

        if related_provider is not None:
            enriched: list[SearchHit] = []
            for hit in hits:
                try:
                    related = related_provider(hit.page_id) or []
                except Exception:
                    related = []
                if related:
                    hit = replace(hit, related=list(related))
                enriched.append(hit)
            hits = enriched
        return hits
