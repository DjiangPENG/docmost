from __future__ import annotations

import math
import re
from collections import Counter
from typing import Any, Iterable, Sequence

from .schemas import DEFAULT_ALPHA, MCNEMAR_METHOD

CITATION_FAILURE_CODES = (
    "missing_citation",
    "unmapped_citation",
    "unsupported_claim",
    "citation_mismatch",
    "no_result",
    "empty_answer",
    "unjudged",
)


def normalize_text(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "").strip()).casefold()


def normalize_section(value: Any) -> str:
    return normalize_text(value).lstrip("#").strip()


def _section_matches(ref_section: Any, hit_section_path: str) -> bool:
    section = normalize_section(ref_section)
    if not section:
        return True
    path = str(hit_section_path or "")
    components = [normalize_section(part) for part in re.split(r"[›>]", path)]
    full = normalize_section(path)
    return section == full or section in components


def _gold_ref_key(ref: dict) -> tuple[str, str, str]:
    return (
        str(ref.get("page_id") or "").strip(),
        str(ref.get("wiki_page_id") or "").strip(),
        normalize_section(ref.get("section")),
    )


def _ref_matches_hit(ref: dict, hit: Any) -> bool:
    page_id = str(ref.get("page_id") or "").strip()
    wiki_page_id = str(ref.get("wiki_page_id") or "").strip()
    if not page_id and not wiki_page_id:
        return False
    id_ok = False
    if page_id and str(getattr(hit, "page_id", "") or "") == page_id:
        id_ok = True
    if wiki_page_id and str(getattr(hit, "wiki_page_id", "") or "") == wiki_page_id:
        id_ok = True
    if not id_ok:
        return False
    return _section_matches(ref.get("section"), getattr(hit, "section_path", "") or "")


def gold_coverage_for_hits(
    gold_refs: Sequence[dict],
    hits: Sequence[Any],
) -> dict:
    unique_refs: list[dict] = []
    seen: set[tuple[str, str, str]] = set()
    for ref in gold_refs or []:
        if not isinstance(ref, dict):
            continue
        key = _gold_ref_key(ref)
        if key in seen:
            continue
        seen.add(key)
        unique_refs.append(ref)
    total = len(unique_refs)
    if total == 0:
        return {
            "covered": 0,
            "total": 0,
            "ratio": 0.0,
            "matched_refs": [],
        }
    matched_indices: list[int] = []
    matched_ids: list[str] = []
    for idx, ref in enumerate(unique_refs):
        if any(_ref_matches_hit(ref, hit) for hit in hits or []):
            matched_indices.append(idx)
            ref_id = str(ref.get("page_id") or ref.get("wiki_page_id") or "")
            matched_ids.append(ref_id)
    covered = len(matched_indices)
    return {
        "covered": covered,
        "total": total,
        "ratio": covered / total,
        "matched_refs": matched_ids,
    }


def normalize_record(record: dict) -> dict:
    if "ai_judge" in record or "human_adjudication" in record:
        judge = record.get("ai_judge") if isinstance(record.get("ai_judge"), dict) else {}
        gold = record.get("gold_coverage") if isinstance(record.get("gold_coverage"), dict) else {}
        failure_codes = list(judge.get("failure_codes") or [])
        citation_failures = list(record.get("citation_failures") or [])
        if not citation_failures:
            citation_failures = [
                code for code in failure_codes if code in CITATION_FAILURE_CODES
            ]
        return {
            "question_id": str(record.get("question_id") or ""),
            "status": str(record.get("status") or "error"),
            "correct": bool(judge.get("correct", False)),
            "citation_supported": bool(judge.get("citation_supported", False)),
            "unjudged": bool(judge.get("unjudged", False)),
            "gold_coverage": gold
            or {"covered": 0, "total": 0, "ratio": 0.0, "matched_refs": []},
            "failure_codes": failure_codes,
            "citation_failures": citation_failures,
        }
    failure_codes = list(record.get("failure_codes") or [])
    citation_failures = list(record.get("citation_failures") or [])
    if not citation_failures:
        citation_failures = [
            code for code in failure_codes if code in CITATION_FAILURE_CODES
        ]
    gold = record.get("gold_coverage")
    if not isinstance(gold, dict):
        gold = {"covered": 0, "total": 0, "ratio": 0.0, "matched_refs": []}
    return {
        "question_id": str(record.get("question_id") or ""),
        "status": str(record.get("status") or "error"),
        "correct": bool(record.get("correct", False)),
        "citation_supported": bool(record.get("citation_supported", False)),
        "unjudged": bool(record.get("unjudged", False)),
        "gold_coverage": gold,
        "failure_codes": failure_codes,
        "citation_failures": citation_failures,
    }


