# Tasks: add-llm-wiki-evaluation

## 1. 题集/协议 schema、冻结与 fixture

- [x] 1.1 新增 `ai-service/app/wiki/evaluation/schemas.py` 与 `dataset.py`：定义题集（`blind`/`legacy`、`fixture`/`frozen`/`draft`、类别、ID、问题、gold_answer/gold_points、gold_refs、annotations、adjudication、provenance、版本/协议/语料范围）与协议（三臂、legacy_arms、top_k、baselines、judge、metrics、McNemar）数据类与 JSON schema 校验；导出固定默认版本常量（`llm-wiki-eval-judge-v1`、`eval-rubric-v1`、`protocol_id=w3-three-arm-eval-v1`）。
- [x] 1.2 实现 `validate_dataset` / `validate_protocol`：冻结盲评强制 80 题（65 `multi_doc` + 15 `single_doc`）、旧题强制 43 题（25 `simple` + 18 `rewrite`）、ID 唯一、类别合法、gold 字段与引用格式、至少两条独立标注与非空裁决、`frozen_at`、协议匹配；fixture 允许小样本但必须 `origin=fixture` 且覆盖对应 kind 每个类别；拒绝非法/不完整数据并给出可测试错误。
- [x] 1.3 实现规范化 JSON 序列化、内容/文件 SHA-256 与 `freeze_dataset`（仅接受 draft，输出 `origin=frozen` 新文件，拒绝原地覆盖/非法输入）；`validate` 可校验冻结输出。
- [x] 1.4 新增版本化协议文件 `ai-service/app/wiki/data/evaluation/protocol-v1.json`：明确 `search_only->off`、`wiki_plus_search->prefer`、`wiki_only->wiki_only`、`legacy_arms`、`top_k=8`、`max_answer_chars`、baselines、judge 版本/provisional、四项指标定义与 `mcnemar_exact_two_sided` / `alpha=0.05` / 主比较 `["wiki_plus_search","search_only"]`。
- [x] 1.5 新增合成 fixture 文件（明确 `origin=fixture`、非真实课程内容）：`ai-service/tests/fixtures/evaluation/fixture-blind-v1.json`（覆盖 `multi_doc` 与 `single_doc`）、`fixture-legacy-v1.json`（覆盖 `simple` 与 `rewrite`）、`fixture-corpus-v1.json`（普通源页、`Wiki 知识库` 根页及后代、已发布 Wiki 页、草稿页）与 `fixture-adjudication-v1.json`（人工 overlay 样例）。
- [x] 1.6 编写 `docs/llm-wiki/evaluation.md` 中的题集协议文档：题集/协议 schema、盲评与旧题分开标识、生成→双人独立标注→owner 裁决→冻结→复核流程、版本/哈希、fixture/real 边界、存放位置与禁止写入密钥/文档正文的规则。

## 2. 只读快照隔离与便宜基线

- [x] 2.1 新增 `snapshots.py`：从 fixture JSON 或显式只读快照/只读 DB（real 模式）加载源页与 Wiki 页；源页对所有臂统一应用 `exclude_wiki_subtree` 过滤 `Wiki 知识库` 根及后代；Wiki 索引仅含 `status=published`（草稿/已批准未发布/已归档显式排除）；构建评估专用 `DocumentIndex`/`WikiIndex`/`WikiQueryService` 实例，不读写应用全局索引/数据库/发布状态。
- [x] 2.2 构造并校验 `search_only` 隔离：使用评估专用 `Settings`（`off`）与过滤后源索引、`wiki_index=None`，不得混入 Wiki 子树/已发布 Wiki 页/草稿；`wiki_plus_search` 用 `prefer` + 过滤源索引 + 已发布 Wiki 索引，`wiki_only` 用 `wiki_only` + 已发布 Wiki 索引；计算源/Wiki 快照页数、chunk 数与哈希及排除元数据；确认应用默认 `off`/`/ai/chat`/SSE 行为不变。
- [x] 2.3 新增 `baselines.py`：实现确定性零 LLM 的 `lexical_top1`（复用现有 BM25 取 top-1 片段构造带可追溯引用标记的摘录式回答）与 `hash_embedding_top1`（纯 Python 确定性 token 特征哈希 + 余弦相似度，无向量库/持久化向量索引），均只读过滤源快照；未实现协议基线记录 `not_executed`/`not_configured`。

