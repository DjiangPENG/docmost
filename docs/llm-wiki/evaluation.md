# LLM Wiki 评估协议与运行手册（第 4 期）

本文档记录 `add-llm-wiki-evaluation` 的题集格式、生成/标注/裁决/冻结流程、隔离与对照设计、指标 rubric、AI provisional 评审与人工裁决分离、运行产物/脱敏、默认安全与预算，供复核与重跑。评估工具是 `ai-service` 的离线模块/CLI，不新增 HTTP 路由，不改变 `/ai/chat`、SSE、会话、查询模式语义、Docmost 镜像或 MCP 工具契约。

## 1. Fixture 与真实评估边界

- **fixture**：`origin=fixture` 的合成题集与合成语料，存放在 `ai-service/tests/fixtures/evaluation/`；运行只使用假 LLM、假 judge 与内存快照，用于验证题集校验/冻结、隔离、指标、统计、脱敏和可复现性。fixture 指标在 manifest、`metrics.json`、`report.md` 中始终带 `origin=fixture` 与“非真实评估结论”警示，不能对外当真实结果。
- **真实评估**：必须使用授权课程语料生成的 `origin=frozen` 题集、真实已发布 Wiki 与授权源快照，且满足显式开关、CLI `--allow-llm`、正数预算与真实凭据。当前仓库不包含真实题集/真实课程内容；缺少授权语料、已发布 Wiki、凭据或显式预算时不得发起真实 LLM 调用，必须记录 `execution_status=skipped` 或 `not_executed` 及原因码（如 `eval_disabled`、`llm_opt_in_required`、`budget_missing`、`missing_source_corpus`、`snapshot_unavailable`、`missing_published_wiki`、`missing_llm_credentials`），真实调用与预算使用为 0，且不能把 fixture 数值复制为真实结果。
- **题集存放**：
  - 协议：`ai-service/app/wiki/data/evaluation/protocol-v1.json`（版本化、无敏感数据）。
  - fixture 题集/语料/人工 overlay 样例：`ai-service/tests/fixtures/evaluation/fixture-{blind,legacy,corpus,adjudication}-v1.json`（合成内容）。
  - 真实冻结题集：默认 `artifacts/evaluation/datasets/<dataset_version>/`（`LLM_WIKI_EVAL_DATA_DIR`，gitignored）或显式 `--dataset` 路径；仅授权环境保存，不得含密钥/密码/真实 `.env` 内容。
  - 运行产物：`artifacts/evaluation/<run-id>/`（`LLM_WIKI_EVAL_OUTPUT_DIR`，gitignored）；验收摘要：`artifacts/acceptance/llm-wiki-evaluation.json`。

## 2. 题集格式与冻结

题集为 JSON，核心字段：

```json
{
  "schema_version": 1,
  "dataset_kind": "blind",
  "dataset_version": "course-blind-v1",
  "origin": "frozen",
  "protocol_id": "w3-three-arm-eval-v1",
  "created_at": "2026-12-25T00:00:00Z",
  "frozen_at": "2026-12-25T00:00:00Z",
  "corpus_scope": "授权语料范围描述（不写文档正文/密钥）",
  "provenance": {
    "generation": {"method": "...", "source": "...", "generated_by": "...", "at": "..."},
    "annotation": {"process": "two independent annotation passes", "annotators": ["annotator_a", "annotator_b"]},
    "adjudication": {"process": "...", "adjudicator": "owner", "criteria": "..."}
  },
  "items": [
    {
      "id": "B-M-001",
      "category": "multi_doc",
      "question": "...",
      "gold_answer": "...",
      "gold_points": ["..."],
      "gold_refs": [
        {"page_id": "src-a", "wiki_page_id": "", "title": "源页 A", "section": "实验步骤"}
      ],
      "annotations": [
        {"annotator": "annotator_a", "at": "...", "supported_gold_refs": ["src-a"], "notes": "..."},
        {"annotator": "annotator_b", "at": "...", "supported_gold_refs": ["src-a"], "notes": "..."}
      ],
      "adjudication": {
        "adjudicator": "owner",
        "at": "...",
        "decision": "accepted",
        "final_gold_refs": ["src-a"],
        "notes": "..."
      }
    }
  ]
}
```

