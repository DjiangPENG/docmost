from __future__ import annotations

import copy
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .errors import EvaluationValidationError
from .schemas import (
    ARM_MODES,
    CATEGORIES_BY_KIND,
    COUNTS_BY_KIND,
    DATASET_KINDS,
    DATASET_ORIGINS,
    DEFAULT_PROTOCOL_PATH,
    JUDGE_PROMPT_VERSION,
    LEGACY_ARMS,
    MCNEMAR_METHOD,
    RUBRIC_VERSION,
    SCHEMA_VERSION,
)


def canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def sha256_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def sha256_json(value: Any) -> str:
    return sha256_text(canonical_json(value))


def sha256_file(path: str | Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(65536), b""):
            digest.update(block)
    return digest.hexdigest()


def load_json(path: str | Path) -> Any:
    with open(path, "r", encoding="utf-8") as handle:
        return json.load(handle)


def save_json(path: str | Path, value: Any) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def _now_iso() -> str:
    return (
        datetime.now(timezone.utc)
        .replace(microsecond=0)
        .isoformat()
        .replace("+00:00", "Z")
    )


def _is_nonempty_str(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _validate_ref(ref: Any, index: int, issues: list[str], item_id: str) -> None:
    if not isinstance(ref, dict):
        issues.append(f"item {item_id}: gold_refs[{index}] must be an object")
        return
    page_id = ref.get("page_id")
    wiki_page_id = ref.get("wiki_page_id")
    if not (_is_nonempty_str(page_id) or _is_nonempty_str(wiki_page_id)):
        issues.append(
            f"item {item_id}: gold_refs[{index}] needs page_id or wiki_page_id"
        )
    for key in ("page_id", "wiki_page_id", "title", "section"):
        if key in ref and ref[key] is not None and not isinstance(ref[key], str):
            issues.append(f"item {item_id}: gold_refs[{index}].{key} must be a string")


def _validate_provenance(dataset: dict, issues: list[str]) -> None:
    provenance = dataset.get("provenance")
    if not isinstance(provenance, dict):
        issues.append("provenance must be an object")
        return
    for key in ("generation", "annotation", "adjudication"):
        if not isinstance(provenance.get(key), dict):
            issues.append(f"provenance.{key} must be an object")


def _validate_annotation_records(
    item: dict,
    item_id: str,
    issues: list[str],
    *,
    minimum: int,
) -> None:
    annotations = item.get("annotations")
    if not isinstance(annotations, list) or len(annotations) < minimum:
        issues.append(
            f"item {item_id}: annotations must contain at least {minimum} record(s)"
        )
    else:
        for idx, annotation in enumerate(annotations):
            if not isinstance(annotation, dict) or not _is_nonempty_str(
                annotation.get("annotator")
            ):
                issues.append(
                    f"item {item_id}: annotations[{idx}] needs non-empty annotator"
                )
    adjudication = item.get("adjudication")
    if not isinstance(adjudication, dict):
        issues.append(f"item {item_id}: adjudication must be an object")
    else:
        if not _is_nonempty_str(adjudication.get("adjudicator")):
            issues.append(f"item {item_id}: adjudication needs non-empty adjudicator")
        if not _is_nonempty_str(adjudication.get("decision")):
            issues.append(f"item {item_id}: adjudication needs non-empty decision")


def validate_dataset(
    dataset: Any,
    protocol: dict | None = None,
) -> dict:
    issues: list[str] = []
    if not isinstance(dataset, dict):
        raise EvaluationValidationError("dataset must be a JSON object", ["dataset"])

    if dataset.get("schema_version") != SCHEMA_VERSION:
        issues.append(f"schema_version must be {SCHEMA_VERSION}")
    kind = dataset.get("dataset_kind")
    if kind not in DATASET_KINDS:
        issues.append(f"dataset_kind must be one of {DATASET_KINDS}")
    origin = dataset.get("origin")
    if origin not in DATASET_ORIGINS:
        issues.append(f"origin must be one of {DATASET_ORIGINS}")
    if not _is_nonempty_str(dataset.get("dataset_version")):
        issues.append("dataset_version must be non-empty")
    if not _is_nonempty_str(dataset.get("protocol_id")):
        issues.append("protocol_id must be non-empty")
    if not _is_nonempty_str(dataset.get("created_at")):
        issues.append("created_at must be non-empty")
    if not _is_nonempty_str(dataset.get("corpus_scope")):
        issues.append("corpus_scope must be non-empty")
    _validate_provenance(dataset, issues)

    if origin == "frozen":
        frozen_at = dataset.get("frozen_at")
        if not _is_nonempty_str(frozen_at):
            issues.append("frozen_at is required for origin=frozen")
        else:
            try:
                datetime.fromisoformat(str(frozen_at).replace("Z", "+00:00"))
            except ValueError:
                issues.append("frozen_at must be ISO-8601")

    if protocol is not None:
        if not isinstance(protocol, dict):
            issues.append("protocol must be an object")
        elif dataset.get("protocol_id") != protocol.get("protocol_id"):
            issues.append("protocol_id does not match protocol file")

    items = dataset.get("items")
    if not isinstance(items, list) or not items:
        issues.append("items must be a non-empty list")
        items = []

    allowed_categories = set()
    if kind in CATEGORIES_BY_KIND:
        allowed_categories = set(CATEGORIES_BY_KIND[kind])
    seen_ids: set[str] = set()
    category_counts: dict[str, int] = {}
    for index, item in enumerate(items):
        if not isinstance(item, dict):
            issues.append(f"items[{index}] must be an object")
            continue
        item_id = item.get("id")
        if not _is_nonempty_str(item_id):
            issues.append(f"items[{index}] needs non-empty id")
            item_id = f"#{index}"
        elif item_id in seen_ids:
            issues.append(f"duplicate item id: {item_id}")
        else:
            seen_ids.add(item_id)
        category = item.get("category")
        if category not in allowed_categories:
            issues.append(f"item {item_id}: category {category!r} is invalid for {kind}")
        else:
            category_counts[category] = category_counts.get(category, 0) + 1
        if not _is_nonempty_str(item.get("question")):
            issues.append(f"item {item_id}: question must be non-empty")
        gold_answer = item.get("gold_answer", "")
        if gold_answer is not None and not isinstance(gold_answer, str):
            issues.append(f"item {item_id}: gold_answer must be a string")
            gold_answer = ""
        gold_points = item.get("gold_points", [])
        if gold_points is None:
            gold_points = []
        if not isinstance(gold_points, list) or any(
            not isinstance(point, str) or not point.strip() for point in gold_points
        ):
            issues.append(f"item {item_id}: gold_points must be non-empty strings")
            gold_points = []
        if not str(gold_answer or "").strip() and not gold_points:
            issues.append(f"item {item_id}: gold_answer or gold_points is required")
        gold_refs = item.get("gold_refs")
        if not isinstance(gold_refs, list) or not gold_refs:
            issues.append(f"item {item_id}: gold_refs must be a non-empty list")
        else:
            for ref_idx, ref in enumerate(gold_refs):
                _validate_ref(ref, ref_idx, issues, str(item_id))
        minimum_annotations = 2 if origin in ("draft", "frozen") else 1
        _validate_annotation_records(
            item,
            str(item_id),
            issues,
            minimum=minimum_annotations,
        )

    if kind in CATEGORIES_BY_KIND and origin != "fixture":
        expected = COUNTS_BY_KIND[kind]
        total_expected = sum(expected.values())
        if len(items) != total_expected:
            issues.append(
                f"{kind} dataset must contain {total_expected} items, got {len(items)}"
            )
        for category, count in expected.items():
            actual = category_counts.get(category, 0)
            if actual != count:
                issues.append(
                    f"{kind} category {category} must contain {count} items, got {actual}"
                )
    elif kind in CATEGORIES_BY_KIND and origin == "fixture":
        for category in CATEGORIES_BY_KIND[kind]:
            if category_counts.get(category, 0) < 1:
                issues.append(f"fixture {kind} dataset needs at least one {category} item")

    if origin == "fixture" and dataset.get("frozen_at") not in (None, ""):
        issues.append("fixture dataset must not set frozen_at")

    if issues:
        raise EvaluationValidationError(
            "dataset validation failed: " + "; ".join(issues), issues
        )
    return dataset


def validate_protocol(protocol: Any) -> dict:
    issues: list[str] = []
    if not isinstance(protocol, dict):
        raise EvaluationValidationError("protocol must be a JSON object", ["protocol"])
    if protocol.get("schema_version") != SCHEMA_VERSION:
        issues.append(f"schema_version must be {SCHEMA_VERSION}")
    if not _is_nonempty_str(protocol.get("protocol_id")):
        issues.append("protocol_id must be non-empty")

    arms = protocol.get("arms")
    if not isinstance(arms, dict):
        issues.append("arms must be an object")
    else:
        for arm, expected_mode in ARM_MODES.items():
            arm_config = arms.get(arm)
            if not isinstance(arm_config, dict):
                issues.append(f"arms.{arm} must be an object")
            elif arm_config.get("query_mode") != expected_mode:
                issues.append(
                    f"arms.{arm}.query_mode must be {expected_mode!r}"
                )
    if tuple(protocol.get("legacy_arms") or ()) != LEGACY_ARMS:
        issues.append(f"legacy_arms must be {list(LEGACY_ARMS)!r}")
    top_k = protocol.get("top_k")
    if not isinstance(top_k, int) or isinstance(top_k, bool) or top_k <= 0:
        issues.append("top_k must be a positive integer")
    max_chars = protocol.get("max_answer_chars")
    if not isinstance(max_chars, int) or isinstance(max_chars, bool) or max_chars <= 0:
        issues.append("max_answer_chars must be a positive integer")
    baselines = protocol.get("baselines")
    if not isinstance(baselines, list) or any(
        not _is_nonempty_str(item) for item in baselines
    ):
        issues.append("baselines must be a list of non-empty strings")

    judge = protocol.get("judge")
    if not isinstance(judge, dict):
        issues.append("judge must be an object")
    else:
        if not _is_nonempty_str(judge.get("prompt_version")):
            issues.append("judge.prompt_version must be non-empty")
        if not _is_nonempty_str(judge.get("rubric_version")):
            issues.append("judge.rubric_version must be non-empty")
        if judge.get("provisional") is not True:
            issues.append("judge.provisional must be true")

    metrics = protocol.get("metrics")
    if not isinstance(metrics, dict):
        issues.append("metrics must be an object")
    else:
        mcnemar = metrics.get("mcnemar")
        if not isinstance(mcnemar, dict):
            issues.append("metrics.mcnemar must be an object")
        else:
            if mcnemar.get("method") != MCNEMAR_METHOD:
                issues.append(f"metrics.mcnemar.method must be {MCNEMAR_METHOD!r}")
            alpha = mcnemar.get("alpha")
            if not _is_number(alpha) or not (0 < float(alpha) < 1):
                issues.append("metrics.mcnemar.alpha must be in (0, 1)")
            comparison = mcnemar.get("primary_comparison")
            if (
                not isinstance(comparison, (list, tuple))
                or len(comparison) != 2
                or set(comparison) != {"wiki_plus_search", "search_only"}
            ):
                issues.append(
                    "metrics.mcnemar.primary_comparison must compare "
                    "wiki_plus_search and search_only"
                )

    if issues:
        raise EvaluationValidationError(
            "protocol validation failed: " + "; ".join(issues), issues
        )
    return protocol


def load_protocol(path: str | Path | None = None) -> dict:
    target = Path(path) if path else DEFAULT_PROTOCOL_PATH
    return validate_protocol(load_json(target))


def load_dataset(path: str | Path, protocol: dict | None = None) -> dict:
    return validate_dataset(load_json(path), protocol=protocol)


def dataset_counts(dataset: dict) -> dict:
    items = dataset.get("items") or []
    by_category: dict[str, int] = {}
    for item in items:
        if isinstance(item, dict):
            category = str(item.get("category") or "")
            by_category[category] = by_category.get(category, 0) + 1
    return {"total": len(items), "by_category": by_category}


def dataset_summary(dataset: dict) -> dict:
    return {
        "dataset_version": dataset.get("dataset_version", ""),
        "dataset_kind": dataset.get("dataset_kind", ""),
        "origin": dataset.get("origin", ""),
        "protocol_id": dataset.get("protocol_id", ""),
        "counts": dataset_counts(dataset),
        "corpus_scope": dataset.get("corpus_scope", ""),
    }


def dataset_hash(dataset: dict) -> str:
    return sha256_json(dataset)


def freeze_dataset(
    dataset: dict,
    *,
    version: str | None = None,
    frozen_at: str | None = None,
    protocol: dict | None = None,
) -> dict:
    if not isinstance(dataset, dict):
        raise EvaluationValidationError("dataset must be a JSON object", ["dataset"])
    draft = copy.deepcopy(dataset)
    if draft.get("origin") != "draft":
        raise EvaluationValidationError(
            "freeze only accepts origin='draft'", ["origin"]
        )
    if version is not None:
        if not _is_nonempty_str(version):
            raise EvaluationValidationError(
                "version must be non-empty", ["dataset_version"]
            )
        draft["dataset_version"] = str(version).strip()
    if not _is_nonempty_str(draft.get("dataset_version")):
        raise EvaluationValidationError(
            "dataset_version must be non-empty", ["dataset_version"]
        )
    draft["frozen_at"] = None
    validate_dataset(draft, protocol=protocol)
    draft["origin"] = "frozen"
    draft["frozen_at"] = frozen_at or _now_iso()
    validate_dataset(draft, protocol=protocol)
    return draft