## 3. 指标、McNemar、judge 与人工裁决分离

- [x] 3.1 新增 `metrics.py`：实现正确率（primary 分母为全部题目，no_result/empty/error/unjudged 计不正确，多答案需全部 gold 要点且无冲突）、引用支持率（primary 分母全部题目，缺引用/未映射/不支持/错配为假并记录失败原因）、gold 覆盖率（每题唯一 ref 命中比例后宏平均，支持 `page_id`/`wiki_page_id` 与可选 `section` 匹配，无命中为 0，附 micro 辅助）、分层统计。
- [x] 3.2 实现精确双侧 McNemar：`math.comb` 二项精确计算，输出 contingency table（a/b/c/d）、`n`、`b`、`c`、`p_value`、`alpha=0.05`、`significant`、`method=mcnemar_exact_two_sided`；`b+c=0` 时 `p=1.0`；主比较仅在盲评 `wiki_plus_search` vs `search_only`，缺失/错误 ITT 计入不正确并附 complete-case 敏感性表；其他比较标 `exploratory=true`；预算未完成时 `metrics_valid=false` 不宣称显著。
- [x] 3.3 新增 `judge.py`：定义版本化 judge prompt（`llm-wiki-eval-judge-v1`）与 rubric（`eval-rubric-v1`）、受控分隔符与数据/指令隔离、结构化 JSON 输出 schema、严格解析（缺字段/非 JSON -> `unjudged` 且计不正确 + `failure_codes`）；每个 AI 判定固定 `provisional=true`、`verdict_source=ai_judge_provisional`；`human_adjudication` 默认 `null`。
- [x] 3.4 实现人工/owner overlay 加载与校验（按 question_id+arm、重复/未知条目拒绝、必须 `provisional=false`、notes 脱敏截断），报告分别输出 `ai_provisional` 与 `human_adjudicated` 统计，不覆盖 AI 判定、不静默合并未裁决题。
- [x] 3.5 新增 `fakes.py`：确定性 `FakeLLM` 与 `FakeJudge`（fixture 专用，零真实网络/零真实 LLM 调用；回答/判定可被测试注入以构造指定配对表）。

## 4. 运行器、CLI、预算、产物与脱敏