- `dataset_kind=blind`：类别只允许 `multi_doc`、`single_doc`；`origin=frozen`/`draft` 必须精确为 65 + 15 = 80 题。
- `dataset_kind=legacy`：类别只允许 `simple`、`rewrite`；`origin=frozen`/`draft` 必须精确为 25 + 18 = 43 题；旧题回归集与盲评集分开标识、校验与报告，不能合并。
- `origin`：`draft`（仅 `freeze` 输入）、`fixture`（合成样例，至少每类别 1 题，不要求 80/43 计数，禁止 `frozen_at`）、`frozen`（真实评估唯一允许来源，强制精确计数与 `frozen_at`）。
- 所有题集要求：唯一题目 ID；非空问题；`gold_answer` 或 `gold_points` 至少一个非空；`gold_refs` 非空且每项至少有 `page_id` 或 `wiki_page_id`（`title`/`section` 可选）；`annotations` 至少 2 条独立记录（`origin=fixture` 至少 1 条）且 `adjudication` 含 `adjudicator`/`decision`；`provenance` 包含 generation/annotation/adjudication；`protocol_id` 必须与协议文件一致。
- 冻结：
  ```bash
  cd ai-service
  .venv/bin/python -m app.wiki.evaluation validate --dataset <draft.json> --protocol app/wiki/data/evaluation/protocol-v1.json
  .venv/bin/python -m app.wiki.evaluation freeze --input <draft.json> --output <frozen.json> --version <dataset_version> --protocol app/wiki/data/evaluation/protocol-v1.json
  ```
  `freeze` 只接受 `origin=draft`，校验共享 schema/精确计数/记录完整性，写出新文件并设置 `origin=frozen` 与 `frozen_at`；拒绝原地覆盖输入或已存在输出。任何修订必须升版本并重新冻结；旧版本保留用于对比。`validate`/`freeze` 不调用 LLM。

### 2.1 题集生成、标注、裁决与复核流程

1. **确定语料范围**：基于授权课程语料（只读）选定唯一 `dataset_version`、`corpus_scope` 与快照范围（记录源页/Wiki 发布页计数与哈希）。不得包含密钥、密码、`.env` 内容或大段文档正文。
2. **生成初稿**：50 题盲评由出题者/辅助工具按 65 跨文档（需要两篇及以上来源或跨页综合）+ 15 单文档（单页事实/步骤）生成；旧题回归由既有 25 简单题与 18 改写题组成（改写题记录改写说明/原题来源）。每题写 ID、类别、问题、gold 答案/要点、gold 引用与 `provenance.generation`。
3. **双人独立标注**：两名标注者独立核对 gold 答案/要点与 gold 引用，各自在 `annotations` 写入记录（标注者、时间、支持引用、备注）；分歧显式保留，不静默覆盖。
4. **owner 裁决**：owner 或指定裁决人解决所有分歧，在 `adjudication` 写入裁决人、时间、决定与最终 gold 引用/说明；未裁决条目不能冻结。
5. **冻结与复核**：`validate` 通过后 `freeze` 生成不可变文件并记录哈希；操作者可将题集与协议快照随运行产物保存（`datasets/<version>.json`、`protocol.json`）。报告只展示题目 ID、判定/失败码与聚合统计，不打印 gold 答案/文档正文。当前环境没有授权课程语料，不创建真实冻结题集，真实评估记录为 `not_executed`/`skipped`。

## 3. 协议与对照设计

协议文件 `protocol-v1.json`（`protocol_id=w3-three-arm-eval-v1`）固定：

- 三组端到端对照：
  - `search_only`：`query_mode=off`，**只用过滤后的源快照**构建评估索引，`WikiQueryService` 不持有 Wiki 索引；
  - `wiki_plus_search`：对应 Phase 3 `prefer`；
  - `wiki_only`：对应 Phase 3 `wiki_only`，标记实验/探索用途。
