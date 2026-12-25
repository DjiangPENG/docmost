from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from app.config import Settings
from app.wiki.evaluation.cli import main as evaluation_main
from app.wiki.evaluation.dataset import load_json, load_protocol
from app.wiki.evaluation.errors import EvaluationBudgetExceeded
from app.wiki.evaluation.fakes import FakeJudge, FakeLLM
from app.wiki.evaluation.runner import EvaluationBudget, run_evaluation
from app.wiki.evaluation.schemas import (
    BLIND_COUNTS,
    DEFAULT_PROTOCOL_PATH,
    JUDGE_PROMPT_VERSION,
    LEGACY_COUNTS,
    RUBRIC_VERSION,
)

REPO = Path(__file__).resolve().parents[2]
FIXTURES = Path(__file__).parent / "fixtures" / "evaluation"
FIXTURE_BLIND = FIXTURES / "fixture-blind-v1.json"
FIXTURE_LEGACY = FIXTURES / "fixture-legacy-v1.json"
FIXTURE_CORPUS = FIXTURES / "fixture-corpus-v1.json"
FIXTURE_OVERLAY = FIXTURES / "fixture-adjudication-v1.json"
PROTOCOL = load_protocol()
CODE_VERSION = {"git_commit": "test-commit", "dirty": False}


def _frozen_dataset(kind: str) -> dict:
    counts = BLIND_COUNTS if kind == "blind" else LEGACY_COUNTS
    items = []
    for category, count in counts.items():
        for index in range(count):
            item_id = f"{kind[:1].upper()}-{category[:1].upper()}-{index + 1:03d}"
            items.append(
                {
                    "id": item_id,
                    "category": category,
                    "question": "alpha 实验使用什么试剂？",
                    "gold_answer": "蓝瓶试剂",
                    "gold_points": ["蓝瓶试剂"],
                    "gold_refs": [
                        {
                            "page_id": "src-alpha",
                            "wiki_page_id": "",
                            "title": "课程 Alpha",
                            "section": "实验步骤",
                        }
                    ],
                    "annotations": [
                        {"annotator": "annotator_a", "at": "2026-12-25T00:00:00Z"},
                        {"annotator": "annotator_b", "at": "2026-12-25T00:00:00Z"},
                    ],
                    "adjudication": {
                        "adjudicator": "owner",
                        "at": "2026-12-25T00:00:00Z",
                        "decision": "accepted",
                    },
                }
            )
    return {
        "schema_version": 1,
        "dataset_kind": kind,
        "dataset_version": f"synthetic-frozen-{kind}-v1",
        "origin": "frozen",
        "protocol_id": PROTOCOL["protocol_id"],
        "created_at": "2026-12-25T00:00:00Z",
        "frozen_at": "2026-12-25T00:00:00Z",
        "corpus_scope": "synthetic unit test frozen placeholder (not real course content)",
        "provenance": {
            "generation": {"method": "synthetic test"},
            "annotation": {"process": "synthetic test"},
            "adjudication": {"process": "synthetic test"},
        },
        "items": items,
    }


def _all_artifact_text(run_dir: Path) -> str:
    return "\n".join(
        path.read_text(encoding="utf-8")
        for path in sorted(run_dir.rglob("*"))
        if path.is_file()
    )


def _fixture_inputs():
    return [load_json(FIXTURE_BLIND), load_json(FIXTURE_LEGACY)]