- [x] 4.1 新增 `runner.py` 与 `artifacts.py`：按协议对盲评运行 2 个便宜基线 + 三组端到端对照，对旧题回归单独运行 `search_only` vs `wiki_plus_search`（类别分组与回归/提升计数）；端到端复用 `WikiQueryService.search` + `build_messages` + 单轮可注入 LLM（不经 `/ai/chat` 会话/SSE/工具循环），处理 `no_result`/`empty_answer`/`error` 状态。
- [x] 4.2 实现运行产物目录 `artifacts/evaluation/<run-id>/`：`manifest.json`、`protocol.json`、`datasets/<version>.json`、`results.json`、`metrics.json`、`report.md`；manifest 记录 run_id/模式/状态/round/时间/代码版本/题集与协议哈希与计数/各臂查询模式与提示词版本/baselines/top_k/模型与 judge 信息/快照计数与哈希及排除标记/预算上限与实际使用/`skip_reasons`/overlay 状态/`redaction` 标记；报告包含轮次、语料范围、fixture 或 provisional 警示、盲评与旧题独立统计表、配对表/McNemar、未执行说明；拒绝覆盖已存在 run 目录。
- [x] 4.3 实现产物脱敏与重跑：results 只保存允许的 ID/哈希/长度/状态/检索命中元数据/引用映射/gold coverage 结果/结构化判定与失败码，不保存回答原文、证据/文档正文、judge 自由文本理由、密钥/密码/.env/连接串凭据；错误经 `sanitize_text` + 配置秘密过滤截断；manifest 记录配置/快照哈希；相同 fixture 输入重跑核心结果/metrics 一致。
- [x] 4.4 在 `ai-service/app/config.py` 增加评估配置字段与安全默认：`llm_wiki_eval_enabled=False`、`llm_wiki_eval_max_calls=0`、`llm_wiki_eval_max_tokens=0`、`llm_wiki_eval_judge_prompt_version=llm-wiki-eval-judge-v1`、`llm_wiki_eval_judge_model=""`、`llm_wiki_eval_data_dir=artifacts/evaluation/datasets`、`llm_wiki_eval_output_dir=artifacts/evaluation`；不改现有字段默认行为。
- [x] 4.5 实现 `EvaluationBudget` 与真实运行门槛：real 模式需 `LLM_WIKI_EVAL_ENABLED=true` + CLI `--allow-llm` + 正数 max calls/tokens + 协议 judge 版本一致 + 凭据/语料/已发布 Wiki 可用；缺少任一条件时零真实 LLM 调用并写出 `not_executed`/`skipped` + 原因码（`eval_disabled`/`llm_opt_in_required`/`budget_missing`/`missing_source_corpus`/`snapshot_unavailable`/`missing_published_wiki`/`missing_llm_credentials`）产物；回答与 judge 均计预算（usage 缺失按保守估算），耗尽即停止、`partial`/`budget_exhausted`、`metrics_valid=false`；fixture 模式不要求真实开关/预算且记录 `fake_llm_calls`/`real_llm_calls=0`。
- [x] 4.6 新增 `cli.py`、`__main__.py` 与 `python -m app.wiki.evaluation`：`validate --dataset --protocol`、`freeze --input --output --version --protocol [--frozen-at]`、`run --mode fixture|real --dataset [--dataset] --protocol --output [--run-id] [--round] [--source-snapshot] [--wiki-snapshot] [--allow-llm] [--max-calls] [--max-tokens] [--judge-model] [--adjudication]`；退出码 0/2/1 按设计约定；不新增 HTTP 路由、不导入 `main.py`、不打印密钥。

## 5. 配置、部署文档与运维说明

- [x] 5.1 更新 `deploy/.env.example`：新增 7 个评估变量及安全默认/注释（默认关闭、零预算、judge 版本、空 judge 模型、数据/输出目录、fixture 与 real 区别），不写真实值或 `.env` 内容。
- [x] 5.2 更新 `deploy/docker-compose.yml`：为 `ai-service` 透传新增评估变量（保留安全默认），不修改 Docmost 镜像、MCP 服务或既有变量语义。
- [x] 5.3 更新 `deploy/README.md`：新增第 4 期评估说明（fixture 验证命令、真实评估前置条件/双重 opt-in/预算、只读快照/fixture 与 real 边界、产物路径与不伪造/不作真实结论的 fixture 警示）。
- [x] 5.4 更新 `deploy/OPS.md`：补充评估操作与排障（validate/freeze/run 命令、题集冻结/标注/裁决文档引用、真实只读快照与预算设置、查看 manifest/report、`not_executed`/`skipped`/预算耗尽处理、产物脱敏与清理、常见错误），不含真实密钥/`.env`/课程正文。
- [x] 5.5 补全 `docs/llm-wiki/evaluation.md` 运行手册部分：fixture/real 命令、四项指标与分母/rubric、精确 McNemar 公式与阈值、provisional 与人工 overlay、artifacts 结构与脱敏、预算/退出码、验收与退出条件；与实现保持一致。

## 6. 测试