def _record_is_correct(record: dict) -> bool:
    return (
        record.get("status") == "answered"
        and not record.get("unjudged")
        and bool(record.get("correct"))
    )


def _record_citation_supported(record: dict) -> bool:
    return (
        record.get("status") == "answered"
        and not record.get("unjudged")
        and bool(record.get("citation_supported"))
    )


def aggregate_records(
    records: Iterable[dict],
    *,
    total: int | None = None,
) -> dict:
    normalized = [normalize_record(record) for record in records]
    denominator = int(total) if total is not None else len(normalized)
    if denominator < len(normalized):
        denominator = len(normalized)
    status_counts: Counter[str] = Counter()
    failure_counts: Counter[str] = Counter()
    citation_failure_counts: Counter[str] = Counter()
    correct_count = 0
    citation_supported_count = 0
    answered_count = 0
    gold_ratios: list[float] = []
    gold_covered = 0
    gold_total = 0
    for record in normalized:
        status_counts[record["status"]] += 1
        if record["status"] == "answered":
            answered_count += 1
        if _record_is_correct(record):
            correct_count += 1
        if _record_citation_supported(record):
            citation_supported_count += 1
        failure_counts.update(record["failure_codes"])
        citation_failure_counts.update(record["citation_failures"])
        gold = record["gold_coverage"]
        try:
            ratio = float(gold.get("ratio") or 0.0)
        except (TypeError, ValueError):
            ratio = 0.0
        ratio = max(0.0, min(1.0, ratio))
        gold_ratios.append(ratio)
        gold_covered += int(gold.get("covered") or 0)
        gold_total += int(gold.get("total") or 0)

    accuracy = correct_count / denominator if denominator else 0.0
    citation_rate = citation_supported_count / denominator if denominator else 0.0
    gold_sum = sum(gold_ratios)
    if len(gold_ratios) < denominator:
        gold_ratios.extend([0.0] * (denominator - len(gold_ratios)))
        gold_sum = sum(gold_ratios)
    gold_coverage = gold_sum / denominator if denominator else 0.0
    gold_micro = gold_covered / gold_total if gold_total else 0.0
    answered_accuracy = correct_count / answered_count if answered_count else 0.0
    return {
        "accuracy": accuracy,
        "correct_count": correct_count,
        "total": denominator,
        "answered_count": answered_count,
        "answered_accuracy": answered_accuracy,
        "citation_support_rate": citation_rate,
        "citation_support": citation_rate,
        "citation_supported_count": citation_supported_count,
        "citation_support_total": denominator,
        "citation_failure_counts": dict(sorted(citation_failure_counts.items())),
        "gold_coverage": gold_coverage,
        "gold_coverage_micro": gold_micro,
        "gold_refs_covered": gold_covered,
        "gold_refs_total": gold_total,
        "status_counts": dict(sorted(status_counts.items())),
        "failure_counts": dict(sorted(failure_counts.items())),
    }


def mcnemar_exact_p(b: int, c: int) -> float:
    if b < 0 or c < 0:
        raise ValueError("b and c must be non-negative integers")
    m = int(b) + int(c)
    if m == 0:
        return 1.0
    observed = abs(int(b) - m / 2.0)
    tail = 0
    for k in range(m + 1):
        if abs(k - m / 2.0) >= observed - 1e-12:
            tail += math.comb(m, k)
    return min(1.0, tail / (2**m))


