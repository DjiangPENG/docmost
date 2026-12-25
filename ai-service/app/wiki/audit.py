import argparse
import hashlib
import json
import os
import re
import time
from collections import defaultdict

from ..links import LinkGraph, fetch_link_pages_from_db
from ..rag import fetch_pages_from_db
from .canonical import CanonicalDecisions, load_canonical_decisions


def _normalize_title(title: str) -> str:
    return re.sub(r"\s+", " ", title or "").strip().casefold()


def _content_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def build_audit_report(
    pages,
    link_pages,
    decisions: CanonicalDecisions,
    generated_at: float | None = None,
) -> dict:
    empty_pages = []
    title_groups: dict[str, list] = defaultdict(list)
    hash_groups: dict[str, list] = defaultdict(list)
    total_chars = 0

    for page in pages:
        content = page.content or ""
        total_chars += len(content)
        if not content.strip():
            empty_pages.append({"page_id": page.id, "title": page.title})
        normalized = _normalize_title(page.title)
        if normalized:
            title_groups[normalized].append(page)
        if content.strip():
            hash_groups[_content_hash(content)].append(page)

    by_title = [
        {
            "key": key,
            "pages": [{"page_id": page.id, "title": page.title} for page in group],
        }
        for key, group in sorted(title_groups.items())
        if len(group) > 1
    ]
    by_content = [
        {
            "hash": digest,
            "pages": [{"page_id": page.id, "title": page.title} for page in group],
        }
        for digest, group in sorted(hash_groups.items())
        if len(group) > 1
    ]

    graph = LinkGraph()
    graph.rebuild(list(link_pages))

    return {
        "generated_at": time.time() if generated_at is None else generated_at,
        "pages": len(pages),
        "total_chars": total_chars,
        "empty_pages": empty_pages,
        "duplicate_candidates": {"by_title": by_title, "by_content": by_content},
        "links": graph.health_dict(),
        "canonical": decisions.to_health_dict(),
    }


def run_audit(database_url: str, canonical_path=None) -> dict:
    pages = fetch_pages_from_db(database_url)
    link_pages = fetch_link_pages_from_db(database_url)
    decisions = load_canonical_decisions(canonical_path)
    return build_audit_report(pages, link_pages, decisions)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="只读审计 Docmost 页面、重复候选与链接现状（不写库、不输出正文）"
    )
    parser.add_argument("--database-url", default=os.getenv("DATABASE_URL", ""))
    parser.add_argument("--canonical-file", default=None)
    parser.add_argument("--output", default="")
    args = parser.parse_args(argv)
    if not args.database_url:
        parser.error("--database-url 或 DATABASE_URL 必填")
    report = run_audit(args.database_url, args.canonical_file)
    text = json.dumps(report, ensure_ascii=False, indent=2)
    if args.output:
        with open(args.output, "w", encoding="utf-8") as handle:
            handle.write(text + "\n")
    else:
        print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