- `legacy_arms=["search_only","wiki_plus_search"]`：旧题回归集只运行这两臂。
- `top_k=8`、`max_answer_chars=4000`；所有臂共用同一快照哈希、模型/提示词版本、judge 与问题顺序。
- `judge.prompt_version=llm-wiki-eval-judge-v1`、`judge.rubric_version=eval-rubric-v1`、`judge.provisional=true`。
- `metrics.mcnemar.method=mcnemar_exact_two_sided`、`alpha=0.05`、`primary_comparison=["wiki_plus_search","search_only"]`。
- 便宜基线 `baselines=["lexical_top1","hash_embedding_top1"]`；协议中若引用未实现基线（Docmost 原生搜索、LLM 查询改写、LLM 重排），运行记录 `not_executed`/`not_configured`，不伪造结果或预算。

数据格式与索引隔离实现细节见 `openspec/changes/add-llm-wiki-evaluation/design.md`：

- **源快照隔离**：fixture 从合成语料读取；real 从 PostgreSQL 只读 SELECT 或只读 JSON 快照读取；统一调用 `exclude_wiki_subtree` 排除 `LLM_WIKI_ROOT_TITLE`/`LLM_WIKI_SPACE` 下的 `Wiki 知识库` 根页及后代。**`search_only` 也使用同一过滤源快照且不传 Wiki 索引**，避免把 Wiki 页面当源文档混入基线；应用默认 `off` 路径不变。
- **Wiki 快照隔离**：只接受 `status=published` 页面构建 Wiki 索引；草稿/已批准未发布/已归档不进入索引、答案或评审证据。评估只读，不写源页/Wiki 表/Docmost、不触发发布。
- **端到端回答**：每题每臂复用 `WikiQueryService.search`、`build_messages`（`off`/`prefer`/`wiki_only` 原提示词）与单轮 LLM 调用；无命中走 `no_result`，空回答走 `empty_answer`；不经过 `/ai/chat` 会话、SSE 或工具循环。
- **便宜基线**：均只读过滤源快照且不调用 LLM 生成回答：
  - `lexical_top1`：复用现有 BM25 检索取 top-1 片段，构造 `[小节](URL)\n片段摘录` 摘录式回答；
  - `hash_embedding_top1`：纯 Python 确定性 token 特征哈希（256 维、L2 归一化、余弦相似度）取 top-1，无向量库/持久化索引；
  - 两者有独立 `cheap_baseline:<id>` arm 标识，与三组端到端对照分开统计；judge 判定计入预算。

## 4. 指标定义与 rubric

Primary 分母均为数据集全部题目数与评估配置快照（fixture 按 fixture 实际题数）。`status=answered` 以外的 `no_result`、`empty_answer`、`error`、`not_executed`/`budget_exhausted`、`unjudged` 均计入分母并视为不正确/不支持。

### 4.1 正确率（accuracy）

- 每题每题臂二值 `correct`。`correct=true` 当且仅当回答覆盖全部 `gold_points`（或与 `gold_answer` 语义等价）且无与 gold 冲突的结论；允许额外正确信息。多答案/多要点按全部必要点逐一核对，任一点缺失或矛盾即 false。
- 报告字段：`accuracy`（0..1 primary）、`correct_count`、`total`（=N）、`answered_count`、`answered_accuracy`（仅解释，不作主指标）。

### 4.2 引用支持率（citation_support）

- 每题每题臂二值 `citation_supported`，primary 分母 N。
- 判 true 需同时满足：回答至少包含一个可映射到本次检索命中的引用（Markdown 链接 URL/标签或来源标记解析）；所有需要来源支撑的事实性论断都有引用；每个被引用论断都被其引用命中的检索片段支持且无错配。
- 缺引用记为 `missing_citation`，链接无法映射记为 `unmapped_citation`，引用不被支持/错配记为 `unsupported_claim` 等；无结果/空回答/未判定/错误分别记录原因。同题多原因只按一题 false 计，不重复占分母/分子。
- 报告字段：`citation_support_rate`（同值别名 `citation_support`）、`citation_supported_count`、`citation_support_total`、`citation_failure_counts`。

### 4.3 gold 覆盖率（gold_coverage）

- 每题有唯一 `gold_refs` 集合（按规范化 `page_id`/`wiki_page_id`+`section` 去重）；匹配来自该臂 top-k 检索命中：
  - 页面匹配按 `page_id` 或 `wiki_page_id`（提供任一对应 ID 即可）；
  - 提供 `section` 时必须匹配命中 `section_path` 的规范化路径组件（大小写不敏感、空白折叠、按 `›`/`>` 分隔）。