def test_fixture_run_isolation_artifacts_round_and_redaction(tmp_path):
    settings = Settings(
        app_secret="fixture-app-secret-value-1234567890",
        llm_api_key="sk-fixture-api-secret-1234567890",
        docmost_wiki_password="fixture-wiki-password-secret",
    )
    outcome = run_evaluation(
        datasets=_fixture_inputs(),
        protocol=PROTOCOL,
        mode="fixture",
        output_dir=tmp_path,
        settings=settings,
        run_id="fixture-run-1",
        round=2,
        fixture_corpus_path=FIXTURE_CORPUS,
        code_version=CODE_VERSION,
    )
    assert outcome["exit_code"] == 0
    assert outcome["execution_status"] == "completed"
    assert outcome["metrics_valid"] is True
    run_dir = Path(outcome["run_dir"])
    assert run_dir == tmp_path / "fixture-run-1"
    for name in (
        "manifest.json",
        "protocol.json",
        "results.json",
        "metrics.json",
        "report.md",
        "datasets/fixture-blind-v1.json",
        "datasets/fixture-legacy-v1.json",
    ):
        assert (run_dir / name).is_file(), name

    manifest = load_json(run_dir / "manifest.json")
    assert manifest["schema_version"] == 1
    assert manifest["execution_mode"] == "fixture"
    assert manifest["execution_status"] == "completed"
    assert manifest["round"] == 2
    assert manifest["judge"]["kind"] == "fake"
    assert manifest["judge"]["provisional"] is True
    assert manifest["judge"]["prompt_version"] == JUDGE_PROMPT_VERSION
    assert manifest["judge"]["rubric_version"] == RUBRIC_VERSION
    assert manifest["model"]["llm_configured"] is False
    assert manifest["model"]["answer_model"] == "fixture-fake-llm-v1"
    assert manifest["budget"]["real_llm_calls"] == 0
    assert manifest["budget"]["fake_llm_calls"] > 0
    assert manifest["budget"]["fake_judge_calls"] > 0
    assert manifest["redaction"] == {
        "raw_answers_stored": False,
        "raw_evidence_stored": False,
        "secrets_stored": False,
        "errors_sanitized": True,
    }
    assert manifest["snapshots"]["source"]["excludes_wiki_subtree"] is True
    assert manifest["snapshots"]["source"]["excluded_pages"] == 4
    assert manifest["snapshots"]["source"]["filtered_pages"] == 3
    assert manifest["snapshots"]["wiki"]["published_pages"] == 2
    assert manifest["snapshots"]["wiki"]["excluded_unpublished"] == 1
    assert manifest["snapshots"]["wiki"]["drafts_excluded_from_index"] is True
    assert manifest["config_hash"]
    assert manifest["datasets"][0]["origin"] == "fixture"
    assert manifest["adjudication_overlay"] == {"provided": False, "entries": 0}

    results = load_json(run_dir / "results.json")
    blind_arms = results["datasets"]["fixture-blind-v1"]["arms"]
    excluded_ids = {"wiki-root", "p-wiki-pub-alpha", "p-wiki-pub-beta", "wiki-doc-draft"}
    for arm_id in ("search_only", "cheap_baseline:lexical_top1", "cheap_baseline:hash_embedding_top1"):
        for record in blind_arms[arm_id]:
            page_ids = {hit["page_id"] for hit in record["retrieval"]}
            assert not (page_ids & excluded_ids), (arm_id, page_ids)
            assert all(hit["source"] != "wiki" for hit in record["retrieval"])
    search_only_wiki_hits = [
        hit for record in blind_arms["search_only"] for hit in record["retrieval"] if hit["source"] == "wiki"
    ]
    assert search_only_wiki_hits == []
    wiki_only_hits = [hit for record in blind_arms["wiki_only"] for hit in record["retrieval"]]
    assert wiki_only_hits
    assert all(hit["source"] == "wiki" for hit in wiki_only_hits)
    assert "DRAFT_SECRET_SHOULD_NOT_LEAK" not in json.dumps(blind_arms)
    combined_hits = [
        hit["source"]
        for record in blind_arms["wiki_plus_search"]
        for hit in record["retrieval"]
    ]
    assert "wiki" in combined_hits and "local" in combined_hits
    for arm_id, records in blind_arms.items():
        for record in records:
            assert record["ai_judge"]["provisional"] is True
            assert record["ai_judge"]["verdict_source"] == "ai_judge_provisional"
            assert record["human_adjudication"] is None
            assert "answer" not in record  # raw answer text is never persisted
    assert set(results["datasets"]) == {"fixture-blind-v1", "fixture-legacy-v1"}
    assert set(results["datasets"]["fixture-legacy-v1"]["arms"]) == {
        "search_only",
        "wiki_plus_search",
    }
    assert "wiki_only" not in results["datasets"]["fixture-legacy-v1"]["arms"]

    metrics = load_json(run_dir / "metrics.json")
    assert metrics["metrics_valid"] is True
    assert metrics["provisional"] is True
    assert metrics["verdict_source"] == "ai_judge_provisional"
    assert metrics["execution_mode"] == "fixture"
    assert metrics["round"] == 2
    assert metrics["ai_provisional"]["datasets"].keys() == metrics["datasets"].keys()
    blind_metrics = metrics["datasets"]["fixture-blind-v1"]
    assert blind_metrics["origin"] == "fixture"
    assert set(blind_metrics["arms"]) == {
        "cheap_baseline:lexical_top1",
        "cheap_baseline:hash_embedding_top1",
        "search_only",
        "wiki_plus_search",
        "wiki_only",
    }
    assert blind_metrics["comparisons"]["primary"]["method"] == "mcnemar_exact_two_sided"
    assert blind_metrics["comparisons"]["primary"]["alpha"] == 0.05
    assert blind_metrics["comparisons"]["primary"]["exploratory"] is False
    assert blind_metrics["comparisons"]["exploratory"][0]["exploratory"] is True
    assert "multi_doc" in blind_metrics["category_breakdown"]
    legacy_metrics = metrics["datasets"]["fixture-legacy-v1"]
    assert legacy_metrics["dataset_kind"] == "legacy"
    assert legacy_metrics["comparisons"]["primary"]["exploratory"] is True
    assert legacy_metrics["legacy_regression"]["regressions"] >= 0
    assert legacy_metrics["legacy_regression"]["improvements"] >= 0
    assert metrics["human_adjudicated"]["provided"] is False

    report = (run_dir / "report.md").read_text(encoding="utf-8")
    assert "FIXTURE" in report and "非真实评估结论" in report
    assert "provisional" in report
    assert "轮次（round）: `2`" in report
    assert "语料与快照范围" in report
    assert "旧题回归" in report
    assert "旧题回归配对比较（探索性）" in report

    all_text = _all_artifact_text(run_dir)
    for forbidden in (
        "sk-fixture-api-secret-1234567890",
        "fixture-wiki-password-secret",
        "fixture-app-secret-value-1234567890",
        "DRAFT_SECRET_SHOULD_NOT_LEAK",
        "温度保持 40 摄氏度",
    ):
        assert forbidden not in all_text


