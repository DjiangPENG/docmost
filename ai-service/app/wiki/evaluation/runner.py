from __future__ import annotations

import builtins
import hashlib
import json
import re
import time
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from ...agent.prompt import build_messages
from ...config import Settings
from ..errors import sanitize_error_text
from ..query import WikiQueryService, settings_secrets
from .artifacts import (
    git_code_version,
    render_report,
    reproducibility_config_hash,
    sanitize_error,
    write_run_directory,
)
from .baselines import (
    BASELINE_IDS,
    HashEmbeddingIndex,
    baseline_answer,
    baseline_search,
)
from .dataset import (
    dataset_counts,
    dataset_hash,
    dataset_summary,
    load_json,
    validate_dataset,
    validate_protocol,
)
from .errors import (
    EvaluationBudgetExceeded,
    EvaluationError,
    EvaluationValidationError,
)
from .fakes import FakeJudge, FakeLLM
from .judge import (
    build_judge_messages,
    evaluate_judge_output,
    hit_key,
    invalid_judge_verdict,
    overlay_by_key,
    parse_judge_response,
    validate_adjudication_overlay,
)
from .metrics import (
    aggregate_records,
    category_breakdown,
    compute_mcnemar,
    gold_coverage_for_hits,
    paired_pairs_from_records,
)
from .schemas import (
    DEFAULT_PROTOCOL_PATH,
    EXECUTION_MODES,
    JUDGE_PROMPT_VERSION,
    LEGACY_ARMS,
    MCNEMAR_METHOD,
    RUBRIC_VERSION,
    SCHEMA_VERSION,
    SKIP_REASONS,
    SUPPORTED_BASELINES,
)
from .snapshots import (
    EvaluationSnapshots,
    build_evaluation_snapshots,
    load_corpus_file,
    load_json as _snap_load_json,
    load_real_source_pages_from_db,
    load_real_wiki_pages_from_db,
    load_source_snapshot_file,
    load_wiki_snapshot_file,
    parse_source_pages,
    parse_wiki_pages,
)