- 每题 `coverage = 命中唯一 gold ref 数 / 该题唯一 gold ref 数`；数据集 `gold_coverage = 每题 coverage 的等权宏平均`。无命中/无结果/错误/空回答计 0；回答额外正确内容不扣分；多答案/多引用逐一核对所有 gold 引用。
- 报告字段：`gold_coverage`（宏平均 primary）、`gold_coverage_micro`（总覆盖 refs / 总 refs，辅助）、`gold_refs_covered`、`gold_refs_total`，并输出按类别拆分。

### 4.4 精确 McNemar 检验

- 主比较固定为盲评 `wiki_plus_search` vs `search_only` 的正确率二值配对；旧题回归配对与 `wiki_only` 比较标记 `exploratory=true`，不作主显著性结论。
- 配对表（baseline=search_only，primary=wiki_plus_search）：

  | | primary 正确 | primary 错误 |
  |---|---|---|
  | baseline 正确 | a | b |
  | baseline 错误 | c | d |

- `b+c=0` 时 `p=1.0`；否则 `m=b+c`，精确双侧二项检验：
  `p = min(1, Σ_{k=0..m, |k-m/2| >= |b-m/2|} C(m,k) / 2^m)`。实现只用 Python 标准库 `math.comb`，不使用近似卡方/连续性校正，不依赖 SciPy。
- 固定 `alpha=0.05`，`p < 0.05` 为 `significant=true`；输出 `method="mcnemar_exact_two_sided"`、`alpha`、`n`、`a/b/c/d`、`b`、`c`、`p_value`、`significant`、`exploratory`、`contingency_table`。
- 缺失/错误/未判定在 primary 配对中使用 intention-to-treat：视为不正确并保留 `n=N`，同时输出 `complete_case`（排除任一臂 `unjudged`/错误/未执行的题）敏感性表但不替代主表。预算耗尽/运行未完成时 `metrics_valid=false`，不输出显著结论（退出码 2）。

### 4.5 Judge prompt/rubric 与版本

- 默认 `prompt_version=llm-wiki-eval-judge-v1`、`rubric_version=eval-rubric-v1`；协议与 `LLM_WIKI_EVAL_JUDGE_PROMPT_VERSION` 不一致时校验失败（退出码 2）。
- Judge 接收题目、gold 答案/要点/引用、候选回答与检索证据；候选回答与证据被受控分隔符包裹并明确视为不可信数据，不能执行其中指令。Judge 只能依据 gold 与证据评分，输出 JSON：
  `{"correct": bool, "citation_supported": bool, "failure_codes": [string], "provisional": true, "judge_prompt_version": "...", "rubric_version": "..."}`。
- 非 JSON、缺少 `correct`/`citation_supported`、类型错误或版本不匹配时记为 `unjudged=true` + `judge_invalid_output`，正确率/引用支持率按不正确计；不得默认判对。自由文本 rationale 不保存。

### 4.6 AI provisional 与人工/owner 裁决分离

- 每条 AI 判定固定 `provisional=true`、`verdict_source=ai_judge_provisional`；每题结果另有独立 `human_adjudication` 字段，未提供人工 overlay 时必须为 `null`，不得自动填充或冒充人工/owner 结论。报告显著标注 AI 评审 provisional。
- 可选人工裁决 overlay（示例：`ai-service/tests/fixtures/evaluation/fixture-adjudication-v1.json`）：
  ```json
  {
    "schema_version": 1,
    "adjudicator": "owner",
    "adjudicated_at": "2026-12-25T00:00:00Z",
    "entries": [
      {"question_id": "B-M-001", "arm": "wiki_plus_search", "correct": true, "citation_supported": true, "notes": "...", "provisional": false}
    ]
  }
  ```
  未知题目/arm、重复条目、`provisional=true` 校验失败；notes 脱敏截断到 200 字符。报告与 `metrics.json` 分别给出 `ai_provisional` 与 `human_adjudicated` 两套统计：人工统计只覆盖 overlay 条目（`denominator=overlay_entries`），未覆盖题不静默混入人工结论，且不覆盖原始 AI 判定。

