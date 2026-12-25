from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from ...config import Settings
from ..errors import sanitize_error_text
from ..query import settings_secrets
from .artifacts import sanitize_error
from .dataset import (
    dataset_counts,
    dataset_hash,
    dataset_summary,
    freeze_dataset,
    load_json,
    load_protocol,
    save_json,
    sha256_json,
    validate_dataset,
    validate_protocol,
)
from .errors import EvaluationBudgetExceeded, EvaluationError, EvaluationValidationError
from .runner import run_evaluation


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m app.wiki.evaluation",
        description="LLM Wiki 离线评估工具（fixture 默认不触发真实 LLM）",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    p_validate = subparsers.add_parser("validate", help="校验题集与协议")
    p_validate.add_argument("--dataset", action="append", required=True)
    p_validate.add_argument("--protocol", default=None)

    p_freeze = subparsers.add_parser("freeze", help="冻结 draft 题集为不可变版本")
    p_freeze.add_argument("--input", required=True)
    p_freeze.add_argument("--output", required=True)
    p_freeze.add_argument("--version", default=None)
    p_freeze.add_argument("--protocol", default=None)
    p_freeze.add_argument("--frozen-at", default=None)

    p_run = subparsers.add_parser("run", help="运行评估并写入 artifacts")
    p_run.add_argument("--mode", required=True, choices=["fixture", "real"])
    p_run.add_argument("--dataset", action="append", required=True)
    p_run.add_argument("--protocol", default=None)
    p_run.add_argument("--output", default=None)
    p_run.add_argument("--run-id", default=None)
    p_run.add_argument("--round", type=int, default=1)
    p_run.add_argument("--source-snapshot", default=None)
    p_run.add_argument("--wiki-snapshot", default=None)
    p_run.add_argument("--fixture-corpus", default=None)
    p_run.add_argument("--allow-llm", action="store_true")
    p_run.add_argument("--max-calls", type=int, default=None)
    p_run.add_argument("--max-tokens", type=int, default=None)
    p_run.add_argument("--judge-model", default=None)
    p_run.add_argument("--adjudication", default=None)
    p_run.add_argument("--database-url", default=None)
    return parser


def _print_json(payload: Any) -> None:
    print(json.dumps(payload, ensure_ascii=False, sort_keys=True))


def _error_payload(message: str) -> dict:
    return {"ok": False, "error": message}


def _load_datasets(paths: list[str]) -> list[dict]:
    datasets = []
    for path in paths:
        try:
            payload = load_json(path)
        except Exception as exc:
            raise EvaluationError(f"failed to load dataset {path}: {exc}") from exc
        datasets.append(payload)
    return datasets


def _handle_validate(args: argparse.Namespace) -> int:
    protocol = load_protocol(args.protocol)
    datasets = _load_datasets(args.dataset)
    summaries = []
    for dataset in datasets:
        validated = validate_dataset(dataset, protocol=protocol)
        summaries.append({**dataset_summary(validated), "sha256": dataset_hash(validated)})
    _print_json(
        {
            "ok": True,
            "command": "validate",
            "protocol": {
                "protocol_id": protocol.get("protocol_id", ""),
                "sha256": sha256_json(protocol),
            },
            "datasets": summaries,
        }
    )
    return 0


def _handle_freeze(args: argparse.Namespace) -> int:
    protocol = load_protocol(args.protocol)
    input_path = Path(args.input)
    output_path = Path(args.output)
    if input_path.resolve() == output_path.resolve():
        raise EvaluationValidationError(
            "freeze must not overwrite the input draft", ["output"]
        )
    if output_path.exists():
        raise EvaluationValidationError(
            f"frozen output already exists: {output_path}", ["output"]
        )
    try:
        payload = load_json(input_path)
    except Exception as exc:
        raise EvaluationError(f"failed to load draft dataset: {exc}") from exc
    frozen = freeze_dataset(
        payload,
        version=args.version,
        frozen_at=args.frozen_at,
        protocol=protocol,
    )
    save_json(output_path, frozen)
    _print_json(
        {
            "ok": True,
            "command": "freeze",
            "dataset": {
                **dataset_summary(frozen),
                "frozen_at": frozen.get("frozen_at", ""),
                "sha256": sha256_json(frozen),
                "counts": dataset_counts(frozen),
            },
            "output": str(output_path),
        }
    )
    return 0


