from __future__ import annotations

from pathlib import Path

SCHEMA_VERSION = 1
PROTOCOL_ID = "w3-three-arm-eval-v1"
BLIND_COUNTS = {"multi_doc": 65, "single_doc": 15}
LEGACY_COUNTS = {"simple": 25, "rewrite": 18}
DATASET_KINDS = ("blind", "legacy")
DATASET_ORIGINS = ("draft", "fixture", "frozen")
BLIND_CATEGORIES = ("multi_doc", "single_doc")
LEGACY_CATEGORIES = ("simple", "rewrite")

ARM_MODES = {
    "search_only": "off",
    "wiki_plus_search": "prefer",
    "wiki_only": "wiki_only",
}
LEGACY_ARMS = ("search_only", "wiki_plus_search")
SUPPORTED_BASELINES = ("lexical_top1", "hash_embedding_top1")
OPTIONAL_BASELINES = (
    "docmost_native_search",
    "llm_query_rewrite",
    "llm_rerank",
)

JUDGE_PROMPT_VERSION = "llm-wiki-eval-judge-v1"
RUBRIC_VERSION = "eval-rubric-v1"
MCNEMAR_METHOD = "mcnemar_exact_two_sided"
DEFAULT_ALPHA = 0.05
DEFAULT_TOP_K = 8
DEFAULT_MAX_ANSWER_CHARS = 4000

DEFAULT_PROTOCOL_PATH = (
    Path(__file__).resolve().parents[1] / "data" / "evaluation" / "protocol-v1.json"
)

CATEGORIES_BY_KIND = {
    "blind": BLIND_CATEGORIES,
    "legacy": LEGACY_CATEGORIES,
}
COUNTS_BY_KIND = {
    "blind": BLIND_COUNTS,
    "legacy": LEGACY_COUNTS,
}

EXECUTION_STATUSES = ("completed", "not_executed", "skipped", "partial")
EXECUTION_MODES = ("fixture", "real")

SKIP_REASONS = (
    "eval_disabled",
    "llm_opt_in_required",
    "budget_missing",
    "missing_source_corpus",
    "snapshot_unavailable",
    "missing_published_wiki",
    "missing_llm_credentials",
    "budget_exhausted",
)
