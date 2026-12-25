"""Offline LLM Wiki evaluation tooling (fixture-safe by default)."""

from .dataset import (
    canonical_json,
    dataset_counts,
    dataset_hash,
    dataset_summary,
    freeze_dataset,
    load_dataset,
    load_protocol,
    validate_dataset,
    validate_protocol,
)
from .errors import (
    EvaluationBudgetExceeded,
    EvaluationError,
    EvaluationValidationError,
)
from .metrics import (
    aggregate_records,
    compute_mcnemar,
    gold_coverage_for_hits,
    mcnemar_exact_p,
)
from .runner import EvaluationBudget, run_evaluation
from .schemas import (
    BLIND_COUNTS,
    DEFAULT_PROTOCOL_PATH,
    JUDGE_PROMPT_VERSION,
    LEGACY_COUNTS,
    PROTOCOL_ID,
    RUBRIC_VERSION,
)

__all__ = [
    "BLIND_COUNTS",
    "DEFAULT_PROTOCOL_PATH",
    "EvaluationBudget",
    "EvaluationBudgetExceeded",
    "EvaluationError",
    "EvaluationValidationError",
    "JUDGE_PROMPT_VERSION",
    "LEGACY_COUNTS",
    "PROTOCOL_ID",
    "RUBRIC_VERSION",
    "aggregate_records",
    "canonical_json",
    "compute_mcnemar",
    "dataset_counts",
    "dataset_hash",
    "dataset_summary",
    "freeze_dataset",
    "gold_coverage_for_hits",
    "load_dataset",
    "load_protocol",
    "mcnemar_exact_p",
    "run_evaluation",
    "validate_dataset",
    "validate_protocol",
]
