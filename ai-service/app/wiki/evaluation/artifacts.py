from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

from ..errors import sanitize_error_text
from .dataset import canonical_json, save_json, sha256_json
from .errors import EvaluationError
from .schemas import SCHEMA_VERSION


def sanitize_error(value: Any, secrets: tuple[str, ...] | list[str] = ()) -> str:
    return sanitize_error_text(value, secrets)


def redact_notes(value: Any, secrets: tuple[str, ...] | list[str] = ()) -> str:
    text = sanitize_error_text(value, secrets)
    return text[:200]


def git_code_version(repo_root: str | Path | None = None) -> dict:
    cwd = Path(repo_root) if repo_root else Path(__file__).resolve().parents[4]
    commit = "unknown"
    dirty = False
    try:
        result = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=str(cwd),
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
        if result.returncode == 0 and result.stdout.strip():
            commit = result.stdout.strip()
        status = subprocess.run(
            ["git", "status", "--porcelain"],
            cwd=str(cwd),
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
        if status.returncode == 0:
            dirty = bool(status.stdout.strip())
    except Exception:
        return {"git_commit": "unknown", "dirty": False}
    return {"git_commit": commit, "dirty": dirty}


def reproducibility_config_hash(manifest: dict) -> str:
    subset = {
        "protocol": manifest.get("protocol"),
        "datasets": [
            {
                "dataset_version": item.get("dataset_version"),
                "dataset_kind": item.get("dataset_kind"),
                "origin": item.get("origin"),
                "sha256": item.get("sha256"),
                "counts": item.get("counts"),
            }
            for item in (manifest.get("datasets") or [])
        ],
        "arms": manifest.get("arms"),
        "baselines": manifest.get("baselines"),
        "top_k": manifest.get("top_k"),
        "model": {
            "answer_model": (manifest.get("model") or {}).get("answer_model"),
            "judge_model": (manifest.get("model") or {}).get("judge_model"),
        },
        "judge": manifest.get("judge"),
        "snapshots": manifest.get("snapshots"),
    }
    return sha256_json(subset)


def write_run_directory(
    output_root: str | Path,
    run_id: str,
    *,
    manifest: dict,
    protocol: dict,
    datasets: list[dict],
    results: dict,
    metrics: dict,
    report: str,
) -> Path:
    base = Path(output_root)
    run_dir = base / run_id
    if run_dir.exists():
        raise EvaluationError(f"run directory already exists: {run_dir}")
    try:
        run_dir.mkdir(parents=True, exist_ok=False)
        save_json(run_dir / "manifest.json", manifest)
        save_json(run_dir / "protocol.json", protocol)
        datasets_dir = run_dir / "datasets"
        datasets_dir.mkdir(parents=True, exist_ok=True)
        for dataset in datasets:
            version = str(dataset.get("dataset_version") or "dataset")
            save_json(datasets_dir / f"{version}.json", dataset)
        save_json(run_dir / "results.json", results)
        save_json(run_dir / "metrics.json", metrics)
        (run_dir / "report.md").write_text(report, encoding="utf-8")
    except EvaluationError:
        raise
    except Exception as exc:
        raise EvaluationError(f"failed to write run artifacts: {exc}") from exc
    return run_dir


def _fmt_rate(value: Any) -> str:
    try:
        return f"{float(value) * 100:.2f}%"
    except (TypeError, ValueError):
        return "n/a"


def _render_arm_table(arms: dict[str, dict]) -> list[str]:
    lines = [
        "| Arm | 类型 | 查询模式 | 正确率 | 引用支持率 | Gold 覆盖 | 正确/总数 | 回答数 |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for arm_id, data in arms.items():
        lines.append(
            "| {arm} | {kind} | {mode} | {acc} | {cit} | {gold} | {correct}/{total} | {answered} |".format(
                arm=arm_id,
                kind=data.get("arm_kind", ""),
                mode=data.get("query_mode", ""),
                acc=_fmt_rate(data.get("accuracy")),
                cit=_fmt_rate(data.get("citation_support_rate", data.get("citation_support"))),
                gold=_fmt_rate(data.get("gold_coverage")),
                correct=data.get("correct_count", 0),
                total=data.get("total", 0),
                answered=data.get("answered_count", 0),
            )
        )
    return lines


def _render_comparison(name: str, comparison: dict) -> list[str]:
    lines = [
        f"**{name}** — `{comparison.get('method', '')}`，比较 `{comparison.get('comparison', '')}`，alpha={comparison.get('alpha', '')}，exploratory={comparison.get('exploratory', False)}",
        "",
        f"- n={comparison.get('n', 0)}，b={comparison.get('b', 0)}，c={comparison.get('c', 0)}，p={comparison.get('p_value', 1.0):.6g}，significant={comparison.get('significant', False)}",
        f"- contingency table: both_correct={comparison.get('a', 0)}，only_{comparison.get('baseline_arm', 'baseline')}_correct={comparison.get('b', 0)}，only_{comparison.get('primary_arm', 'primary')}_correct={comparison.get('c', 0)}，both_incorrect={comparison.get('d', 0)}",
    ]
    complete = comparison.get("complete_case") or {}
    if complete:
        lines.append(
            f"- complete-case: n={complete.get('n', 0)}，b={complete.get('b', 0)}，c={complete.get('c', 0)}，p={complete.get('p_value', 1.0):.6g}"
        )
    lines.append("")
    return lines


def render_report(manifest: dict, metrics: dict) -> str:
    lines: list[str] = []
    mode = manifest.get("execution_mode", "")
    status = manifest.get("execution_status", "")
    lines.append(f"# LLM Wiki 评估报告（{mode}）")
    lines.append("")
    if mode == "fixture":
        lines.append(
            "> **FIXTURE 运行：合成题集、合成快照与假 LLM/假 judge，仅用于验证评估工具正确性与可复现性，非真实评估结论。**"
        )
        lines.append("")
    lines.append(
        "> **AI judge 判定为 provisional，仅作参考，不替代人工/owner 最终裁决。**"
    )
    lines.append("")
    if status in ("not_executed", "skipped"):
        lines.append(
            f"> **执行状态：{status}。未执行真实评估，未产生可报告的真实指标，也未发起真实 LLM 调用。**"
        )
        reasons = manifest.get("skip_reasons") or []
        if reasons:
            lines.append(f"> 原因：{', '.join(str(reason) for reason in reasons)}")
        lines.append("")

    round_value = manifest.get("round", 1)
    lines.append("## 运行信息")
    lines.append("")
    lines.append(f"- run_id: `{manifest.get('run_id', '')}`")
    lines.append(f"- 轮次（round）: `{round_value}`")
    lines.append(f"- 执行模式/状态: `{mode}` / `{status}`")
    lines.append(f"- 协议: `{(manifest.get('protocol') or {}).get('protocol_id', '')}` (sha256 `{(manifest.get('protocol') or {}).get('sha256', '')}`)")
    model = manifest.get("model") or {}
    lines.append(
        f"- 模型: answer=`{model.get('answer_model', '')}`，judge=`{model.get('judge_model', '')}`，llm_configured={model.get('llm_configured', False)}"
    )
    judge = manifest.get("judge") or {}
    lines.append(
        f"- Judge: kind=`{judge.get('kind', '')}`，prompt=`{judge.get('prompt_version', '')}`，rubric=`{judge.get('rubric_version', '')}`，provisional=`{judge.get('provisional', True)}`"
    )
    budget = manifest.get("budget") or {}
    lines.append(
        f"- 预算: max_calls={budget.get('max_calls', 0)}，max_tokens={budget.get('max_tokens', 0)}，used_calls={budget.get('used_calls', 0)}，used_tokens={budget.get('used_tokens', 0)}，real_llm_calls={budget.get('real_llm_calls', 0)}，fake_llm_calls={budget.get('fake_llm_calls', 0)}，fake_judge_calls={budget.get('fake_judge_calls', 0)}，exhausted={budget.get('exhausted', False)}"
    )
    code_version = manifest.get("code_version") or {}
    lines.append(
        f"- 代码版本: `{code_version.get('git_commit', 'unknown')}`，dirty={code_version.get('dirty', False)}"
    )
    lines.append(
        f"- 时间: {manifest.get('started_at', '')} → {manifest.get('finished_at', '')}（duration_ms={manifest.get('duration_ms', 0)}）"
    )
    lines.append("")

    snapshots = manifest.get("snapshots") or {}
    if snapshots:
        source = snapshots.get("source") or {}
        wiki = snapshots.get("wiki") or {}
        lines.append("## 语料与快照范围")
        lines.append("")
        lines.append(
            f"- 源快照: raw={source.get('raw_pages', 0)}，filtered={source.get('filtered_pages', 0)}，excluded={source.get('excluded_pages', 0)}，chunks={source.get('chunks', 0)}，excludes_wiki_subtree={source.get('excludes_wiki_subtree', False)}，root=`{source.get('wiki_root_title', '')}`，space=`{source.get('space_slug', '')}`，sha256=`{source.get('sha256', '')}`"
        )
        lines.append(
            f"- Wiki 快照: raw={wiki.get('raw_pages', 0)}，published={wiki.get('published_pages', 0)}，excluded_unpublished={wiki.get('excluded_unpublished', 0)}，chunks={wiki.get('chunks', 0)}，sha256=`{wiki.get('sha256', '')}`"
        )
        lines.append("")

    datasets_meta = manifest.get("datasets") or []
    if datasets_meta:
        lines.append("## 数据集范围")
        lines.append("")
        for meta in datasets_meta:
            counts = meta.get("counts") or {}
            lines.append(
                f"- `{meta.get('dataset_version', '')}`: kind={meta.get('dataset_kind', '')}，origin={meta.get('origin', '')}，total={counts.get('total', 0)}，by_category={counts.get('by_category', {})}，scope={meta.get('corpus_scope', '')}，sha256=`{meta.get('sha256', '')}`"
            )
        lines.append("")

    lines.append("## 结果")
    lines.append("")
    if status in ("not_executed", "skipped") or not metrics.get("metrics_valid"):
        if status not in ("not_executed", "skipped"):
            lines.append(
                "运行未完整完成，指标无效（不宣称统计显著）；原因/状态见 manifest 与 results。"
            )
        else:
            lines.append("真实评估未执行；未展示任何 fixture 或伪造指标。")
        lines.append("")
    else:
        ai_section = metrics.get("ai_provisional") or {}
        datasets_metrics = ai_section.get("datasets") or {}
        for dataset_version, dataset_metrics in datasets_metrics.items():
            kind = dataset_metrics.get("dataset_kind", "")
            label = "盲评集" if kind == "blind" else "旧题回归集"
            lines.append(
                f"### {label} `{dataset_version}`（origin={dataset_metrics.get('origin', '')}）"
            )
            lines.append("")
            lines.extend(_render_arm_table(dataset_metrics.get("arms") or {}))
            lines.append("")
            comparisons = dataset_metrics.get("comparisons") or {}
            if comparisons.get("primary"):
                comparison_label = (
                    "主比较（盲评）"
                    if kind == "blind"
                    else "旧题回归配对比较（探索性）"
                )
                lines.extend(
                    _render_comparison(comparison_label, comparisons["primary"])
                )
            if kind == "legacy":
                legacy = dataset_metrics.get("legacy_regression") or {}
                lines.append(
                    f"- 旧题回归: regressions={legacy.get('regressions', 0)}，improvements={legacy.get('improvements', 0)}，unchanged_correct={legacy.get('unchanged_correct', 0)}，unchanged_incorrect={legacy.get('unchanged_incorrect', 0)}"
                )
                lines.append("")
            for idx, comparison in enumerate(comparisons.get("exploratory") or [], start=1):
                lines.extend(
                    _render_comparison(f"探索性比较 {idx}", comparison)
                )
            categories = dataset_metrics.get("category_breakdown") or {}
            if categories:
                lines.append("类别拆分：")
                lines.append("")
                lines.append(
                    "| 类别 | Arm | 正确率 | 引用支持率 | Gold 覆盖 | 正确/总数 |"
                )
                lines.append("|---|---|---|---|---|---|")
                for category, arms in categories.items():
                    for arm_id, arm_metrics in arms.items():
                        lines.append(
                            "| {cat} | {arm} | {acc} | {cit} | {gold} | {correct}/{total} |".format(
                                cat=category,
                                arm=arm_id,
                                acc=_fmt_rate(arm_metrics.get("accuracy")),
                                cit=_fmt_rate(arm_metrics.get("citation_support_rate")),
                                gold=_fmt_rate(arm_metrics.get("gold_coverage")),
                                correct=arm_metrics.get("correct_count", 0),
                                total=arm_metrics.get("total", 0),
                            )
                        )
                lines.append("")
        human = metrics.get("human_adjudicated") or {}
        lines.append("### 人工/owner 裁决")
        lines.append("")
        if not human.get("provided"):
            lines.append("未提供人工裁决 overlay；`human_adjudication` 字段均为 `null`。")
        else:
            lines.append(
                f"已提供 overlay：entries={human.get('entries', 0)}，覆盖判定={human.get('covered_verdicts', 0)}；统计口径为人工裁决覆盖题，未覆盖题不混入人工结论。"
            )
            human_datasets = human.get("datasets") or {}
            for dataset_version, dataset_metrics in human_datasets.items():
                arms = dataset_metrics.get("arms") or {}
                if arms:
                    lines.append("")
                    lines.extend(_render_arm_table(arms))
        lines.append("")

    lines.append("## 脱敏与产物说明")
    lines.append("")
    redaction = manifest.get("redaction") or {}
    lines.append(
        f"- 产物仅保存脱敏后的题集/协议快照、manifest、各题结构化结果、统计与报告；raw_answers_stored={redaction.get('raw_answers_stored', False)}，raw_evidence_stored={redaction.get('raw_evidence_stored', False)}，secrets_stored={redaction.get('secrets_stored', False)}。"
    )
    lines.append("- 不包含密钥、密码、真实 `.env` 内容、文档正文、原始回答/证据全文或 judge 自由文本理由。")
    lines.append("")
    return "\n".join(lines)


__all__ = [
    "SCHEMA_VERSION",
    "git_code_version",
    "redact_notes",
    "render_report",
    "reproducibility_config_hash",
    "sanitize_error",
    "write_run_directory",
]