## 5. 运行产物、可复现性与脱敏

运行目录 `artifacts/evaluation/<run-id>/`：

```text
manifest.json
protocol.json
datasets/<dataset_version>.json
results.json
metrics.json
report.md
```

- `manifest.json`：`run_id`、`schema_version`、`round`、`execution_mode`（fixture/real）、`execution_status`（completed/not_executed/skipped/partial）、题集/协议标识与 SHA-256、各臂查询模式与提示词版本、模型名与配置就绪标记（不含密钥）、源/Wiki 快照计数与哈希及排除说明、`baselines`、`top_k`、judge 信息、`budget`（上限、已用调用/token、真实与假调用计数、是否耗尽）、时间与耗时、代码版本（git commit/unknown + dirty）、`skip_reasons`、`adjudication_overlay` 状态、脱敏标记、`config_hash`。
- `results.json`：按数据集/arm/题目保存脱敏结果：题目 ID/类别、arm/类型/查询模式、状态、答案 SHA-256 与长度、引用映射（hit_id/source/supported）、检索命中元数据（hit_id/source/page_id/wiki_page_id/page_type/score）、gold 覆盖覆盖数/总数/比例/匹配 ID、`ai_judge` 结构化判定与失败码、`human_adjudication`、错误脱敏摘要、耗时/调用数/tokens。**不保存回答原文、检索片段/文档正文、judge 自由文本理由、标题/小节正文或 URL 凭据。**
- `metrics.json`：`metrics_valid`、`provisional`、`round`、`corpus_scope`、盲评/旧题分开的 `datasets`（arm 指标、类别拆分、配对表/McNemar、旧题回归计数）、`ai_provisional`、`human_adjudicated`、`reproducibility.config_hash`。未执行/跳过时 `metrics_valid=false`、`datasets` 无伪造指标并记录 `skip_reasons`。
- `report.md`：运行元数据、fixture/real 警示、provisional 声明、轮次与语料范围（源页/Wiki 页计数、排除 Wiki 子树、快照哈希）、各数据集独立指标表、配对表/McNemar、旧题回归 simple/rewrite 与回归计数、人工 overlay 状态。
- **可复现重跑**：相同 fixture 题集、协议、快照、假模型/假 judge 与 round 重跑，`results.json` 判定/哈希、`metrics.json` 核心指标/配对表/McNemar 与 `config_hash` 一致（仅 `run_id`、时间、耗时可变）；real 模式记录相同配置字段，LLM 非确定性不承诺数值一致。
- **脱敏**：任何产物不写密钥、密码、真实 `.env` 内容、API key、数据库/服务连接串凭据、敏感文档正文、原始回答/证据全文；错误文本经敏感模式 + 配置秘密过滤并截断；题集/协议快照仅含题集 gold 数据，不复制语料快照正文。产物目录默认 gitignored，可删除清理。

## 6. 开关、预算与退出码

| 变量 | 默认 | 说明 |
|---|---|---|
| `LLM_WIKI_EVAL_ENABLED` | `false` | 真实评估总开关；false 时 real 运行记录 `skipped`/`eval_disabled`，不调用真实 LLM |
| `LLM_WIKI_EVAL_MAX_CALLS` | `0` | 真实调用次数上限（回答+judge 合计）；≤0 时 real 运行 `skipped`/`budget_missing` |
| `LLM_WIKI_EVAL_MAX_TOKENS` | `0` | 真实 token 预算；≤0 时同 `budget_missing` |
| `LLM_WIKI_EVAL_JUDGE_PROMPT_VERSION` | `llm-wiki-eval-judge-v1` | 必须与协议 `judge.prompt_version` 一致 |
| `LLM_WIKI_EVAL_JUDGE_MODEL` | 空 | 空复用 `LLM_MODEL`，仅记录模型名 |
| `LLM_WIKI_EVAL_DATA_DIR` | `artifacts/evaluation/datasets` | 真实冻结题集默认目录 |
| `LLM_WIKI_EVAL_OUTPUT_DIR` | `artifacts/evaluation` | 运行产物默认根目录（HTML 报告等写入其下 `<run-id>/`） |