def compute_mcnemar(
    pairs: Iterable[tuple[bool | None, bool | None]],
    *,
    baseline_arm: str = "search_only",
    primary_arm: str = "wiki_plus_search",
    alpha: float = DEFAULT_ALPHA,
    exploratory: bool = False,
) -> dict:
    pair_list = list(pairs)
    a = b = c = d = 0
    complete_a = complete_b = complete_c = complete_d = 0
    missing_count = 0
    for baseline_value, primary_value in pair_list:
        missing = baseline_value is None or primary_value is None
        if missing:
            missing_count += 1
        baseline_correct = bool(baseline_value)
        primary_correct = bool(primary_value)
        if baseline_correct and primary_correct:
            a += 1
        elif baseline_correct and not primary_correct:
            b += 1
        elif not baseline_correct and primary_correct:
            c += 1
        else:
            d += 1
        if not missing:
            if baseline_correct and primary_correct:
                complete_a += 1
            elif baseline_correct and not primary_correct:
                complete_b += 1
            elif not baseline_correct and primary_correct:
                complete_c += 1
            else:
                complete_d += 1

    p_value = mcnemar_exact_p(b, c)
    complete_p = mcnemar_exact_p(complete_b, complete_c)
    n = a + b + c + d
    table = {
        "both_correct": a,
        "only_search_only_correct": b,
        "only_wiki_plus_search_correct": c,
        "both_incorrect": d,
    }
    return {
        "method": MCNEMAR_METHOD,
        "comparison": f"{primary_arm}_vs_{baseline_arm}",
        "baseline_arm": baseline_arm,
        "primary_arm": primary_arm,
        "alpha": float(alpha),
        "n": n,
        "paired_sample_size": n,
        "a": a,
        "b": b,
        "c": c,
        "d": d,
        "both_correct": a,
        "only_baseline_correct": b,
        "only_primary_correct": c,
        "both_incorrect": d,
        "p_value": p_value,
        "significant": p_value < float(alpha),
        "exploratory": bool(exploratory),
        "missing_count": missing_count,
        "contingency_table": table,
        "complete_case": {
            "n": complete_a + complete_b + complete_c + complete_d,
            "a": complete_a,
            "b": complete_b,
            "c": complete_c,
            "d": complete_d,
            "p_value": complete_p,
            "significant": complete_p < float(alpha),
        },
    }


def paired_pairs_from_records(
    baseline_records: dict[str, dict],
    primary_records: dict[str, dict],
    question_ids: Sequence[str] | None = None,
) -> list[tuple[bool | None, bool | None]]:
    ids = (
        list(question_ids)
        if question_ids is not None
        else sorted(set(baseline_records) & set(primary_records))
    )
    pairs: list[tuple[bool | None, bool | None]] = []
    excluded_statuses = {"error", "not_executed", "budget_exhausted"}
    for question_id in ids:
        baseline = baseline_records.get(question_id)
        primary = primary_records.get(question_id)
        if baseline is None or primary is None:
            pairs.append((None, None))
            continue
        baseline_norm = normalize_record(baseline)
        primary_norm = normalize_record(primary)
        baseline_value: bool | None = None
        primary_value: bool | None = None
        if (
            not baseline_norm["unjudged"]
            and baseline_norm["status"] not in excluded_statuses
        ):
            baseline_value = _record_is_correct(baseline_norm)
        if (
            not primary_norm["unjudged"]
            and primary_norm["status"] not in excluded_statuses
        ):
            primary_value = _record_is_correct(primary_norm)
        pairs.append((baseline_value, primary_value))
    return pairs


def category_breakdown(
    dataset: dict,
    records_by_arm: dict[str, Iterable[dict]],
) -> dict:
    items = dataset.get("items") or []
    categories: dict[str, list[str]] = {}
    for item in items:
        if not isinstance(item, dict):
            continue
        category = str(item.get("category") or "")
        categories.setdefault(category, []).append(str(item.get("id") or ""))
    result: dict[str, dict] = {}
    for category, question_ids in sorted(categories.items()):
        question_set = set(question_ids)
        result[category] = {}
        for arm_id, records in records_by_arm.items():
            normalized = [normalize_record(record) for record in records]
            filtered = [
                record
                for record in normalized
                if record["question_id"] in question_set
            ]
            result[category][arm_id] = aggregate_records(
                filtered, total=len(question_ids)
            )
    return result