def test_fixture_rerun_is_deterministic_and_overlay_is_separate(tmp_path):
    first = run_evaluation(
        datasets=_fixture_inputs(),
        protocol=PROTOCOL,
        mode="fixture",
        output_dir=tmp_path,
        settings=Settings(),
        run_id="repro-1",
        round=1,
        fixture_corpus_path=FIXTURE_CORPUS,
        code_version=CODE_VERSION,
    )
    second = run_evaluation(
        datasets=_fixture_inputs(),
        protocol=PROTOCOL,
        mode="fixture",
        output_dir=tmp_path,
        settings=Settings(),
        run_id="repro-2",
        round=1,
        fixture_corpus_path=FIXTURE_CORPUS,
        code_version=CODE_VERSION,
    )
    metrics_first = load_json(Path(first["run_dir"]) / "metrics.json")
    metrics_second = load_json(Path(second["run_dir"]) / "metrics.json")
    assert metrics_first == metrics_second
    results_first = load_json(Path(first["run_dir"]) / "results.json")
    results_second = load_json(Path(second["run_dir"]) / "results.json")
    assert results_first == results_second

    overlay_outcome = run_evaluation(
        datasets=[load_json(FIXTURE_BLIND)],
        protocol=PROTOCOL,
        mode="fixture",
        output_dir=tmp_path,
        settings=Settings(),
        run_id="overlay-1",
        round=1,
        fixture_corpus_path=FIXTURE_CORPUS,
        adjudication_path=FIXTURE_OVERLAY,
        code_version=CODE_VERSION,
    )
    overlay_dir = Path(overlay_outcome["run_dir"])
    overlay_manifest = load_json(overlay_dir / "manifest.json")
    assert overlay_manifest["adjudication_overlay"] == {"provided": True, "entries": 1}
    overlay_results = load_json(overlay_dir / "results.json")
    blinded = overlay_results["datasets"]["fixture-blind-v1"]["arms"]
    target = next(r for r in blinded["wiki_plus_search"] if r["question_id"] == "B-M-001")
    assert target["human_adjudication"] is not None
    assert target["human_adjudication"]["provisional"] is False
    assert target["human_adjudication"]["adjudicator"] == "owner-fixture"
    assert target["ai_judge"]["provisional"] is True
    assert target["ai_judge"]["verdict_source"] == "ai_judge_provisional"
    other = next(r for r in blinded["wiki_plus_search"] if r["question_id"] != "B-M-001")
    assert other["human_adjudication"] is None
    overlay_metrics = load_json(overlay_dir / "metrics.json")
    # AI provisional metrics are unchanged by the overlay
    without_overlay_first = run_evaluation(
        datasets=[load_json(FIXTURE_BLIND)],
        protocol=PROTOCOL,
        mode="fixture",
        output_dir=tmp_path,
        settings=Settings(),
        run_id="overlay-base-1",
        round=1,
        fixture_corpus_path=FIXTURE_CORPUS,
        code_version=CODE_VERSION,
    )
    base_metrics = load_json(Path(without_overlay_first["run_dir"]) / "metrics.json")
    assert overlay_metrics["ai_provisional"] == base_metrics["ai_provisional"]
    human = overlay_metrics["human_adjudicated"]
    assert human["provided"] is True
    assert human["entries"] == 1
    assert human["covered_verdicts"] == 1
    assert human["denominator_note"].startswith("human_adjudicated metrics cover only overlay entries")
    human_arms = human["datasets"]["fixture-blind-v1"]["arms"]
    assert set(human_arms) == {"wiki_plus_search"}
    assert human_arms["wiki_plus_search"]["denominator"] == "overlay_entries"
    assert human_arms["wiki_plus_search"]["total"] == 1
    overlay_report = (overlay_dir / "report.md").read_text(encoding="utf-8")
    assert "人工/owner 裁决" in overlay_report
    assert "entries=1" in overlay_report