def _handle_run(
    args: argparse.Namespace,
    *,
    settings: Settings,
    llm=None,
    judge_llm=None,
    source_pages=None,
    wiki_pages=None,
    source_snapshot=None,
    wiki_snapshot=None,
    code_version=None,
) -> int:
    protocol = load_protocol(args.protocol)
    datasets = _load_datasets(args.dataset)
    outcome = run_evaluation(
        datasets=datasets,
        protocol=protocol,
        mode=args.mode,
        output_dir=args.output,
        settings=settings,
        run_id=args.run_id,
        round=args.round,
        source_pages=source_pages,
        wiki_pages=wiki_pages,
        source_snapshot=source_snapshot,
        wiki_snapshot=wiki_snapshot,
        source_snapshot_path=args.source_snapshot,
        wiki_snapshot_path=args.wiki_snapshot,
        fixture_corpus_path=args.fixture_corpus,
        database_url=args.database_url,
        allow_llm=bool(args.allow_llm),
        max_calls=args.max_calls,
        max_tokens=args.max_tokens,
        judge_model=args.judge_model,
        adjudication_path=args.adjudication,
        llm=llm,
        judge_llm=judge_llm,
        code_version=code_version,
    )
    _print_json(
        {
            "ok": outcome["exit_code"] == 0,
            "command": "run",
            "run_id": outcome["run_id"],
            "run_dir": outcome["run_dir"],
            "execution_mode": outcome["execution_mode"],
            "execution_status": outcome["execution_status"],
            "metrics_valid": outcome["metrics_valid"],
            "skip_reasons": outcome["skip_reasons"],
            "fixture": outcome["execution_mode"] == "fixture",
        }
    )
    return int(outcome["exit_code"])


def main(
    argv: list[str] | None = None,
    *,
    settings: Settings | None = None,
    llm=None,
    judge_llm=None,
    source_pages=None,
    wiki_pages=None,
    source_snapshot=None,
    wiki_snapshot=None,
    code_version=None,
) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    cfg = settings or Settings.from_env()
    secrets = settings_secrets(cfg)
    try:
        if args.command == "validate":
            return _handle_validate(args)
        if args.command == "freeze":
            return _handle_freeze(args)
        if args.command == "run":
            return _handle_run(
                args,
                settings=cfg,
                llm=llm,
                judge_llm=judge_llm,
                source_pages=source_pages,
                wiki_pages=wiki_pages,
                source_snapshot=source_snapshot,
                wiki_snapshot=wiki_snapshot,
                code_version=code_version,
            )
        parser.error(f"unknown command: {args.command}")
        return 2
    except EvaluationBudgetExceeded as exc:
        print(
            json.dumps(_error_payload(sanitize_error(exc, secrets)), ensure_ascii=False),
            file=sys.stderr,
        )
        return 2
    except EvaluationValidationError as exc:
        print(
            json.dumps(_error_payload(sanitize_error(exc, secrets)), ensure_ascii=False),
            file=sys.stderr,
        )
        return 2
    except EvaluationError as exc:
        print(
            json.dumps(_error_payload(sanitize_error(exc, secrets)), ensure_ascii=False),
            file=sys.stderr,
        )
        return 2
    except OSError as exc:
        print(
            json.dumps(_error_payload(sanitize_error_text(str(exc), secrets)), ensure_ascii=False),
            file=sys.stderr,
        )
        return 2
    except Exception as exc:
        print(
            json.dumps(_error_payload(sanitize_error(exc, secrets)), ensure_ascii=False),
            file=sys.stderr,
        )
        return 1


__all__ = ["build_parser", "main"]
