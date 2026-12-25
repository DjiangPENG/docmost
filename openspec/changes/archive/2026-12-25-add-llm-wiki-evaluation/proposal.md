# Proposal: add-llm-wiki-evaluation

## Why

前三期已交付只读链接图、Wiki 草稿/审阅/发布闭环与 `off/prefer/wiki_only/fallback` 查询模式，但目前没有可复现的评估体系来回答「`wiki+search` 是否真的优于 `search-only`」「引用是否可靠」「旧题是否回归」。本变更建立第 4 期评估工具与协议：冻结盲评题集与旧题回归集、固定便宜基线与三组端到端对照、统一四项指标与 McNemar 显著性检验，并把 AI 评审明确标为 provisional。当前本地环境没有授权课程语料、已发布 Wiki 或真实模型预算，因此工具必须支持明确标记的 fixture + 假 LLM + 内存 store 来验证正确性与可复现性，同时如实记录真实评估为 `not_executed`/`skipped`，不得伪造或混用指标。

## What Changes

- 新增离线评估模块与 CLI（`ai-service/app/wiki/evaluation/`，入口 `python -m app.wiki.evaluation`），提供 `validate`、`freeze`、`run` 子命令；不新增 HTTP 端点，不改变 `/ai/chat`、SSE 契约、查询模式语义、默认 `off` 行为、Docmost 镜像或 MCP 12 工具契约。
- 定义并冻结两套独立题集格式与协议：盲评集 80 题（65 跨文档 `multi_doc` + 15 单文档 `single_doc`）与旧题回归集 43 题（25 简单 `simple` + 18 改写 `rewrite`）；包含题集版本、协议号、题目 ID、类别、问题、gold 答案或要点、gold 页面/小节引用、生成/标注/裁决记录；冻结过程可校验、记录哈希且可复核。
- 明确真实/测试边界：提交明确标记 `origin=fixture` 的合成样例题集、合成语料快照与协议，运行使用假 LLM、假评审与内存快照；真实题集需由授权课程语料人工/流程准备并冻结，真实模型运行仅在显式开关与预算下执行；缺少语料、已发布 Wiki 或凭据时生成 `not_executed`/`skipped` 运行记录且零真实 LLM 调用；fixture 指标永不标记为真实评估结论。
- 固定评估隔离方案：每次运行从只读语料快照构建独立的源文档索引（统一排除 `Wiki 知识库` 根页及后代）与仅含 `status=published` 的 Wiki 索引；`search_only` 只检索过滤后的源快照，`wiki_plus_search` 对应 Phase 3 `prefer`，`wiki_only` 对应 `wiki_only`；草稿不进入任何索引；不修改应用默认 `off` 路径。
- 实现便宜基线与三组端到端对照：便宜基线为 `lexical_top1`（现有 BM25 top-1 摘录）与 `hash_embedding_top1`（纯 Python 特征哈希余弦、无向量库），均不调用 LLM；端到端三臂复用 `WikiQueryService`、既有提示词构造与单轮 LLM 回答（不经过会话/SSE/工具循环）；旧题回归单独比较 `search_only` 与 `wiki_plus_search`，与盲评分开标识与报告。
- 定义四项指标及统计：正确率、引用支持率、gold 覆盖率的分子/分母、no-result/空回答/缺引用/多答案/错误处理与 rubric；McNemar 使用精确双侧二项检验（`method=mcnemar_exact_two_sided`，`alpha=0.05`），主比较为盲评 `wiki_plus_search` vs `search_only`，报告配对 contingency table、n/b/c、p 值与样本数；其他比较标为探索性。
- AI 评审使用版本化 prompt/rubric，输出结构化 verdict 并固定标记 `provisional=true`，与人工/owner 裁决字段完全分离；支持可选人工裁决 overlay 单独统计，不覆盖或冒充 AI 评审。
- 可复现运行产物落到 `artifacts/evaluation/<run-id>/`：manifest（题集/协议哈希、运行配置、提示词版本、查询模式、模型与 judge 信息、索引/语料快照、轮次、预算、时间、代码版本）、题集与协议快照、脱敏后的各题结果、统计表与 `report.md`；同题集/协议/快照/配置可重跑，报告包含轮次、语料范围、fixture/real 标识与 provisional 提示；产物不含密钥、密码、真实 `.env` 内容、敏感文档正文或原始答案/证据全文。
- 新增评估配置项全部默认关闭或安全零值：`LLM_WIKI_EVAL_ENABLED=false`、`LLM_WIKI_EVAL_MAX_CALLS=0`、`LLM_WIKI_EVAL_MAX_TOKENS=0`、`LLM_WIKI_EVAL_JUDGE_PROMPT_VERSION=llm-wiki-eval-judge-v1`、`LLM_WIKI_EVAL_JUDGE_MODEL=`、`LLM_WIKI_EVAL_DATA_DIR=artifacts/evaluation/datasets`、`LLM_WIKI_EVAL_OUTPUT_DIR=artifacts/evaluation`；真实 LLM 评估需同时满足配置开关、CLI `--allow-llm` 与正数预算。
- 更新 `deploy/.env.example`、`deploy/docker-compose.yml`、`deploy/README.md`、`deploy/OPS.md` 与新增 `docs/llm-wiki/evaluation.md`，写明题集生成/标注/裁决流程、fixture/real 边界、命令、指标、预算、脱敏、排障与退出条件。

## Capabilities

### New Capabilities

- `llm-wiki/evaluation`: 评估题集冻结与协议、fixture/real 边界、只读快照隔离、便宜基线、三组端到端对照与旧题回归、四项指标与精确 McNemar、AI provisional 评审与人工裁决分离、可复现脱敏产物、默认关闭的预算与真实运行开关、部署文档与验收条件。

### Modified Capabilities

（无。评估工具为离线只读能力，不改变既有的 `llm-wiki/core`、`llm-wiki/publishing`、`llm-wiki/query`、`ai-assistant/retrieval`、`ai-assistant/chat` 或 `document-links` 行为要求。）

## Impact

- 代码：新增 `ai-service/app/wiki/evaluation/`（schema/loader/freeze、snapshots、baselines、judge、metrics/mcnemar、runner、cli、artifacts/redaction）并在 `ai-service/app/config.py` 增加默认关闭的评估配置；不修改 `main.py` 路由、检索/提示词默认路径、发布链或 MCP。
- 测试：新增 `ai-service/tests/test_wiki_evaluation*.py` 与 `ai-service/tests/fixtures/evaluation/*`（合成 fixture 题集/协议/语料）；全部单测使用假 LLM/假 judge/内存 store，不触发真实 LLM。
- 文档/配置：`deploy/.env.example`、`deploy/docker-compose.yml`、`deploy/README.md`、`deploy/OPS.md`、`docs/llm-wiki/evaluation.md`；不写入任何真实密钥、`.env` 内容或课程文档正文。
- 运行产物：`artifacts/evaluation/<run-id>/`（含 fixture 验证运行与真实评估 `not_executed`/`skipped` 记录）；验收记录 `artifacts/acceptance/llm-wiki-evaluation.json`；`artifacts/` 保持 gitignored。
- 依赖/数据：无数据库迁移、无新表、无向量库、无远程写入；不修改原始课程页、已发布 Wiki 页面或既有默认问答行为；真实题库与真实运行结果只有在提供授权语料、已发布 Wiki、显式 opt-in 与预算后才产生。