def test_runner_redacts_errors_and_does_not_store_answers(tmp_path):
    calls = {"count": 0}

    def answer_llm(messages):
        calls["count"] += 1
        return {
            "content": "UNIQUE_ANSWER_BODY_SHOULD_NOT_BE_STORED [课程 Alpha › 实验步骤](/s/general/p/src-alpha)",
            "usage": {"total_tokens": 10},
        }

    def judge_llm(messages):
        return json.dumps(
            {
                "correct": True,
                "citation_supported": True,
                "failure_codes": [],
                "provisional": True,
                "judge_prompt_version": JUDGE_PROMPT_VERSION,
                "rubric_version": RUBRIC_VERSION,
            }
        )

    outcome = run_evaluation(
        datasets=[load_json(FIXTURE_BLIND)],
        protocol=PROTOCOL,
        mode="fixture",
        output_dir=tmp_path,
        settings=Settings(),
        run_id="answer-redaction",
        round=1,
        fixture_corpus_path=FIXTURE_CORPUS,
        llm=answer_llm,
        judge_llm=judge_llm,
        code_version=CODE_VERSION,
    )
    all_text = _all_artifact_text(Path(outcome["run_dir"]))
    assert "UNIQUE_ANSWER_BODY_SHOULD_NOT_BE_STORED" not in all_text
    assert calls["count"] > 0

    secret = "super-secret-password-XYZ"
    api_key = "sk-abcdefghijklmnop123456"
    failing_settings = Settings(
        app_secret=secret,
        llm_api_key=api_key,
        docmost_wiki_password=secret,
    )

    def failing_llm(messages):
        raise RuntimeError(f"upstream failed password={secret} key={api_key}")

    error_outcome = run_evaluation(
        datasets=[load_json(FIXTURE_BLIND)],
        protocol=PROTOCOL,
        mode="fixture",
        output_dir=tmp_path,
        settings=failing_settings,
        run_id="error-redaction",
        round=1,
        fixture_corpus_path=FIXTURE_CORPUS,
        llm=failing_llm,
        judge_llm=judge_llm,
        code_version=CODE_VERSION,
    )
    error_dir = Path(error_outcome["run_dir"])
    all_text = _all_artifact_text(error_dir)
    assert secret not in all_text
    assert api_key not in all_text
    results = load_json(error_dir / "results.json")
    blind = results["datasets"]["fixture-blind-v1"]["arms"]
    e2e_records = blind["search_only"]
    assert any(record["status"] == "error" for record in e2e_records)
    for record in e2e_records:
        if record["status"] == "error":
            assert record["failure_codes"] == ["llm_error"]
            assert record["error"]