E2E_ARM_ORDER = ("search_only", "wiki_plus_search", "wiki_only")


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value: datetime) -> str:
    return value.replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _estimate_tokens(text: str) -> int:
    return max(1, (len(str(text or "")) + 3) // 4)


def _messages_tokens(messages: list[dict]) -> int:
    return _estimate_tokens(json.dumps(messages, ensure_ascii=False, default=str))


def _response_content(response: Any) -> str:
    if isinstance(response, dict):
        return str(response.get("content") or "")
    return str(response or "")


def _response_usage_tokens(response: Any) -> int:
    if isinstance(response, dict):
        usage = response.get("usage")
        if isinstance(usage, dict):
            total = usage.get("total_tokens")
            if isinstance(total, (int, float)) and total > 0:
                return int(total)
            prompt = usage.get("prompt_tokens")
            completion = usage.get("completion_tokens")
            if isinstance(prompt, (int, float)) or isinstance(completion, (int, float)):
                total = int(prompt or 0) + int(completion or 0)
                if total > 0:
                    return total
    return 0


def _fallback_tokens(messages: list[dict], response: Any) -> int:
    usage_tokens = _response_usage_tokens(response)
    if usage_tokens > 0:
        return usage_tokens
    return _messages_tokens(messages) + _estimate_tokens(_response_content(response))


class EvaluationBudget:
    def __init__(self, max_calls: int, max_tokens: int):
        self.max_calls = int(max_calls)
        self.max_tokens = int(max_tokens)
        self.used_calls = 0
        self.used_tokens = 0
        self.exhausted = False

    def invoke(
        self,
        fn: Callable[[list[dict]], Any],
        messages: list[dict],
    ) -> tuple[Any, int]:
        prompt_estimate = _messages_tokens(messages)
        if (
            self.used_calls + 1 > self.max_calls
            or self.used_tokens + prompt_estimate > self.max_tokens
        ):
            self.exhausted = True
            raise EvaluationBudgetExceeded("budget_exhausted")
        self.used_calls += 1
        response = fn(messages)
        tokens = _fallback_tokens(messages, response)
        self.used_tokens += tokens
        return response, tokens


def _default_model_caller(settings: Settings, model: str):
    def call(messages: list[dict]) -> dict:
        if not settings.llm_base_url:
            raise RuntimeError("LLM_BASE_URL is not configured")
        import httpx
        from ...agent.llm import build_chat_request

        url = settings.llm_base_url.rstrip("/") + "/chat/completions"
        payload = build_chat_request(
            model,
            messages,
            thinking_level="none",
            temperature=0.0,
            max_tokens=min(settings.max_output_tokens, 8192),
        )
        headers = {"Authorization": f"Bearer {settings.llm_api_key}"}
        try:
            response = httpx.post(url, json=payload, headers=headers, timeout=120)
            response.raise_for_status()
        except httpx.HTTPError as exc:
            raise RuntimeError(f"LLM request failed: {exc}") from exc
        data = response.json()
        message = data["choices"][0]["message"]
        return {
            "content": message.get("content") or "",
            "usage": data.get("usage") or {},
        }

    return call


def _validate_round(round_value: Any) -> int:
    if not isinstance(round_value, int) or isinstance(round_value, bool) or round_value < 1:
        raise EvaluationValidationError("round must be a positive integer", ["round"])
    return round_value


def _validate_run_id(run_id: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9._-]+", run_id):
        raise EvaluationValidationError(
            "run_id may only contain letters, digits, '.', '_' and '-'",
            ["run_id"],
        )
    return run_id


def _arm_specs(dataset_kind: str, protocol: dict) -> tuple[list[dict], list[dict]]:
    specs: list[dict] = []
    not_executed: list[dict] = []
    if dataset_kind == "blind":
        for baseline_id in protocol.get("baselines") or []:
            if baseline_id in SUPPORTED_BASELINES and baseline_id in BASELINE_IDS:
                specs.append(
                    {
                        "arm_id": f"cheap_baseline:{baseline_id}",
                        "arm_kind": "cheap_baseline",
                        "baseline_id": baseline_id,
                        "query_mode": "off",
                    }
                )
            else:
                not_executed.append(
                    {
                        "arm": f"cheap_baseline:{baseline_id}",
                        "baseline": baseline_id,
                        "status": "not_executed",
                        "reason": "not_configured",
                    }
                )
    arm_names = (
        list(E2E_ARM_ORDER)
        if dataset_kind == "blind"
        else list(protocol.get("legacy_arms") or LEGACY_ARMS)
    )
    for arm_name in arm_names:
        arm_config = (protocol.get("arms") or {}).get(arm_name) or {}
        specs.append(
            {
                "arm_id": arm_name,
                "arm_kind": "end_to_end",
                "arm_name": arm_name,
                "query_mode": str(arm_config.get("query_mode") or "off"),
            }
        )
    return specs, not_executed


def _no_answer_verdict(
    failure_codes: list[str],
    *,
    prompt_version: str,
    rubric_version: str,
) -> dict:
    verdict = invalid_judge_verdict(
        prompt_version=prompt_version,
        rubric_version=rubric_version,
    )
    verdict["unjudged"] = False
    verdict["failure_codes"] = list(failure_codes)
    verdict["correct"] = False
    verdict["citation_supported"] = False
    verdict["verdict_source"] = "ai_judge_provisional"
    verdict["provisional"] = True
    return verdict


def _serialize_retrieval(hits: list[Any]) -> list[dict]:
    return [
        {
            "hit_id": hit_key(hit),
            "source": str(getattr(hit, "source", "") or "local"),
            "page_id": str(getattr(hit, "page_id", "") or ""),
            "wiki_page_id": str(getattr(hit, "wiki_page_id", "") or ""),
            "page_type": str(getattr(hit, "page_type", "") or ""),
            "score": round(float(getattr(hit, "score", 0.0) or 0.0), 6),
        }
        for hit in (hits or [])
    ]


def _empty_gold(item: dict) -> dict:
    return gold_coverage_for_hits(item.get("gold_refs") or [], [])


def _resolve_snapshot_payloads(
    *,
    source_pages: list[Any] | None,
    wiki_pages: list[Any] | None,
    source_snapshot: Any,
    wiki_snapshot: Any,
    source_snapshot_path: str | Path | None,
    wiki_snapshot_path: str | Path | None,
    fixture_corpus_path: str | Path | None,
) -> tuple[list[Any] | None, list[Any] | None]:
    sources = list(source_pages) if source_pages is not None else None
    wikis = list(wiki_pages) if wiki_pages is not None else None

    def absorb(payload: Any, *, default_source: bool, default_wiki: bool) -> None:
        nonlocal sources, wikis
        if sources is None and default_source:
            sources = parse_source_pages(payload)
        if (
            wikis is None
            and default_wiki
            and isinstance(payload, dict)
            and payload.get("wiki_pages") is not None
        ):
            wikis = parse_wiki_pages(payload)

    def read_file(path: str | Path) -> Any:
        try:
            return load_json(path)
        except Exception as exc:
            raise EvaluationError(f"failed to load snapshot file: {exc}") from exc

    if fixture_corpus_path:
        payload = read_file(fixture_corpus_path)
        absorb(payload, default_source=True, default_wiki=True)
    if source_snapshot is not None:
        absorb(source_snapshot, default_source=True, default_wiki=True)
    if source_snapshot_path:
        payload = read_file(source_snapshot_path)
        absorb(payload, default_source=True, default_wiki=True)
    if wiki_snapshot is not None:
        wikis = parse_wiki_pages(wiki_snapshot)
    if wiki_snapshot_path:
        wikis = parse_wiki_pages(read_file(wiki_snapshot_path))
    return sources, wikis


def _load_overlay(
    *,
    adjudication: dict | None,
    adjudication_path: str | Path | None,
    known_question_ids: set[str],
    known_arms: set[str],
    secrets: tuple[str, ...],
) -> dict | None:
    if adjudication is None and not adjudication_path:
        return None
    payload = adjudication
    if payload is None:
        try:
            payload = load_json(adjudication_path)
        except Exception as exc:
            raise EvaluationError(f"failed to load adjudication overlay: {exc}") from exc
    return validate_adjudication_overlay(
        payload,
        known_question_ids=known_question_ids,
        known_arms=known_arms,
        secrets=secrets,
    )


def _base_manifest(
    *,
    run_id: str,
    mode: str,
    round_value: int,
    protocol: dict,
    datasets: list[dict],
    dataset_hashes: dict[str, str],
    settings: Settings,
    judge_model: str,
    answer_model: str,
    llm_configured: bool,
    api_key_present: bool,
    code_version: dict,
    started_at: datetime,
    snapshots_meta: dict,
    arms_meta: dict,
    baselines_meta: list[str],
    baselines_not_executed: list[dict],
    budget_meta: dict,
    skip_reasons: list[str],
    overlay: dict | None,
    execution_status: str,
) -> dict:
    judge_kind = "fake" if mode == "fixture" else "ai_judge"
    judge_prompt_version = str(protocol.get("judge", {}).get("prompt_version") or JUDGE_PROMPT_VERSION)
    judge_rubric_version = str(protocol.get("judge", {}).get("rubric_version") or RUBRIC_VERSION)
    return {
        "schema_version": SCHEMA_VERSION,
        "run_id": run_id,
        "round": round_value,
        "execution_mode": mode,
        "execution_status": execution_status,
        "started_at": _iso(started_at),
        "finished_at": _iso(started_at),
        "duration_ms": 0,
        "code_version": dict(code_version),
        "protocol": {
            "protocol_id": str(protocol.get("protocol_id") or ""),
            "sha256": dataset_hash(protocol),
        },
        "datasets": [
            {
                **dataset_summary(dataset),
                "sha256": dataset_hashes[str(dataset.get("dataset_version") or "")],
            }
            for dataset in datasets
        ],
        "arms": arms_meta,
        "baselines": list(baselines_meta),
        "baselines_not_executed": list(baselines_not_executed),
        "top_k": int(protocol.get("top_k") or 8),
        "model": {
            "answer_model": answer_model,
            "judge_model": judge_model,
            "llm_configured": bool(llm_configured),
            "api_key_present": bool(api_key_present),
        },
        "judge": {
            "kind": judge_kind,
            "prompt_version": judge_prompt_version,
            "rubric_version": judge_rubric_version,
            "provisional": True,
        },
        "snapshots": snapshots_meta,
        "budget": budget_meta,
        "skip_reasons": list(skip_reasons),
        "adjudication_overlay": {
            "provided": overlay is not None,
            "entries": len(overlay.get("entries") or []) if overlay else 0,
        },
        "redaction": {
            "raw_answers_stored": False,
            "raw_evidence_stored": False,
            "secrets_stored": False,
            "errors_sanitized": True,
        },
    }


def _arms_meta(protocol: dict, settings: Settings) -> dict:
    prompt_version = settings.llm_wiki_prompt_version
    arms = {}
    for arm_name in E2E_ARM_ORDER:
        arm_config = (protocol.get("arms") or {}).get(arm_name) or {}
        arms[arm_name] = {
            "query_mode": str(arm_config.get("query_mode") or "off"),
            "prompt_version": prompt_version,
        }
    return arms


def _skip_metrics(
    *,
    mode: str,
    status: str,
    round_value: int,
    reasons: list[str],
    protocol: dict,
    datasets: list[dict],
    overlay: dict | None,
) -> dict:
    dataset_meta = {
        str(dataset.get("dataset_version") or ""): {
            "dataset_kind": dataset.get("dataset_kind"),
            "origin": dataset.get("origin"),
            "counts": dataset_counts(dataset),
            "arms": {},
            "comparisons": {},
            "mcnemar": None,
            "status": status,
        }
        for dataset in datasets
    }
    return {
        "schema_version": SCHEMA_VERSION,
        "execution_mode": mode,
        "execution_status": status,
        "metrics_valid": False,
        "provisional": True,
        "verdict_source": "ai_judge_provisional",
        "round": round_value,
        "skip_reasons": list(reasons),
        "corpus_scope": {
            "datasets": [dataset_summary(dataset) for dataset in datasets],
            "snapshot_note": "no evaluation snapshot or metric was produced",
        },
        "datasets": dataset_meta,
        "ai_provisional": {
            "provisional": True,
            "verdict_source": "ai_judge_provisional",
            "datasets": dataset_meta,
        },
        "human_adjudicated": {
            "provided": overlay is not None,
            "entries": len(overlay.get("entries") or []) if overlay else 0,
            "covered_verdicts": 0,
            "total_verdicts": 0,
            "datasets": {},
        },
        "reproducibility": {},
    }


def _write_outcome(
    *,
    output_dir: str | Path,
    run_id: str,
    manifest: dict,
    protocol: dict,
    datasets: list[dict],
    results: dict,
    metrics: dict,
    started_at: datetime,
    start_perf: float,
) -> dict:
    finished_at = _utc_now()
    manifest["started_at"] = _iso(started_at)
    manifest["finished_at"] = _iso(finished_at)
    manifest["duration_ms"] = int(round((time.perf_counter() - start_perf) * 1000))
    manifest["config_hash"] = reproducibility_config_hash(manifest)
    metrics["reproducibility"] = {"config_hash": manifest["config_hash"]}
    report = render_report(manifest, metrics)
    run_dir = write_run_directory(
        output_dir,
        run_id,
        manifest=manifest,
        protocol=protocol,
        datasets=datasets,
        results=results,
        metrics=metrics,
        report=report,
    )
    exit_code = 2 if manifest["execution_status"] == "partial" else 0
    return {
        "run_id": run_id,
        "run_dir": str(run_dir),
        "execution_mode": manifest["execution_mode"],
        "execution_status": manifest["execution_status"],
        "metrics_valid": bool(metrics.get("metrics_valid")),
        "skip_reasons": list(manifest.get("skip_reasons") or []),
        "exit_code": exit_code,
        "manifest": manifest,
        "metrics": metrics,
        "report": report,
    }


def _human_metrics(
    *,
    overlay: dict,
    datasets: list[dict],
    raw_results_by_dataset: dict[str, dict[str, dict[str, dict]]],
    alpha: float = 0.05,
) -> dict:
    mapping = overlay_by_key(overlay)
    covered_verdicts = sum(
        1
        for dataset_results in raw_results_by_dataset.values()
        for arm_id, arm_results in dataset_results.items()
        for question_id in arm_results
        if (question_id, arm_id) in mapping
    )
    total_verdicts = sum(
        len(arm_results)
        for dataset_results in raw_results_by_dataset.values()
        for arm_results in dataset_results.values()
    )
    dataset_output: dict[str, dict] = {}
    for dataset in datasets:
        version = str(dataset.get("dataset_version") or "")
        dataset_results = raw_results_by_dataset.get(version) or {}
        arms_output: dict[str, dict] = {}
        human_records_by_arm: dict[str, dict[str, dict]] = {}
        for arm_id, arm_results in dataset_results.items():
            records: list[dict] = []
            record_map: dict[str, dict] = {}
            for question_id, record in arm_results.items():
                entry = mapping.get((question_id, arm_id))
                if entry is None:
                    continue
                gold = record.get("gold_coverage") or _empty_gold({})
                human_record = {
                    "question_id": question_id,
                    "status": "answered",
                    "correct": bool(entry["correct"]),
                    "citation_supported": bool(entry["citation_supported"]),
                    "unjudged": False,
                    "gold_coverage": gold,
                    "failure_codes": [],
                    "citation_failures": [],
                }
                records.append(human_record)
                record_map[question_id] = human_record
            if records:
                arm_metrics = aggregate_records(records, total=len(records))
                arm_metrics["arm"] = arm_id
                arm_metrics["denominator"] = "overlay_entries"
                arms_output[arm_id] = arm_metrics
                human_records_by_arm[arm_id] = record_map
        comparisons: dict[str, Any] = {}
        if "search_only" in human_records_by_arm and "wiki_plus_search" in human_records_by_arm:
            pairs = []
            common = sorted(
                set(human_records_by_arm["search_only"])
                & set(human_records_by_arm["wiki_plus_search"])
            )
            for question_id in common:
                pairs.append(
                    (
                        human_records_by_arm["search_only"][question_id]["correct"],
                        human_records_by_arm["wiki_plus_search"][question_id]["correct"],
                    )
                )
            primary = compute_mcnemar(
                pairs,
                baseline_arm="search_only",
                primary_arm="wiki_plus_search",
                alpha=float(alpha),
                exploratory=True,
            )
            primary["scope"] = "human_adjudicated_overlay"
            comparisons["primary"] = primary
        dataset_output[version] = {
            "dataset_kind": dataset.get("dataset_kind"),
            "origin": dataset.get("origin"),
            "arms": arms_output,
            "comparisons": comparisons,
        }
    return {
        "provided": True,
        "adjudicator": overlay.get("adjudicator", ""),
        "entries": len(overlay.get("entries") or []),
        "covered_verdicts": covered_verdicts,
        "total_verdicts": total_verdicts,
        "coverage": covered_verdicts / total_verdicts if total_verdicts else 0.0,
        "denominator_note": "human_adjudicated metrics cover only overlay entries; uncovered items are not mixed in",
        "datasets": dataset_output,
    }


def run_evaluation(
    *,
    datasets: list[dict] | None = None,
    protocol: dict | None = None,
    mode: str = "fixture",
    output_dir: str | Path | None = None,
    settings: Settings | None = None,
    run_id: str | None = None,
    round: int = 1,
    source_pages: list[Any] | None = None,
    wiki_pages: list[Any] | None = None,
    source_snapshot: Any = None,
    wiki_snapshot: Any = None,
    source_snapshot_path: str | Path | None = None,
    wiki_snapshot_path: str | Path | None = None,
    fixture_corpus_path: str | Path | None = None,
    database_url: str | None = None,
    allow_llm: bool = False,
    max_calls: int | None = None,
    max_tokens: int | None = None,
    judge_model: str | None = None,
    adjudication: dict | None = None,
    adjudication_path: str | Path | None = None,
    llm: Callable[[list[dict]], Any] | None = None,
    judge_llm: Callable[[list[dict]], Any] | None = None,
    code_version: dict | None = None,
    output_override_ok: bool = False,
) -> dict:
    del output_override_ok
    cfg = settings or Settings.from_env()
    if mode not in EXECUTION_MODES:
        raise EvaluationValidationError(f"mode must be one of {EXECUTION_MODES}", ["mode"])
    round_value = _validate_round(round)
    protocol_obj = protocol if protocol is not None else load_json(DEFAULT_PROTOCOL_PATH)
    validate_protocol(protocol_obj)
    protocol_hash = dataset_hash(protocol_obj)

    if datasets is None:
        raise EvaluationValidationError("at least one dataset is required", ["dataset"])
    validated_datasets = [
        validate_dataset(item, protocol=protocol_obj) for item in datasets
    ]
    if not validated_datasets:
        raise EvaluationValidationError("at least one dataset is required", ["dataset"])
    versions: set[str] = set()
    kinds: set[str] = set()
    for dataset in validated_datasets:
        version = str(dataset.get("dataset_version") or "")
        if version in versions:
            raise EvaluationValidationError(
                f"duplicate dataset_version: {version}", ["dataset_version"]
            )
        versions.add(version)
        kind = str(dataset.get("dataset_kind") or "")
        if kind in kinds:
            raise EvaluationValidationError(
                f"at most one {kind} dataset is allowed per run", ["dataset_kind"]
            )
        kinds.add(kind)
        origin = dataset.get("origin")
        if mode == "fixture" and origin != "fixture":
            raise EvaluationValidationError(
                f"fixture mode requires origin=fixture dataset {version}",
                ["origin"],
            )
        if mode == "real" and origin != "frozen":
            raise EvaluationValidationError(
                f"real mode requires origin=frozen dataset {version}",
                ["origin"],
            )

    expected_prompt = str((protocol_obj.get("judge") or {}).get("prompt_version") or "")
    expected_rubric = str((protocol_obj.get("judge") or {}).get("rubric_version") or "")
    if cfg.llm_wiki_eval_judge_prompt_version != expected_prompt:
        raise EvaluationValidationError(
            "LLM_WIKI_EVAL_JUDGE_PROMPT_VERSION must match protocol judge.prompt_version",
            ["judge_prompt_version"],
        )
    if not expected_prompt or not expected_rubric:
        raise EvaluationValidationError("protocol judge versions are required", ["judge"])

    dataset_hashes = {
        str(dataset.get("dataset_version") or ""): dataset_hash(dataset)
        for dataset in validated_datasets
    }
    secrets = settings_secrets(cfg)
    known_question_ids = {
        str(item.get("id") or "")
        for dataset in validated_datasets
        for item in dataset.get("items") or []
    }
    known_arms = set((protocol_obj.get("arms") or {}).keys()) | {
        f"cheap_baseline:{baseline_id}" for baseline_id in SUPPORTED_BASELINES
    }
    overlay = _load_overlay(
        adjudication=adjudication,
        adjudication_path=adjudication_path,
        known_question_ids=known_question_ids,
        known_arms=known_arms,
        secrets=secrets,
    )

    started_at = _utc_now()
    start_perf = time.perf_counter()
    answer_model = cfg.llm_model
    effective_judge_model = (
        judge_model
        or cfg.llm_wiki_eval_judge_model
        or cfg.llm_model
    )
    if mode == "fixture":
        answer_model = "fixture-fake-llm-v1"
        effective_judge_model = "fixture-fake-judge-v1"
    effective_max_calls = (
        int(max_calls)
        if max_calls is not None
        else int(cfg.llm_wiki_eval_max_calls)
    )
    effective_max_tokens = (
        int(max_tokens)
        if max_tokens is not None
        else int(cfg.llm_wiki_eval_max_tokens)
    )
    output_root = (
        Path(output_dir)
        if output_dir is not None
        else Path(cfg.llm_wiki_eval_output_dir)
    )
    arms_meta = _arms_meta(protocol_obj, cfg)
    baselines_meta = list(protocol_obj.get("baselines") or [])
    all_baselines_not_executed: list[dict] = []
    for dataset in validated_datasets:
        if dataset.get("dataset_kind") == "blind":
            _, not_executed = _arm_specs(str(dataset.get("dataset_kind")), protocol_obj)
            all_baselines_not_executed.extend(not_executed)

    def resolve_run_id(prefix: str = "") -> str:
        if run_id:
            return _validate_run_id(run_id)
        stamp = _utc_now().strftime("%Y%m%dT%H%M%SZ")
        kinds_part = "-".join(sorted(kinds))
        digest = dataset_hash(
            {
                "datasets": dataset_hashes,
                "protocol": protocol_hash,
                "mode": mode,
                "round": round_value,
                "prefix": prefix,
            }
        )[:8]
        return f"{stamp}-{kinds_part}-{digest}"

    def write_skipped(status: str, reasons: list[str]) -> dict:
        reasons = [reason for reason in reasons if reason]
        selected_run_id = resolve_run_id(prefix=status)
        budget_meta = {
            "max_calls": effective_max_calls,
            "max_tokens": effective_max_tokens,
            "used_calls": 0,
            "used_tokens": 0,
            "real_llm_calls": 0,
            "fake_llm_calls": 0,
            "fake_judge_calls": 0,
            "exhausted": False,
        }
        manifest = _base_manifest(
            run_id=selected_run_id,
            mode=mode,
            round_value=round_value,
            protocol=protocol_obj,
            datasets=validated_datasets,
            dataset_hashes=dataset_hashes,
            settings=cfg,
            judge_model=effective_judge_model,
            answer_model=answer_model,
            llm_configured=bool(
                mode == "real"
                and (
                    llm is not None
                    or judge_llm is not None
                    or (cfg.llm_base_url and cfg.llm_api_key)
                )
            ),
            api_key_present=bool(mode == "real" and cfg.llm_api_key),
            code_version=code_version or git_code_version(),
            started_at=started_at,
            snapshots_meta={},
            arms_meta=arms_meta,
            baselines_meta=baselines_meta,
            baselines_not_executed=all_baselines_not_executed,
            budget_meta=budget_meta,
            skip_reasons=reasons,
            overlay=overlay,
            execution_status=status,
        )
        metrics = _skip_metrics(
            mode=mode,
            status=status,
            round_value=round_value,
            reasons=reasons,
            protocol=protocol_obj,
            datasets=validated_datasets,
            overlay=overlay,
        )
        results = {
            "schema_version": SCHEMA_VERSION,
            "execution_mode": mode,
            "execution_status": status,
            "skip_reasons": reasons,
            "datasets": {},
        }
        return _write_outcome(
            output_dir=output_root,
            run_id=selected_run_id,
            manifest=manifest,
            protocol=protocol_obj,
            datasets=validated_datasets,
            results=results,
            metrics=metrics,
            started_at=started_at,
            start_perf=start_perf,
        )

    if mode == "real":
        if not cfg.llm_wiki_eval_enabled:
            return write_skipped("skipped", ["eval_disabled"])
        if not allow_llm:
            return write_skipped("skipped", ["llm_opt_in_required"])
        if effective_max_calls <= 0 or effective_max_tokens <= 0:
            return write_skipped("skipped", ["budget_missing"])

    effective_db_url = database_url if database_url is not None else cfg.database_url
    sources = None
    wikis = None
    snapshot_resolution_error = False
    try:
        sources, wikis = _resolve_snapshot_payloads(
            source_pages=source_pages,
            wiki_pages=wiki_pages,
            source_snapshot=source_snapshot,
            wiki_snapshot=wiki_snapshot,
            source_snapshot_path=source_snapshot_path,
            wiki_snapshot_path=wiki_snapshot_path,
            fixture_corpus_path=fixture_corpus_path,
        )
    except EvaluationError:
        if mode == "fixture":
            raise
        snapshot_resolution_error = True
        sources, wikis = None, None

    if mode == "fixture":
        if sources is None:
            raise EvaluationValidationError(
                "fixture mode requires a source snapshot (fixture corpus, path or source_pages)",
                ["source_snapshot"],
            )
        if wikis is None:
            wikis = []
    else:
        if snapshot_resolution_error:
            return write_skipped("not_executed", ["snapshot_unavailable"])
        missing_reasons: list[str] = []
        if sources is None:
            if effective_db_url:
                try:
                    sources = load_real_source_pages_from_db(effective_db_url)
                except Exception:
                    missing_reasons.append("snapshot_unavailable")
            else:
                missing_reasons.append("missing_source_corpus")
        if sources is not None and not sources:
            missing_reasons.append("missing_source_corpus")
        if wikis is None:
            if effective_db_url:
                try:
                    wikis = load_real_wiki_pages_from_db(effective_db_url)
                except Exception:
                    missing_reasons.append("snapshot_unavailable")
            else:
                missing_reasons.append("missing_published_wiki")
        if wikis is not None:
            published_count = sum(
                1 for page in wikis if getattr(page, "status", "") == "published"
            )
            if published_count == 0:
                missing_reasons.append("missing_published_wiki")
        if missing_reasons:
            unique_reasons = list(dict.fromkeys(missing_reasons))
            return write_skipped("not_executed", unique_reasons)
        answer_ready = llm is not None or bool(cfg.llm_base_url and cfg.llm_api_key)
        judge_ready = judge_llm is not None or answer_ready
        if not (answer_ready and judge_ready):
            return write_skipped("skipped", ["missing_llm_credentials"])

    assert sources is not None
    assert wikis is not None
    snapshots = build_evaluation_snapshots(cfg, sources, wikis)

    answer_provider: Callable[[list[dict]], Any]
    judge_provider: Callable[[list[dict]], Any]
    if mode == "fixture":
        answer_provider = llm or FakeLLM()
        judge_provider = judge_llm or FakeJudge()
    else:
        answer_provider = llm or _default_model_caller(cfg, cfg.llm_model)
        judge_provider = judge_llm or _default_model_caller(
            cfg, effective_judge_model
        )

    budget = EvaluationBudget(effective_max_calls, effective_max_tokens)
    fake_answer_calls = 0
    fake_judge_calls = 0
    fake_tokens = 0
    budget_exhausted = False

    hash_index = (
        HashEmbeddingIndex(snapshots.source_docs)
        if "hash_embedding_top1" in (protocol_obj.get("baselines") or [])
        and any(
            dataset.get("dataset_kind") == "blind"
            for dataset in validated_datasets
        )
        else None
    )

    services: dict[str, WikiQueryService] = {}
    arm_specs_by_dataset: dict[str, list[dict]] = {}
    baselines_not_executed_by_dataset: dict[str, list[dict]] = {}
    for dataset in validated_datasets:
        kind = str(dataset.get("dataset_kind") or "")
        specs, not_executed = _arm_specs(kind, protocol_obj)
        arm_specs_by_dataset[kind] = specs
        baselines_not_executed_by_dataset[kind] = not_executed
        for spec in specs:
            if spec["arm_kind"] != "end_to_end":
                continue
            arm_name = spec["arm_name"]
            if arm_name in services:
                continue
            query_mode = spec["query_mode"]
            eval_settings = replace(
                cfg,
                llm_wiki_enabled=query_mode != "off",
                llm_wiki_query_mode=query_mode,
            )
            services[arm_name] = WikiQueryService(
                eval_settings,
                snapshots.source_index,
                snapshots.wiki_index if query_mode != "off" else None,
            )

    def call_provider(
        provider: Callable[[list[dict]], Any],
        messages: list[dict],
        *,
        is_judge: bool,
    ) -> tuple[Any, int]:
        nonlocal fake_answer_calls, fake_judge_calls, fake_tokens
        if mode == "fixture":
            if is_judge:
                fake_judge_calls += 1
            else:
                fake_answer_calls += 1
            response = provider(messages)
            tokens = _fallback_tokens(messages, response)
            fake_tokens += tokens
            return response, tokens
        return budget.invoke(provider, messages)

    raw_results_by_dataset: dict[str, dict[str, dict[str, dict]]] = {}
    results_payload = {
        "schema_version": SCHEMA_VERSION,
        "execution_mode": mode,
        "execution_status": "completed",
        "datasets": {},
    }

    def skipped_record(
        item: dict,
        arm_spec: dict,
        *,
        dataset_kind: str,
        reason: str = "budget_exhausted",
        with_hits: list[Any] | None = None,
    ) -> dict:
        verdict = _no_answer_verdict(
            [reason],
            prompt_version=expected_prompt,
            rubric_version=expected_rubric,
        )
        hits = with_hits or []
        return {
            "question_id": str(item.get("id") or ""),
            "dataset_kind": dataset_kind,
            "category": str(item.get("category") or ""),
            "arm": arm_spec["arm_id"],
            "arm_kind": arm_spec["arm_kind"],
            "query_mode": arm_spec["query_mode"],
            "status": "not_executed",
            "answer_sha256": "",
            "answer_chars": 0,
            "citations": [],
            "retrieval": _serialize_retrieval(hits),
            "gold_coverage": gold_coverage_for_hits(item.get("gold_refs") or [], hits),
            "ai_judge": verdict,
            "human_adjudication": None,
            "citation_failures": ["unjudged"],
            "failure_codes": [reason],
            "error": "",
            "latency_ms": 0,
            "llm_calls": 0,
            "tokens": 0,
        }

    for dataset in validated_datasets:
        version = str(dataset.get("dataset_version") or "")
        kind = str(dataset.get("dataset_kind") or "")
        specs = arm_specs_by_dataset[kind]
        raw_results_by_dataset[version] = {
            spec["arm_id"]: {} for spec in specs
        }
        dataset_result_payload = {
            "dataset_version": version,
            "dataset_kind": kind,
            "origin": dataset.get("origin"),
            "arms": {spec["arm_id"]: [] for spec in specs},
        }
        results_payload["datasets"][version] = dataset_result_payload
        items = list(dataset.get("items") or [])
        for item in items:
            question_id = str(item.get("id") or "")
            question_text = str(item.get("question") or "")
            for spec in specs:
                arm_id = spec["arm_id"]
                if budget_exhausted:
                    record = skipped_record(item, spec, dataset_kind=kind)
                    raw_results_by_dataset[version][arm_id][question_id] = record
                    dataset_result_payload["arms"][arm_id].append(record)
                    continue
                arm_start = time.perf_counter()
                hits: list[Any] = []
                answer = ""
                answer_sha = ""
                answer_chars = 0
                citations: list[dict] = []
                citation_failures: list[str] = []
                failure_codes: list[str] = []
                error_text = ""
                status = "error"
                llm_calls = 0
                tokens = 0
                verdict: dict
                try:
                    if spec["arm_kind"] == "cheap_baseline":
                        hits = baseline_search(
                            spec["baseline_id"],
                            question_text,
                            source_index=snapshots.source_index,
                            source_docs=snapshots.source_docs,
                            top_k=int(protocol_obj.get("top_k") or 8),
                            hash_index=hash_index
                            if spec["baseline_id"] == "hash_embedding_top1"
                            else None,
                        )
                    else:
                        service = services[spec["arm_name"]]
                        hits = service.search(
                            question_text,
                            top_k=int(protocol_obj.get("top_k") or 8),
                            allowed_page_ids=None,
                            max_per_page=3,
                            native_search=None,
                            related_provider=None,
                        )
                    if not hits:
                        status = "no_result"
                        failure_codes = ["no_result"]
                        citation_failures = ["no_result"]
                        verdict = _no_answer_verdict(
                            failure_codes,
                            prompt_version=expected_prompt,
                            rubric_version=expected_rubric,
                        )
                    else:
                        if spec["arm_kind"] == "cheap_baseline":
                            answer = baseline_answer(
                                spec["baseline_id"],
                                hits,
                                max_chars=int(protocol_obj.get("max_answer_chars") or 4000),
                            )
                        else:
                            messages = build_messages(
                                question_text,
                                hits,
                                page_context=None,
                                history=None,
                                query_mode=spec["query_mode"],
                            )
                            response, used_tokens = call_provider(
                                answer_provider, messages, is_judge=False
                            )
                            llm_calls += 1
                            tokens += used_tokens
                            answer = _response_content(response)
                            max_chars = int(protocol_obj.get("max_answer_chars") or 4000)
                            if len(answer) > max_chars:
                                answer = answer[:max_chars]
                        answer = answer.strip()
                        answer_sha = (
                            hashlib.sha256(answer.encode("utf-8")).hexdigest()
                            if answer
                            else ""
                        )
                        answer_chars = len(answer)
                        if not answer:
                            status = "empty_answer"
                            failure_codes = ["empty_answer"]
                            citation_failures = ["empty_answer"]
                            verdict = _no_answer_verdict(
                                failure_codes,
                                prompt_version=expected_prompt,
                                rubric_version=expected_rubric,
                            )
                        else:
                            status = "answered"
                            judge_messages = build_judge_messages(
                                item=item,
                                answer=answer,
                                hits=hits,
                                prompt_version=expected_prompt,
                                rubric_version=expected_rubric,
                            )
                            judge_response, judge_tokens = call_provider(
                                judge_provider, judge_messages, is_judge=True
                            )
                            llm_calls += 1
                            tokens += judge_tokens
                            verdict = evaluate_judge_output(
                                judge_response,
                                item=item,
                                answer=answer,
                                hits=hits,
                                prompt_version=expected_prompt,
                                rubric_version=expected_rubric,
                            )
                            citations = list(verdict.pop("citations", []))
                            citation_failures = list(
                                verdict.pop("citation_failures", [])
                            )
                            failure_codes = list(verdict.get("failure_codes") or [])
                except EvaluationBudgetExceeded:
                    budget_exhausted = True
                    status = "not_executed"
                    failure_codes = ["budget_exhausted"]
                    citation_failures = ["unjudged"]
                    error_text = "budget_exhausted"
                    answer_sha = ""
                    answer_chars = 0
                    citations = []
                    verdict = _no_answer_verdict(
                        failure_codes,
                        prompt_version=expected_prompt,
                        rubric_version=expected_rubric,
                    )
                except Exception as exc:
                    status = "error"
                    error_text = sanitize_error(exc, secrets)
                    failure_codes = ["llm_error"] if spec["arm_kind"] == "end_to_end" else ["retrieval_error"]
                    citation_failures = []
                    answer_sha = ""
                    answer_chars = 0
                    citations = []
                    verdict = _no_answer_verdict(
                        failure_codes,
                        prompt_version=expected_prompt,
                        rubric_version=expected_rubric,
                    )
                if budget_exhausted and status != "not_executed":
                    status = "not_executed"
                    error_text = "budget_exhausted"
                    failure_codes = ["budget_exhausted"]
                    citation_failures = ["unjudged"]
                    answer_sha = ""
                    answer_chars = 0
                    citations = []
                    verdict = _no_answer_verdict(
                        failure_codes,
                        prompt_version=expected_prompt,
                        rubric_version=expected_rubric,
                    )
                human_entry = None
                if overlay is not None:
                    entry = overlay_by_key(overlay).get((question_id, arm_id))
                    if entry is not None:
                        human_entry = dict(entry)
                record = {
                    "question_id": question_id,
                    "dataset_kind": kind,
                    "category": str(item.get("category") or ""),
                    "arm": arm_id,
                    "arm_kind": spec["arm_kind"],
                    "query_mode": spec["query_mode"],
                    "status": status,
                    "answer_sha256": answer_sha,
                    "answer_chars": answer_chars,
                    "citations": citations,
                    "retrieval": _serialize_retrieval(hits),
                    "gold_coverage": gold_coverage_for_hits(
                        item.get("gold_refs") or [], hits
                    ),
                    "ai_judge": verdict,
                    "human_adjudication": human_entry,
                    "citation_failures": citation_failures,
                    "failure_codes": failure_codes,
                    "error": error_text,
                    "latency_ms": (
                        int(builtins.round((time.perf_counter() - arm_start) * 1000))
                        if mode == "real"
                        else 0
                    ),
                    "llm_calls": llm_calls,
                    "tokens": tokens,
                }
                raw_results_by_dataset[version][arm_id][question_id] = record
                dataset_result_payload["arms"][arm_id].append(record)

    execution_status = "partial" if budget_exhausted else "completed"
    if budget_exhausted:
        results_payload["execution_status"] = "partial"
        results_payload["skip_reasons"] = ["budget_exhausted"]

    ai_datasets: dict[str, dict] = {}
    alpha = float((protocol_obj.get("metrics") or {}).get("mcnemar", {}).get("alpha") or 0.05)
    for dataset in validated_datasets:
        version = str(dataset.get("dataset_version") or "")
        kind = str(dataset.get("dataset_kind") or "")
        specs = arm_specs_by_dataset[kind]
        total_items = len(dataset.get("items") or [])
        records_by_arm = raw_results_by_dataset.get(version) or {}
        arms_output: dict[str, dict] = {}
        for spec in specs:
            arm_id = spec["arm_id"]
            arm_records = list((records_by_arm.get(arm_id) or {}).values())
            arm_metrics = aggregate_records(arm_records, total=total_items)
            arm_metrics.update(
                {
                    "arm": arm_id,
                    "arm_kind": spec["arm_kind"],
                    "query_mode": spec["query_mode"],
                }
            )
            arms_output[arm_id] = arm_metrics

        comparisons: dict[str, Any] = {}
        if "search_only" in records_by_arm and "wiki_plus_search" in records_by_arm:
            question_ids = [str(item.get("id") or "") for item in dataset.get("items") or []]
            pairs = paired_pairs_from_records(
                records_by_arm["search_only"],
                records_by_arm["wiki_plus_search"],
                question_ids,
            )
            primary = compute_mcnemar(
                pairs,
                baseline_arm="search_only",
                primary_arm="wiki_plus_search",
                alpha=alpha,
                exploratory=(kind == "legacy"),
            )
            if not budget_exhausted:
                comparisons["primary"] = primary
            if kind == "legacy":
                legacy_summary = {
                    "regressions": primary["b"],
                    "improvements": primary["c"],
                    "unchanged_correct": primary["a"],
                    "unchanged_incorrect": primary["d"],
                    "mcnemar": primary,
                }
            else:
                legacy_summary = None
            if kind == "blind" and "wiki_only" in records_by_arm and not budget_exhausted:
                wiki_only_pairs = paired_pairs_from_records(
                    records_by_arm["search_only"],
                    records_by_arm["wiki_only"],
                    question_ids,
                )
                comparisons["exploratory"] = [
                    compute_mcnemar(
                        wiki_only_pairs,
                        baseline_arm="search_only",
                        primary_arm="wiki_only",
                        alpha=alpha,
                        exploratory=True,
                    )
                ]
        else:
            legacy_summary = None

        dataset_metrics = {
            "dataset_kind": kind,
            "origin": dataset.get("origin"),
            "counts": dataset_counts(dataset),
            "arms": arms_output,
            "comparisons": comparisons,
            "mcnemar": comparisons.get("primary"),
            "category_breakdown": category_breakdown(
                dataset,
                {
                    arm_id: list((arm_map or {}).values())
                    for arm_id, arm_map in records_by_arm.items()
                },
            ),
            "baselines_not_executed": baselines_not_executed_by_dataset.get(kind) or [],
            "valid": not budget_exhausted,
        }
        if kind == "legacy":
            dataset_metrics["legacy_regression"] = None
            if "search_only" in records_by_arm and "wiki_plus_search" in records_by_arm:
                question_ids = [str(item.get("id") or "") for item in dataset.get("items") or []]
                primary_compute = compute_mcnemar(
                    paired_pairs_from_records(
                        records_by_arm["search_only"],
                        records_by_arm["wiki_plus_search"],
                        question_ids,
                    ),
                    baseline_arm="search_only",
                    primary_arm="wiki_plus_search",
                    alpha=alpha,
                    exploratory=True,
                )
                dataset_metrics["legacy_regression"] = {
                    "regressions": primary_compute["b"],
                    "improvements": primary_compute["c"],
                    "unchanged_correct": primary_compute["a"],
                    "unchanged_incorrect": primary_compute["d"],
                    "mcnemar": primary_compute,
                }
        ai_datasets[version] = dataset_metrics

    human_section = {
        "provided": False,
        "entries": len(overlay.get("entries") or []) if overlay else 0,
        "covered_verdicts": 0,
        "total_verdicts": sum(
            len(arm_map)
            for version_arms in raw_results_by_dataset.values()
            for arm_map in version_arms.values()
        ),
        "datasets": {},
    }
    if overlay is not None:
        human_section = _human_metrics(
            overlay=overlay,
            datasets=validated_datasets,
            raw_results_by_dataset=raw_results_by_dataset,
            alpha=alpha,
        )
        if budget_exhausted:
            human_section["scope_note"] = "run incomplete due to budget"
    metrics_valid = not budget_exhausted
    metrics = {
        "schema_version": SCHEMA_VERSION,
        "execution_mode": mode,
        "execution_status": execution_status,
        "metrics_valid": metrics_valid,
        "provisional": True,
        "verdict_source": "ai_judge_provisional",
        "round": round_value,
        "skip_reasons": ["budget_exhausted"] if budget_exhausted else [],
        "corpus_scope": {
            "datasets": [dataset_summary(dataset) for dataset in validated_datasets],
            "source": snapshots.source_meta,
            "wiki": snapshots.wiki_meta,
        },
        "datasets": ai_datasets,
        "ai_provisional": {
            "provisional": True,
            "verdict_source": "ai_judge_provisional",
            "metrics_valid": metrics_valid,
            "datasets": ai_datasets,
        },
        "human_adjudicated": human_section,
        "reproducibility": {},
    }

    budget_meta = {
        "max_calls": effective_max_calls,
        "max_tokens": effective_max_tokens,
        "used_calls": budget.used_calls if mode == "real" else 0,
        "used_tokens": budget.used_tokens if mode == "real" else 0,
        "real_llm_calls": budget.used_calls if mode == "real" else 0,
        "fake_llm_calls": fake_answer_calls if mode == "fixture" else 0,
        "fake_judge_calls": fake_judge_calls if mode == "fixture" else 0,
        "fake_tokens": fake_tokens if mode == "fixture" else 0,
        "exhausted": bool(budget.exhausted or budget_exhausted),
    }
    snapshots_meta = {
        "source": snapshots.source_meta,
        "wiki": snapshots.wiki_meta,
        "draft_pages_excluded_from_index": bool(
            snapshots.wiki_meta.get("drafts_excluded_from_index")
        ),
    }
    selected_run_id = resolve_run_id(prefix=execution_status)
    manifest = _base_manifest(
        run_id=selected_run_id,
        mode=mode,
        round_value=round_value,
        protocol=protocol_obj,
        datasets=validated_datasets,
        dataset_hashes=dataset_hashes,
        settings=cfg,
        judge_model=effective_judge_model,
        answer_model=answer_model,
        llm_configured=bool(
            mode == "real"
            and (
                llm is not None
                or judge_llm is not None
                or (cfg.llm_base_url and cfg.llm_api_key)
            )
        ),
        api_key_present=bool(mode == "real" and cfg.llm_api_key),
        code_version=code_version or git_code_version(),
        started_at=started_at,
        snapshots_meta=snapshots_meta,
        arms_meta=arms_meta,
        baselines_meta=baselines_meta,
        baselines_not_executed=all_baselines_not_executed,
        budget_meta=budget_meta,
        skip_reasons=["budget_exhausted"] if budget_exhausted else [],
        overlay=overlay,
        execution_status=execution_status,
    )
    return _write_outcome(
        output_dir=output_root,
        run_id=selected_run_id,
        manifest=manifest,
        protocol=protocol_obj,
        datasets=validated_datasets,
        results=results_payload,
        metrics=metrics,
        started_at=started_at,
        start_perf=start_perf,
    )


__all__ = [
    "E2E_ARM_ORDER",
    "EvaluationBudget",
    "run_evaluation",
]