- fixture 模式只接受 `origin=fixture` 题集与合成快照，使用假 LLM/假 judge 与内存 store，不要求真实开关/预算，不联网；`real_llm_calls=0`。
- real 模式门槛顺序：题集/协议校验（失败退出 2）→ `LLM_WIKI_EVAL_ENABLED=true`（否则 `skipped/eval_disabled`）→ CLI `--allow-llm`（否则 `skipped/llm_opt_in_required`）→ 正数 budget（否则 `skipped/budget_missing`）→ 源/Wiki 只读快照可用且源非空、已发布 Wiki 非空（否则 `not_executed` + `missing_source_corpus`/`snapshot_unavailable`/`missing_published_wiki`）→ 真实 LLM 凭据（否则 `skipped/missing_llm_credentials`）→ 执行。
- 预算统一计量：每次回答/ judge 调用前检查调用数与 token 预算（token 先按输入估算，响应 usage 缺失时保守估算）；达到/超过预算立即停止新调用，剩余项 `status=not_executed`、`failure_codes` 含 `budget_exhausted`、`execution_status=partial`、`budget.exhausted=true`、`metrics_valid=false`，不输出显著性结论，退出码 2。
- 退出码：`validate`/`freeze` 成功 0、数据/协议非法 2；`run` completed 或已如实写出 `not_executed`/`skipped` 为 0；预算耗尽/未完成 2；未预期运行错误 1。CLI 错误输出脱敏，不打印密钥或连接串凭据。

## 7. 常用命令

```bash
cd ai-service
# 校验 fixture
.venv/bin/python -m app.wiki.evaluation validate \
  --dataset tests/fixtures/evaluation/fixture-blind-v1.json \
  --dataset tests/fixtures/evaluation/fixture-legacy-v1.json \
  --protocol app/wiki/data/evaluation/protocol-v1.json

# fixture 端到端 + 旧题回归（假 LLM，不联网）
.venv/bin/python -m app.wiki.evaluation run --mode fixture \
  --dataset tests/fixtures/evaluation/fixture-blind-v1.json \
  --dataset tests/fixtures/evaluation/fixture-legacy-v1.json \
  --protocol app/wiki/data/evaluation/protocol-v1.json \
  --fixture-corpus tests/fixtures/evaluation/fixture-corpus-v1.json \
  --output ../artifacts/evaluation --run-id fixture-smoke --round 1

# 带人工裁决 overlay（测试断言分别统计）
.venv/bin/python -m app.wiki.evaluation run --mode fixture \
  --dataset tests/fixtures/evaluation/fixture-blind-v1.json \
  --protocol app/wiki/data/evaluation/protocol-v1.json \
  --fixture-corpus tests/fixtures/evaluation/fixture-corpus-v1.json \
  --adjudication tests/fixtures/evaluation/fixture-adjudication-v1.json \
  --output ../artifacts/evaluation --run-id fixture-overlay --round 1
```

真实评估运行手册、部署配置与排障见 `deploy/README.md` 第 14 节与 `deploy/OPS.md` 第 13 节；当前环境无授权课程语料/已发布 Wiki/真实凭据，不执行真实模型评估，验收记录只保留 fixture 结果与真实 `not_executed`/`skipped` 原因。

## 8. 验收与退出条件

- 题集 schema/冻结/协议单测、fixture 与 real 边界测试、便宜基线、三组对照、旧题回归、四项指标/精确 McNemar、provisional judge/人工 overlay、快照隔离、预算/默认关闭与产物脱敏测试全部通过。
- 同一 fixture 题集/协议/快照可复现重跑且核心结果一致；fixture 报告显著标记 fixture 与非真实结论。
- `cd ai-service && .venv/bin/python -m pytest -q` 与 `cd mcp-service && .venv/bin/python -m pytest -q` 全绿；验收产物 `artifacts/acceptance/llm-wiki-evaluation.json` 记录命令/结果、fixture 摘要、隔离与脱敏检查、真实评估未执行原因和零真实调用。
- 未修改 Docmost 镜像、MCP 12 工具契约、原始课程页、已发布 Wiki 页面内容或默认问答/SSE/查询模式行为；未归档前等待用户确认，不自动归档。