def test_budget_unit_and_real_budget_exhaustion(tmp_path):
    budget = EvaluationBudget(max_calls=10, max_tokens=5)
    with pytest.raises(EvaluationBudgetExceeded):
        budget.invoke(lambda messages: {"content": "x"}, [{"role": "user", "content": "a" * 100}])
    assert budget.exhausted is True
    assert budget.used_calls == 0

    budget2 = EvaluationBudget(max_calls=1, max_tokens=10000)
    response, tokens = budget2.invoke(
        lambda messages: {"content": "ok", "usage": {"total_tokens": 7}},
        [{"role": "user", "content": "hi"}],
    )
    assert response["content"] == "ok"
    assert tokens == 7
    assert budget2.used_calls == 1
    assert budget2.used_tokens == 7
    with pytest.raises(EvaluationBudgetExceeded):
        budget2.invoke(
            lambda messages: {"content": "next"},
            [{"role": "user", "content": "hi"}],
        )
    assert budget2.exhausted is True

    dataset = _frozen_dataset("blind")
    source_payload = load_json(FIXTURE_CORPUS)
    settings = Settings(
        llm_wiki_eval_enabled=True,
        llm_wiki_eval_judge_prompt_version=JUDGE_PROMPT_VERSION,
    )
    outcome = run_evaluation(
        datasets=[dataset],
        protocol=PROTOCOL,
        mode="real",
        output_dir=tmp_path,
        settings=settings,
        run_id="budget-exhaust",
        round=1,
        source_snapshot=source_payload,
        allow_llm=True,
        max_calls=2,
        max_tokens=1_000_000,
        llm=FakeLLM(),
        judge_llm=FakeJudge(),
        code_version=CODE_VERSION,
    )
    assert outcome["exit_code"] == 2
    assert outcome["execution_status"] == "partial"
    assert outcome["metrics_valid"] is False
    manifest = load_json(Path(outcome["run_dir"]) / "manifest.json")
    assert manifest["execution_status"] == "partial"
    assert manifest["skip_reasons"] == ["budget_exhausted"]
    assert manifest["budget"]["max_calls"] == 2
    assert manifest["budget"]["max_tokens"] == 1_000_000
    assert manifest["budget"]["used_calls"] <= 2
    assert manifest["budget"]["real_llm_calls"] <= 2
    assert manifest["budget"]["exhausted"] is True
    metrics = load_json(Path(outcome["run_dir"]) / "metrics.json")
    assert metrics["metrics_valid"] is False
    assert metrics["execution_status"] == "partial"
    for dataset_metrics in metrics["datasets"].values():
        assert dataset_metrics["valid"] is False
        assert dataset_metrics["comparisons"] == {}
        assert dataset_metrics["mcnemar"] is None
    results = load_json(Path(outcome["run_dir"]) / "results.json")
    records = [
        record
        for arm_records in results["datasets"][dataset["dataset_version"]]["arms"].values()
        for record in arm_records
    ]
    assert any(record["status"] == "not_executed" for record in records)
    assert any(
        "budget_exhausted" in (record.get("failure_codes") or [])
        for record in records
    )
    report = (Path(outcome["run_dir"]) / "report.md").read_text(encoding="utf-8")
    assert "指标无效" in report