- [x] 6.1 新增题集/协议测试：冻结盲评 80（65+15）与旧题 43（25+18）成功；错误计数/类别/重复 ID/缺 gold/缺标注裁决/协议不匹配/非法 section 校验失败；fixture 小样本标记与类别覆盖校验；hash 稳定；freeze 不接受非法输入且不覆盖冻结文件。
- [x] 6.2 新增快照隔离与三臂测试：用 fixture 语料验证 `search_only` 无 `Wiki 知识库` 子树/已发布 Wiki 页/草稿；`wiki_plus_search` 映射 `prefer` 且来源正确；`wiki_only` 只返回 Wiki；三臂共用快照哈希；草稿隔离；无 DB/Docmost 写操作；默认 `off` 行为与现有检索/提示词/健康/SSE 回归不变。
- [x] 6.3 新增便宜基线测试：`lexical_top1`/`hash_embedding_top1` 零 LLM、确定性重跑一致、不返回子树/草稿、独立 arm 标识/统计、无向量库依赖；协议引用未实现基线记 `not_executed`/`not_configured`。
- [x] 6.4 新增指标/McNemar 测试：正确率分母与 no_result/empty/error/unjudged/多要点；引用支持缺引用/未映射/不支持/错配/多引用；gold coverage 宏平均/多 ref/ID 与小节匹配/无命中 0；McNemar b=0,c=10 -> `p=0.001953125`、m=0 -> `1.0`、对称性、阈值边界、配对表；ITT 与 complete-case；探索性标记/未完成无效结论。
- [x] 6.5 新增 judge/裁决测试：版本化 prompt/rubric、固定 `provisional=true`、`human_adjudication` 默认 null、非法输出记 unjudged 且计不正确、分隔符注入不改变规则；overlay 独立统计且不覆盖 AI 判定；产物不含 judge 自由文本/回答/证据正文。
- [x] 6.6 新增 runner/CLI/产物/预算测试：fixture CLI 端到端产物字段齐全、报告含轮次/语料范围/fixture 与 provisional 警示、旧题独立报告；两次 fixture 重跑核心结果/metrics 一致；注入 secret/合成正文后产物无泄漏；real 模式缺开关/opt-in/预算/语料/已发布 Wiki/凭据分别产出 `skipped`/`not_executed` 与原因且零真实调用；预算耗尽停止且 `partial`/无显著性（注入 fake real 路径）；退出码；overlay 输出。
- [x] 6.7 新增文档/配置断言测试：`.env.example` 新变量默认关闭/零值且无真实密钥；compose 透传；README/OPS/evaluation.md 包含 fixture/real、命令、预算、provisional、脱敏、`not_executed`/`skipped` 说明；断言未改动 Docmost 镜像/MCP 工具清单/默认查询模式。

## 7. 验收与退出条件

- [x] 7.1 运行 `cd ai-service && .venv/bin/python -m pytest -q` 与 `cd mcp-service && .venv/bin/python -m pytest -q` 并保持全绿；记录命令与结果（不含敏感信息）。
- [x] 7.2 用 fixture 题集/语料/协议通过 `python -m app.wiki.evaluation` 完成一次端到端运行并再次重跑，确认产物在 `artifacts/evaluation/<run-id>/`、核心指标/判定一致、零真实 LLM 调用、报告明确标记 fixture 且包含轮次/语料范围/provisional 声明。
- [x] 7.3 在缺少授权课程语料/已发布 Wiki/真实凭据或未开启预算的当前环境尝试真实运行，记录 `execution_status=not_executed` 或 `skipped` 及原因码、真实调用 0 与预算 0；不得伪造真实题集或真实结果。
- [x] 7.4 生成 `artifacts/acceptance/llm-wiki-evaluation.json`（脱敏）：测试命令与结果、fixture 端到端/重跑摘要、快照隔离与排除证明、指标/McNemar 单测覆盖、默认关闭/预算/脱敏检查、真实评估 `not_executed`/`skipped` 及原因、`git diff` 范围检查摘要（无 `deploy/.env`/密钥/Docmost 镜像/MCP 契约/默认行为改动）。
- [x] 7.5 确认全部任务完成、产物与配置符合安全边界、变更未归档且无自动发布/写入副作用后，等待用户确认再进入归档；不自动归档。