def test_real_gates_are_honest_and_zero_llm_calls(tmp_path):
    dataset = _frozen_dataset("blind")
    corpus = load_json(FIXTURE_CORPUS)
    invoked = {"count": 0}

    def guarded_llm(messages):
        invoked["count"] += 1
        raise AssertionError("real LLM must not be called for skipped runs")

    def base_settings(**overrides):
        values = {
            "llm_wiki_eval_enabled": True,
            "llm_wiki_eval_judge_prompt_version": JUDGE_PROMPT_VERSION,
            "llm_wiki_eval_max_calls": 10,
            "llm_wiki_eval_max_tokens": 10000,
            "llm_base_url": "",
            "llm_api_key": "",
        }
        values.update(overrides)
        return Settings(**values)

    cases = [
        (
            "disabled",
            Settings(llm_wiki_eval_enabled=False),
            {"allow_llm": True, "max_calls": 10, "max_tokens": 10000},
            "skipped",
            ["eval_disabled"],
        ),
        (
            "opt-in",
            base_settings(),
            {"allow_llm": False, "max_calls": 10, "max_tokens": 10000},
            "skipped",
            ["llm_opt_in_required"],
        ),
        (
            "budget",
            base_settings(),
            {"allow_llm": True, "max_calls": 0, "max_tokens": 10000},
            "skipped",
            ["budget_missing"],
        ),
        (
            "no-snapshot",
            base_settings(),
            {"allow_llm": True, "max_calls": 10, "max_tokens": 10000},
            "not_executed",
            ["missing_source_corpus", "missing_published_wiki"],
        ),
        (
            "credentials",
            base_settings(),
            {
                "allow_llm": True,
                "max_calls": 10,
                "max_tokens": 10000,
                "source_snapshot": corpus,
            },
            "skipped",
            ["missing_llm_credentials"],
        ),
        (
            "bad-snapshot-path",
            base_settings(),
            {
                "allow_llm": True,
                "max_calls": 10,
                "max_tokens": 10000,
                "source_snapshot_path": str(tmp_path / "does-not-exist.json"),
            },
            "not_executed",
            ["snapshot_unavailable"],
        ),
    ]
    for name, settings, extra, expected_status, expected_reasons in cases:
        kwargs = dict(
            datasets=[dataset],
            protocol=PROTOCOL,
            mode="real",
            output_dir=tmp_path,
            settings=settings,
            run_id=f"gate-{name}",
            round=1,
            llm=guarded_llm if name == "credentials" else None,
            judge_llm=guarded_llm if name == "credentials" else None,
            code_version=CODE_VERSION,
        )
        kwargs.update(extra)
        if name == "credentials":
            # only an injected provider is available; do not let fake judge satisfy
            # the judge credential requirement unless explicitly injected
            kwargs["llm"] = None
            kwargs["judge_llm"] = None
        outcome = run_evaluation(**kwargs)
        assert outcome["exit_code"] == 0, name
        assert outcome["execution_status"] == expected_status, name
        assert outcome["skip_reasons"] == expected_reasons, name
        assert outcome["metrics_valid"] is False, name
        assert invoked["count"] == 0
        run_dir = Path(outcome["run_dir"])
        manifest = load_json(run_dir / "manifest.json")
        assert manifest["execution_mode"] == "real", name
        assert manifest["execution_status"] == expected_status, name
        assert manifest["skip_reasons"] == expected_reasons, name
        assert manifest["budget"]["real_llm_calls"] == 0, name
        assert manifest["budget"]["used_calls"] == 0, name
        metrics = load_json(run_dir / "metrics.json")
        assert metrics["metrics_valid"] is False, name
        assert metrics["datasets"][dataset["dataset_version"]]["arms"] == {}, name
        report = (run_dir / "report.md").read_text(encoding="utf-8")
        assert "未执行真实评估" in report, name
        assert "FIXTURE 运行" not in report, name


def test_unsupported_protocol_baseline_is_recorded_not_configured(tmp_path):
    protocol = copy.deepcopy(PROTOCOL)
    protocol["baselines"].append("future_unsupported_baseline")
    outcome = run_evaluation(
        datasets=[load_json(FIXTURE_BLIND)],
        protocol=protocol,
        mode="fixture",
        output_dir=tmp_path,
        settings=Settings(),
        run_id="unsupported-baseline",
        round=1,
        fixture_corpus_path=FIXTURE_CORPUS,
        code_version=CODE_VERSION,
    )
    assert outcome["exit_code"] == 0
    run_dir = Path(outcome["run_dir"])
    manifest = load_json(run_dir / "manifest.json")
    entries = manifest["baselines_not_executed"]
    matching = [
        entry
        for entry in entries
        if entry.get("baseline") == "future_unsupported_baseline"
    ]
    assert matching
    assert matching[0]["arm"] == "cheap_baseline:future_unsupported_baseline"
    assert matching[0]["status"] == "not_executed"
    assert matching[0]["reason"] == "not_configured"
    results = load_json(run_dir / "results.json")
    blind = results["datasets"]["fixture-blind-v1"]
    assert "cheap_baseline:future_unsupported_baseline" not in blind["arms"]
    metrics = load_json(run_dir / "metrics.json")
    assert any(
        entry["baseline"] == "future_unsupported_baseline"
        and entry["status"] == "not_executed"
        and entry["reason"] == "not_configured"
        for entry in metrics["datasets"]["fixture-blind-v1"]["baselines_not_executed"]
    )


def test_cli_validate_freeze_run_and_real_skip(tmp_path, capsys):
    protocol_path = str(DEFAULT_PROTOCOL_PATH)
    rc = evaluation_main(
        [
            "validate",
            "--dataset",
            str(FIXTURE_BLIND),
            "--dataset",
            str(FIXTURE_LEGACY),
            "--protocol",
            protocol_path,
        ],
        settings=Settings(),
    )
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert payload["protocol"]["protocol_id"] == PROTOCOL["protocol_id"]
    assert {item["origin"] for item in payload["datasets"]} == {"fixture"}
    assert "gold_answer" not in json.dumps(payload)

    draft_path = tmp_path / "draft-legacy.json"
    draft = _frozen_dataset("legacy")
    draft["origin"] = "draft"
    draft["frozen_at"] = None
    draft_path.write_text(json.dumps(draft, ensure_ascii=False), encoding="utf-8")
    frozen_path = tmp_path / "frozen-legacy.json"
    rc = evaluation_main(
        [
            "freeze",
            "--input",
            str(draft_path),
            "--output",
            str(frozen_path),
            "--version",
            "cli-frozen-v1",
            "--frozen-at",
            "2026-12-25T02:00:00Z",
            "--protocol",
            protocol_path,
        ],
        settings=Settings(),
    )
    assert rc == 0
    freeze_payload = json.loads(capsys.readouterr().out)
    assert freeze_payload["dataset"]["origin"] == "frozen"
    assert freeze_payload["dataset"]["counts"]["total"] == 43
    frozen = load_json(frozen_path)
    assert frozen["origin"] == "frozen"
    assert frozen["dataset_version"] == "cli-frozen-v1"
    assert load_json(draft_path)["origin"] == "draft"

    rc_again = evaluation_main(
        [
            "freeze",
            "--input",
            str(draft_path),
            "--output",
            str(frozen_path),
            "--version",
            "cli-frozen-v1",
            "--protocol",
            protocol_path,
        ],
        settings=Settings(),
    )
    assert rc_again == 2
    capsys.readouterr()
    assert load_json(frozen_path)["dataset_version"] == "cli-frozen-v1"

    rc_fixture = evaluation_main(
        [
            "run",
            "--mode",
            "fixture",
            "--dataset",
            str(FIXTURE_BLIND),
            "--dataset",
            str(FIXTURE_LEGACY),
            "--protocol",
            protocol_path,
            "--fixture-corpus",
            str(FIXTURE_CORPUS),
            "--output",
            str(tmp_path),
            "--run-id",
            "cli-fixture",
            "--round",
            "1",
        ],
        settings=Settings(),
        code_version=CODE_VERSION,
    )
    assert rc_fixture == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["ok"] is True
    assert summary["fixture"] is True
    assert Path(summary["run_dir"]).is_dir()

    # real mode with a frozen dataset but defaults: honestly skipped, no LLM
    rc_real = evaluation_main(
        [
            "run",
            "--mode",
            "real",
            "--dataset",
            str(frozen_path),
            "--protocol",
            protocol_path,
            "--output",
            str(tmp_path),
            "--run-id",
            "cli-real-skip",
            "--round",
            "1",
        ],
        settings=Settings(),
        code_version=CODE_VERSION,
    )
    assert rc_real == 0
    real_summary = json.loads(capsys.readouterr().out)
    assert real_summary["execution_mode"] == "real"
    assert real_summary["execution_status"] == "skipped"
    assert real_summary["skip_reasons"] == ["eval_disabled"]
    assert real_summary["fixture"] is False
    real_manifest = load_json(tmp_path / "cli-real-skip" / "manifest.json")
    assert real_manifest["budget"]["real_llm_calls"] == 0
    assert real_manifest["skip_reasons"] == ["eval_disabled"]

    # invalid dataset for command exits non-zero
    bad_path = tmp_path / "bad.json"
    bad_path.write_text("{}", encoding="utf-8")
    rc_bad = evaluation_main(
        ["validate", "--dataset", str(bad_path), "--protocol", protocol_path],
        settings=Settings(),
    )
    assert rc_bad == 2
    err = json.loads(capsys.readouterr().err)
    assert err["ok"] is False


def test_settings_defaults_env_and_docs_contracts(tmp_path, monkeypatch):
    defaults = Settings()
    assert defaults.llm_wiki_eval_enabled is False
    assert defaults.llm_wiki_eval_max_calls == 0
    assert defaults.llm_wiki_eval_max_tokens == 0
    assert defaults.llm_wiki_eval_judge_prompt_version == JUDGE_PROMPT_VERSION
    assert defaults.llm_wiki_eval_judge_model == ""
    assert defaults.llm_wiki_eval_data_dir == "artifacts/evaluation/datasets"
    assert defaults.llm_wiki_eval_output_dir == "artifacts/evaluation"
    assert defaults.llm_wiki_enabled is False
    assert defaults.llm_wiki_query_mode == "off"

    monkeypatch.setenv("LLM_WIKI_EVAL_ENABLED", "true")
    monkeypatch.setenv("LLM_WIKI_EVAL_MAX_CALLS", "12")
    monkeypatch.setenv("LLM_WIKI_EVAL_MAX_TOKENS", "3456")
    monkeypatch.setenv("LLM_WIKI_EVAL_JUDGE_MODEL", "judge-model-x")
    monkeypatch.setenv("LLM_WIKI_EVAL_JUDGE_PROMPT_VERSION", "judge-v9")
    monkeypatch.setenv("LLM_WIKI_EVAL_DATA_DIR", "/data/eval")
    monkeypatch.setenv("LLM_WIKI_EVAL_OUTPUT_DIR", "/out/eval")
    parsed = Settings.from_env()
    assert parsed.llm_wiki_eval_enabled is True
    assert parsed.llm_wiki_eval_max_calls == 12
    assert parsed.llm_wiki_eval_max_tokens == 3456
    assert parsed.llm_wiki_eval_judge_model == "judge-model-x"
    assert parsed.llm_wiki_eval_judge_prompt_version == "judge-v9"
    assert parsed.llm_wiki_eval_data_dir == "/data/eval"
    assert parsed.llm_wiki_eval_output_dir == "/out/eval"

    env_example = (REPO / "deploy" / ".env.example").read_text(encoding="utf-8")
    assert "LLM_WIKI_EVAL_ENABLED=false" in env_example
    assert "LLM_WIKI_EVAL_MAX_CALLS=0" in env_example
    assert "LLM_WIKI_EVAL_MAX_TOKENS=0" in env_example
    assert "LLM_WIKI_EVAL_JUDGE_PROMPT_VERSION=llm-wiki-eval-judge-v1" in env_example
    assert "LLM_WIKI_EVAL_JUDGE_MODEL=" in env_example
    assert "LLM_WIKI_EVAL_DATA_DIR=artifacts/evaluation/datasets" in env_example
    assert "LLM_WIKI_EVAL_OUTPUT_DIR=artifacts/evaluation" in env_example
    assert "sk-" not in env_example
    assert "ghp_" not in env_example

    compose = (REPO / "deploy" / "docker-compose.yml").read_text(encoding="utf-8")
    for key in (
        "LLM_WIKI_EVAL_ENABLED",
        "LLM_WIKI_EVAL_MAX_CALLS",
        "LLM_WIKI_EVAL_MAX_TOKENS",
        "LLM_WIKI_EVAL_JUDGE_PROMPT_VERSION",
        "LLM_WIKI_EVAL_JUDGE_MODEL",
        "LLM_WIKI_EVAL_DATA_DIR",
        "LLM_WIKI_EVAL_OUTPUT_DIR",
    ):
        assert key in compose

    readme = (REPO / "deploy" / "README.md").read_text(encoding="utf-8")
    ops = (REPO / "deploy" / "OPS.md").read_text(encoding="utf-8")
    evaluation_doc = (REPO / "docs" / "llm-wiki" / "evaluation.md").read_text(
        encoding="utf-8"
    )
    for doc in (readme, ops, evaluation_doc):
        assert "fixture" in doc.lower() or "FIXTURE" in doc
        assert "real" in doc.lower() or "真实" in doc
        assert "provisional" in doc
        assert "not_executed" in doc or "skipped" in doc
        assert "--allow-llm" in doc or "LLM_WIKI_EVAL_ENABLED" in doc
        assert "DRAFT_SECRET_SHOULD_NOT_LEAK" not in doc
    assert "mcnemar_exact_two_sided" in evaluation_doc
    assert "0.001953125" in evaluation_doc or "McNemar" in evaluation_doc
    assert "双人独立标注" in evaluation_doc
    assert "owner" in evaluation_doc
    assert "freeze" in evaluation_doc
