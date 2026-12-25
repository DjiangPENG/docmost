# Design: add-llm-wiki-evaluation

## Context

前三期已交付只读链接图、`wiki_*` 存储/校验/审阅/发布/回滚、已发布 Wiki 独立 BM25 索引与 `off/prefer/wiki_only/fallback` 查询模式。第 3 期验收记录已指出真实 LLM 回答质量未执行，留待第 4 期。当前本地环境没有授权课程语料、已发布 Wiki 页面或真实评估预算；因此第 4 期需要同时交付：

1. 可测试的题集冻结/版本/协议与 fixture 工具链，用假 LLM、假 judge、内存 store 验证评估工具本身正确且可复现；
2. 真实评估流程与显式 opt-in、预算、脱敏、`not_executed`/`skipped` 诚实记录，当前环境不伪造真实结论；
3. 不改变 `/ai/chat`、SSE、会话、默认 `off` 行为、Docmost 镜像或 MCP 12 工具契约。

## Goals / Non-Goals

**Goals**

- 冻结盲评集 80 题（65 跨文档 + 15 单文档）与旧题回归集 43 题（25 简单 + 18 改写），分别标识、分别报告，包含版本、协议、题目 ID/类别/问题/gold 答案或要点/gold 引用、标注与裁决记录。
- 提供离线 CLI/模块 `validate`、`freeze`、`run`，不新增 HTTP 路由，不依赖向量数据库，不重写 BM25。
- 以只读快照隔离 `search-only`（基线与 Wiki 子树完全隔离），同时让 `wiki+search` 对应 `prefer`、`wiki-only` 对应 `wiki_only`，不改变默认 `off` 行为。
- 实现确定性、零 LLM 的便宜基线，以及三组配对端到端对照和旧题回归。
- 固定并实现四项指标（正确率、引用支持率、gold 覆盖率、精确 McNemar 显著性）的分子/分母、rubric 与特殊情况处理。
- AI judge 版本化并固定 `provisional=true`，与人工/owner 裁决字段分离；支持人工 adjudication overlay。
- 产物落到 `artifacts/evaluation/<run-id>/`，可复现重跑并严格脱敏。
- 所有新增配置默认关闭或安全零值；真实 LLM 运行需双重显式 opt-in 与正数预算，缺条件如实记录。
- 更新部署配置/文档与 `docs/llm-wiki/evaluation.md`，完成验收与退出条件，不自动归档。

**Non-Goals**

- 不修改 Docmost 服务端镜像、MCP 12 工具契约、插件说明、`wiki_*` 表结构或发布链。
- 不修改/重写 `/ai/chat`、SSE 事件、会话恢复、`search_docs` 工具循环、现有查询模式与默认 `off` 语义。
- 不写入原始课程页、已发布 Wiki 页面或触发发布/回滚/自动维护/主题发现/organizer/评论软边。
- 不引入向量数据库，不重写 BM25，不接入远程 plus6 实例的实现/代码/数据。
- 不在仓库、镜像、测试或产物中保存真实密钥、`.env` 内容、课程文档正文或真实评估结果；当前环境不产出真实冻结题集与真实模型指标。
- 首版便宜基线不实现 Docmost 原生搜索、LLM 查询改写与 LLM 重排；如协议引用这些基线，记录 `not_executed`/`not_configured`。

## Decisions

### 1. 离线入口与模块边界

在 `ai-service/app/wiki/evaluation/` 新增独立离线包，入口为 `python -m app.wiki.evaluation`（不挂 HTTP 路由，不在 `main.py` 启动时初始化）：

```text
app/wiki/evaluation/
  __init__.py
  __main__.py        # python -m 入口
  cli.py             # argparse: validate / freeze / run
  dataset.py         # 数据类、schema 校验、协议校验、freeze、规范哈希
  snapshots.py       # 只读源/Wiki 快照加载、Wiki 子树过滤、内存索引构建与哈希
  baselines.py       # lexical_top1 / hash_embedding_top1 零 LLM 基线
  judge.py           # judge 契约、prompt/rubric 版本、解析、人工 overlay
  metrics.py         # 四项指标、配对表、精确 McNemar、分层报告
  runner.py          # 评估编排、预算、重跑、状态机
  artifacts.py       # manifest/results/metrics/report 写出与脱敏
  fakes.py           # fixture 用确定性假 LLM / 假 judge
  schemas.py         # 常量、枚举、版本号与 JSON schema 校验辅助
```

- `validate` / `freeze` / `run` 均为离线命令。`validate`/`freeze` 不读取数据库/不调用 LLM；`run --mode fixture` 只用 fixture 文件与内存实现；`run --mode real` 才可能读取只读 DB 快照并调用真实 LLM。
- CLI 不导入 `main.py` 或 `create_app`；复用 `WikiQueryService`、`WikiIndex`、`DocumentIndex`、`build_messages`、`system_prompt_for_mode`、`NO_RESULT_REPLY`、`INSUFFICIENT_REPLY`、`exclude_wiki_subtree`、`wiki_page_to_page_doc`、`observability.sanitize_text`，避免复制检索/提示词逻辑。
- 现有 `/ai/chat`、`/ai/healthz`、`/ai/index/refresh`、发布链与 MCP 代码不改；评估配置仅加入 `Settings` 字段，不参与应用默认路由行为。

### 2. 数据格式与存放位置

#### 2.1 题集 JSON

```json
{
  "schema_version": 1,
  "dataset_kind": "blind",
  "dataset_version": "fixture-blind-v1",
  "origin": "fixture",
  "protocol_id": "w3-three-arm-eval-v1",
  "created_at": "2026-12-25T00:00:00Z",
  "frozen_at": null,
  "corpus_scope": "synthetic fixture; not a real course corpus",
  "provenance": {
    "generation": {"method": "synthetic fixture", "source": "fixture-corpus-v1", "generated_by": "fixture-author", "at": "2026-12-25T00:00:00Z"},
    "annotation": {"process": "two independent annotation passes", "annotators": ["annotator_a", "annotator_b"]},
    "adjudication": {"process": "owner resolves disagreements", "adjudicator": "owner", "criteria": "gold refs + key points"}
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
        {"annotator": "annotator_a", "at": "2026-12-25T00:00:00Z", "supported_gold_refs": ["src-a"], "notes": "..."},
        {"annotator": "annotator_b", "at": "2026-12-25T00:00:00Z", "supported_gold_refs": ["src-a"], "notes": "..."}
      ],
      "adjudication": {
        "adjudicator": "owner",
        "at": "2026-12-25T00:00:00Z",
        "decision": "accepted",
        "final_gold_refs": ["src-a"],
        "notes": "..."
      }
    }
  ]
}
```

- `dataset_kind=blind` 类别仅允许 `multi_doc` / `single_doc`；冻结计数必须为 65 / 15（共 80）。
- `dataset_kind=legacy` 类别仅允许 `simple` / `rewrite`；冻结计数必须为 25 / 18（共 43）。
- `origin` 取值：`draft`（待冻结，仅作为 `freeze` 输入）、`fixture`（合成样例，可运行 fixture 工具验证）、`frozen`（真实评估唯一允许的题集来源）。
- `fixture` 题集不做 80/43 精确计数校验，但必须至少覆盖对应 kind 的每个类别各 1 题；仍强制 ID 唯一、问题/gold 字段/gold 引用/provenance/annotations/adjudication 完整格式，并在文件和所有产物中保留 `origin=fixture`。
- `frozen` 校验强制精确计数、每类别精确数量、`frozen_at` 非空、每项 annotations 至少两条（两名独立标注者）且 adjudication 非空，`protocol_id` 与所加载协议一致。
- `gold_refs` 每项至少提供 `page_id` 或 `wiki_page_id` 之一以及 `title`；`section` 可选，存在时用于匹配校验。`gold_answer` 与 `gold_points` 至少一个非空（二者都有时 judge 同时参考）。
- ID 命名建议：盲评 `B-M-001..B-M-065`、`B-S-001..B-S-015`；旧题 `L-S-001..L-S-025`、`L-R-001..L-R-018`（并非强制格式，但必须唯一）。

#### 2.2 协议 JSON

协议文件固定版本化，默认随仓库存放于 `ai-service/app/wiki/data/evaluation/protocol-v1.json`（非敏感配置）：

```json
{
  "schema_version": 1,
  "protocol_id": "w3-three-arm-eval-v1",
  "arms": {
    "search_only": {"query_mode": "off", "description": "filtered source snapshot only"},
    "wiki_plus_search": {"query_mode": "prefer"},
    "wiki_only": {"query_mode": "wiki_only"}
  },
  "legacy_arms": ["search_only", "wiki_plus_search"],
  "top_k": 8,
  "max_answer_chars": 4000,
  "baselines": ["lexical_top1", "hash_embedding_top1"],
  "judge": {
    "prompt_version": "llm-wiki-eval-judge-v1",
    "rubric_version": "eval-rubric-v1",
    "provisional": true
  },
  "metrics": {
    "accuracy": {"denominator": "all_items", "missing_verdict": "incorrect"},
    "citation_support": {"denominator": "all_items", "missing_citation": "unsupported"},
    "gold_coverage": {"aggregation": "macro_item_mean", "matching": "id_plus_optional_section"},
    "mcnemar": {
      "method": "mcnemar_exact_two_sided",
      "alpha": 0.05,
      "primary_comparison": ["wiki_plus_search", "search_only"]
    }
  }
}
```

- 协议校验：`protocol_id` 非空；三组 arms 的 query_mode 必须为 `search_only->off`、`wiki_plus_search->prefer`、`wiki_only->wiki_only`；`legacy_arms` 必须为 `["search_only","wiki_plus_search"]`；`top_k>0`；`alpha` 在 `(0,1)`；`judge.provisional` 必须为 `true`；baselines 只允许已知/可选记录项（未实现的记为 `not_configured` 而非报错，便于协议显式记录）。
- 题集只引用 `protocol_id`；`run`/`freeze` 加载协议后校验一致；manifest 记录题集文件 SHA-256 与协议文件 SHA-256。运行目录保存题集与协议快照，确保题集或协议变更后不会与旧运行混淆。

#### 2.3 存放位置

| 类型 | 位置 | 是否入库/入镜像 | 说明 |
|---|---|---|---|
| 协议文件 | `ai-service/app/wiki/data/evaluation/protocol-v1.json` | 入库，可入镜像 | 无敏感数据，版本化 |
| fixture 题集/语料 | `ai-service/tests/fixtures/evaluation/fixture-blind-v1.json`、`fixture-legacy-v1.json`、`fixture-corpus-v1.json` | 入库（测试 fixture） | 合成内容，显式 `origin=fixture`，非真实课程内容 |
| fixture 人工裁决 overlay 样例 | `ai-service/tests/fixtures/evaluation/fixture-adjudication-v1.json` | 入库（测试 fixture） | 仅用于测试人工裁决分离 |
| 真实冻结题集/协议副本 | `artifacts/evaluation/datasets/<dataset_version>/`（默认 `LLM_WIKI_EVAL_DATA_DIR`）或显式 `--dataset` 路径 | 不入库（`artifacts/` gitignored）；由授权操作者提供 | 含 gold 答案/引用，仅授权环境保存；不得含密钥 |
| 真实源/Wiki 快照 | 实时只读 DB 读取，或显式 `--source-snapshot`/`--wiki-snapshot` 只读 JSON；产物只记哈希/计数 | 不入库 | 不复制文档正文到产物 |
| 运行产物 | `artifacts/evaluation/<run-id>/`（默认 `LLM_WIKI_EVAL_OUTPUT_DIR`） | gitignored，不入镜像 | 脱敏；不含原始回答/证据/文档正文/密钥 |
| 验收记录 | `artifacts/acceptance/llm-wiki-evaluation.json` | gitignored，与前三期一致 | 仅测试/运行摘要与 `not_executed` 原因 |

### 3. 题集生成、标注、裁决与冻结流程（文档化并复核）

在 `docs/llm-wiki/evaluation.md` 记录流程；当前仓库只提供 fixture 与流程文档，真实题集由拥有授权课程语料的操作者准备：

1. **语料范围与采样**：从授权课程语料（只读）选定唯一 `dataset_version` 与 `corpus_scope`，记录源页快照哈希与 Wiki 发布快照范围；盲评集按 65 跨文档（需 ≥2 源页/综合推理） + 15 单文档（单页事实/步骤）生成；旧题回归集由既有 25 简单题与 18 改写题组成（改写题记录原题/改写说明），两者不可混合。
2. **生成**：由出题者或辅助工具基于授权语料生成初稿；每题写入唯一 ID、类别、问题、gold 答案/要点、gold 页面/小节引用，以及 `provenance.generation`（方法、语料范围、生成者、时间）。题目内容不得直接复制大段文档正文。
3. **双人独立标注**：两名标注者独立核对问题、gold 答案/要点与 gold 引用，在 `annotations` 中各留一条记录（标注者、时间、支持引用、备注）；分歧被显式保留，不静默覆盖。
4. **裁决**：owner 或指定裁决人解决分歧，在 `adjudication` 记录裁决人、时间、决定、最终 gold 引用与说明；未裁决项不得冻结。生成/标注/裁决人员标识使用角色/代号，不在题库中写真实邮箱、密钥等敏感信息。
5. **冻结**：运行 `validate` 检查 schema/计数/引用/标注/裁决/协议，再运行 `freeze` 写出 `origin=frozen` 新文件（不得原地覆盖 draft），记录版本、冻结时间与内容哈希；冻结题集只读保存，不随源码提交。任何修订必须升 `dataset_version` 并重新冻结，旧版本保留用于对比。
6. **复核**：报告只展示题目 ID、类别、判定/失败码与聚合统计，不打印 gold 答案/文档正文；操作者可凭题集版本、协议号与 manifest 哈希回溯题集来源。当前环境缺授权语料时，不创建真实冻结题集，只在验收记录中说明 `not_executed` 原因。

### 4. 只读快照与 search-only 隔离

评估运行绝不直接复用应用 `app.state.index` 或改变它，而是每次从快照构建私有索引：

- **只读源快照**：fixture 从 `fixture-corpus-v1.json` 的 `source_pages` 加载；real 从 PostgreSQL 只读 SELECT 拉取所有源页（复用 `fetch_source_pages_from_db` / `fetch_pages_from_db` 的只读路径）或加载显式只读快照 JSON。随后统一调用 `wiki.sources.exclude_wiki_subtree(pages, root_title=settings.llm_wiki_root_title, space_slug=settings.llm_wiki_space)` 过滤 `Wiki 知识库` 根页及其后代。三臂（包括 `search_only` 与便宜基线）都只使用过滤后的同一份源快照构建 `DocumentIndex`。
- **只读 Wiki 快照**：fixture 使用内存 `MemoryWikiStore`，同时放入已发布与草稿页面以测试隔离；real 从只读 store 查询 `list_pages(status="published")` 或加载快照 JSON，构建仅包含已发布页面的 `WikiIndex`（可复用 `WikiIndex` 对 `status=="published"` 的过滤与 `wiki_page_to_page_doc`）。Wiki 页面映射到 Docmost 页面 ID；草稿/已批准未发布/已归档页面不进入索引、证据或任何报告正文。
- **索引隔离**：评估创建 `DocumentIndex` 专用实例（源）与 `WikiIndex` 专用实例（Wiki），互不混用，构建后计算快照哈希；不调用 `refresh_index`、不写数据库、不触发发布/回滚。
- **search-only 隔离决策**：`search_only` 使用 `WikiQueryService` 的 `off` 路径 + 已过滤的评估源索引，且不传 Wiki 索引（`wiki_index=None`）。它不依赖全局模式，不读取已发布 Wiki 页面，也不会把 `Wiki 知识库` 子树当作源文档混入基线。**应用默认 `off` 行为不变**：`off` 仍按 Phase 3 语义构建全量源索引，过滤仅发生在评估运行的私有快照里。
- **三臂服务构造**：`search_only` 用评估专用 settings：`llm_wiki_enabled=False`（或 `query_mode=off`）与过滤源索引；`wiki_plus_search` 用 `prefer` + 过滤源索引 + 已发布 Wiki 索引；`wiki_only` 用 `wiki_only` + 已发布 Wiki 索引。构造时使用 `dataclasses.replace` 生成独立 `Settings`，不修改进程全局 settings。
- **权限与只读边界**：评估读取的是操作者授权的语料快照，`allowed_page_ids=None`（相当于 owner 全量视图），manifest 记录 `scope=authorized_snapshot`；不调用 Docmost 用户 API、不绕过线上 `/ai/chat` 的权限控制。评估过程无任何写操作。
- **快照哈希**：源快照哈希基于过滤后页面排序后的 `(id, updated_at, sha256(content))`；Wiki 快照哈希基于已发布页面排序后的 `(docmost_page_id 或 id, wiki_page_id, published_at, sha256(rendered_content))`；同时记录页数、chunk 数、排除根标题/空间与原始/过滤后页数。正文不写入产物。

### 5. 便宜基线与三组端到端对照

#### 5.1 便宜基线（零 LLM）

在 `baselines.py` 实现 `Baseline` 接口与两个确定性实现，均只读过滤源快照：

- `lexical_top1`：复用现有 `DocumentIndex`/`Retriever` BM25，取 `top_k` 命中后以第 1 条片段构造摘录式回答：

  ```text
  [页面标题 › 小节路径](url)
  <片段正文截断至 max_answer_chars>
  ```

  来源计数为 1（或 top-k 命中用于 gold 覆盖/引用映射与端到端同口径；便宜基线检索仍取 top-k 以便 gold coverage 可比，回答仅引用 top-1）。
- `hash_embedding_top1`：对查询与每个 chunk 使用确定性 token 特征哈希（复用现有 tokenizer；例如 `hashlib.blake2b` 映射到固定 256 维向量，L2 归一化，余弦相似度）做纯 Python 内存检索取 top-1；不引入 numpy/向量数据库/持久化索引。构造摘录式回答格式与 lexical 相同。

两者不调用任何 LLM 生成回答；fixture 与 real 下均报告为 `arm_id=cheap_baseline:lexical_top1` / `cheap_baseline:hash_embedding_top1`，与三组端到端 arms 分开。judge 对这些摘录式回答同样给出 provisional 判定（计入调用预算），因此其准确率/引用支持率与其他臂同口径；检索侧 gold 覆盖率直接由检索命中计算。协议中若列出 `docmost_native_search`、`llm_query_rewrite`、`llm_rerank` 等未实现项，报告 `not_executed` + `not_configured`，不调用 Docmost 或额外 LLM。

#### 5.2 三组端到端对照

- 盲评每题每臂配对运行：
  - `search_only`：`WikiQueryService.search`（`off` + 过滤源索引），提示词用 `build_messages(query, hits, query_mode="off")`，即既有源检索提示词与来源格式。
  - `wiki_plus_search`：`WikiQueryService.search`（`prefer`），`build_messages(..., query_mode="prefer")`；同 Phase 3 `prefer`。
  - `wiki_only`：`WikiQueryService.search`（`wiki_only`），`build_messages(..., query_mode="wiki_only")`；同 Phase 3 `wiki_only`。
- 回答生成：检索命中为空时不调用 LLM，记录 `status=no_result`、无来源；有命中时调用可注入的单轮 LLM（真实或假）一次，不做 `/ai/chat` 的会话持久化、SSE 流式输出、工具循环（`search_docs`/`edit_page`）与历史消息；保留 `build_messages` 生成的消息结构，LLM 返回空则 `status=empty_answer`；否则 `answered`，答案文本内存中最多截断至 `max_answer_chars` 后送 judge/哈希，原文不落盘。
- 每臂使用相同快照哈希、`top_k`、模型、温度/请求参数与 judge；`temperature=0`（若模型支持；不支持则记录实际配置）与固定 prompt 版本；每题记录 `latency_ms`、调用数/token、检索命中（仅 ID/来源/页面类型/分数/URL 等元数据，不含正文）、引用映射、答案 SHA-256/长度、状态与判定。
- 旧题回归集单独加载（不进入盲评运行目录与统计），在 `search_only` 与 `wiki_plus_search` 上配对运行，报告按 `simple`/`rewrite` 分组，输出 `regressions`（仅 search_only 正确）与 `improvements`（仅 wiki+search 正确）计数。

### 6. 指标定义、rubric 与统计

#### 6.1 正确率（accuracy）

- 每题每题臂由 judge 判 `correct: bool`。Primary 分母固定为题目总数 `N`（盲评 80 或旧题 43；fixture 按 fixture 实际题数）。
- 计为不正确的情形：`no_result`、空回答、运行错误、`unjudged`、judge 解析失败、答案缺失任一 gold 要点、答案与 gold 矛盾。
- 多答案/多要点：judge rubric 要求答案覆盖 `gold_points` 全部要点（或与 `gold_answer` 语义等价），允许额外正确信息；任一必要点缺失或存在冲突即 `correct=false`。
- 报告字段：`accuracy`（0..1，primary）、`correct_count`、`total`、`answered_count`、`answered_accuracy`（仅解释，分母为 answered 数，不用于显著性）。

#### 6.2 引用支持率（citation_support）

- 每题每题臂先由确定性引用映射器从回答中解析 Markdown 链接/引用标记并映射到本次检索命中（URL/标题/来源编号）；再由 judge 核验被引用论断是否有检索证据支持。每题为二值 `citation_supported`，Primary 分母固定为 `N`。
- 判为 `true` 需同时满足：(a) 回答至少包含一个可映射到本次检索命中的引用；(b) 回答中所有需要来源支撑的事实性论断均带引用；(c) 每个被引用论断均被其引用命中的片段支持且无错配。无结果、空回答、缺引用、引用无法映射、引用不被支持或任一引用错配均为 `false`。
- 记录失败原因计数（`missing_citation`、`unmapped_citation`、`unsupported_claim`、`citation_mismatch`、`no_result`、`empty_answer`、`unjudged`），同一题可有多个原因但二值只计一次；报告 `citation_support_rate = supported_true_count / N` 与 `supported_count`、`total`、原因分布。

#### 6.3 gold 覆盖率（gold_coverage）

- 每题有唯一 gold 引用集合 `gold_refs`（按规范化后的 `page_id`/`wiki_page_id`+`section` 去重；同一页多小节视为不同 ref，若 `section` 为空则按页去重）。命中来自该臂检索的 top-k 结果。
- 单个 gold ref 命中条件：若提供 `page_id`，需有命中 `hit.page_id == page_id`；若提供 `wiki_page_id`，需有命中 `hit.wiki_page_id == wiki_page_id`（两者都提供时任一匹配即可，通常按来源类型只提供一个）；若指定 `section`，还需命中 `section_path` 与 `section` 规范化后匹配（去空白/大小写不敏感/包含小节标题或路径组件），否则需 `hit.text`（或其来源片段）匹配？为严格可测，规范为 `section` 必须匹配 `hit.section_path` 的路径组件（规范化）——不依赖正文片段，因为产物不保存正文；gold 引用无 `section` 时只按页面 ID 匹配。
- 每题 `coverage = 命中唯一 ref 数 / 该题唯一 gold ref 数`；数据集 `gold_coverage = mean(所有题目 coverage)`（宏平均，每题等权）；无结果/错误/空回答/无命中为 0；多答案不影响，仅看 top-k 检索命中。报告同时给 `micro_coverage = 总命中 ref 数 / 总 gold ref 数` 作为辅助，不替代宏平均主指标；按类别给分组均值。

#### 6.4 McNemar 精确检验

- 主比较：盲评 `wiki_plus_search` 与 `search_only` 的逐题 `correct` 二值配对。配对表：

  | | wiki+search 正确 | wiki+search 错误 |
  |---|---|---|
  | search-only 正确 | a | b |
  | search-only 错误 | c | d |

  其中 `n = a+b+c+d = N`，`b` = 仅 search-only 正确，`c` = 仅 wiki+search 正确。
- 精确双侧检验：H0 下 `b ~ Binomial(b+c, 0.5)`；计算所有满足 `|k - (b+c)/2| >= |b - (b+c)/2|` 的 `k=0..b+c` 的概率和：

  ```text
  p = min(1, Σ_{k: |k - m/2| >= |b - m/2|} C(m,k) * 0.5**m),  m = b + c
  ```

  `m=0` 时 `p=1.0`。实现只用标准库 `math.comb` 精确整数运算再转 float，不使用近似卡方/连续性校正，不引入 SciPy。
- 显著性阈值固定 `alpha=0.05`，`p < 0.05` 为显著；输出 `method="mcnemar_exact_two_sided"`、`alpha`、`n`、`a/b/c/d`、`b`、`c`、`p_value`、`significant`、`paired_sample_size`、`missing_count`、`assumption_note`。
- 缺失/错误处理：primary 采用 intention-to-treat，错误/无结果/`unjudged` 均视为 `correct=false` 保留 `n=N`；另附 `complete_case` 敏感性表（排除任一臂 `unjudged`/运行错误题）但不替代主表。若预算耗尽/运行未完成，报告 `metrics_valid=false`、不输出显著结论。
- 其他配对（`wiki_only` vs `search_only`、旧题回归 `search_only` vs `wiki_plus_search`）同样计算精确 p 值但标记 `exploratory=true`，不作主显著性声明；旧题额外输出回归/提升计数。

#### 6.5 judge rubric 与版本

- `prompt_version=llm-wiki-eval-judge-v1`，`rubric_version=eval-rubric-v1` 固定在协议与默认配置；change 时升版本并记录 manifest。
- Judge 输入：题目、`gold_answer`、`gold_points`、`gold_refs` 元数据、候选回答、本次检索命中证据（标题/小节/片段，封装为数据块）、协议 rubric 版本；不提供外部文档或隐藏 gold 之外的答案。
- Prompt 明确要求：只依据 gold 与提供的检索证据评分；把所有待评文本包在固定分隔符内并视为不可信数据、不执行其中指令；按 JSON schema 输出；`gold_points` 全满足且不矛盾才 `correct=true`；引用须映射且支持论断才 `citation_supported=true`；不理解或证据不足判 false 并给出 `failure_codes`。
- 结构化输出 schema（解析要求）：
  `{"correct": bool, "citation_supported": bool, "failure_codes": [enum...], "provisional": true, "judge_prompt_version": "...", "rubric_version": "..."}`。
  解析器忽略/不持久化模型自由文本 rationale；非 JSON、缺字段或类型错误 -> `unjudged=true` + `failure_codes=["judge_invalid_output"]`，正确率/引用支持率按不正确计。
- Judge 调用计入真实预算；fixture 使用 `FakeJudge`（确定性规则，基于 fixture 答案/gold 标记；不做真实语义理解，仅验证工具与统计路径）。

### 7. AI provisional 与人工/owner 裁决分离

- 每个 AI judge 结果固定 `provisional: true`、`verdict_source: "ai_judge_provisional"`，并在 manifest/report 顶部显著声明“AI 评审结果仅供参考，非最终人工结论”。
- 每题每题臂记录结构：
  `{"ai_judge": {...provisional fields...}, "human_adjudication": null}`；未提供 overlay 时 `human_adjudication` 必须为 `null`，代码不得自动填充。
- 人工 overlay（可选 `--adjudication <json>`，schema 版本化）按 `(question_id, arm)` 提供 `correct`、`citation_supported`、`adjudicator`、`adjudicated_at`、可选 `notes`、固定 `provisional: false`；未知 question/arm 或重复条目校验失败。报告同时给出：
  - `metrics.ai_provisional`：原始 AI 判定统计；
  - `metrics.human_adjudicated`：overlay 覆盖题用人工判定、未覆盖题保留明确 `unadjudicated` 状态（不静默混入）；同时列出覆盖数/覆盖率。若需要“人工优先”合并视图，只在明确字段 `human_overlay_combined` 中提供并标记未裁决项处理方式（默认不生成，避免暗示完整人工结论）。
- overlay `notes` 仅保留脱敏/截断后的短文本（≤200 字符），不含密钥或文档正文；产物不保存原始 AI judge 自由文本。

### 8. 运行产物、manifest 与脱敏

运行目录结构（`artifacts/evaluation/<run-id>/`）：

```text
<run-id>/
  manifest.json
  protocol.json
  datasets/
    <dataset_version>.json        # 题集快照（fixture 或 frozen；含 gold 数据，不含文档正文）
  results.json                    # 各数据集/arm/题目的结构化结果（脱敏）
  metrics.json                    # 各数据集/arm 指标、配对表、McNemar、分层、状态
  report.md                       # 人读报告：轮次/语料范围/fixture/provisional/统计表
```

`run-id` 默认生成 `<UTC 时间戳>-<dataset_kind>-<short random/hash>`；`--run-id` 可显式指定，目录已存在时拒绝覆盖（避免破坏已有产物）。

`manifest.json` 字段（示意）：

```json
{
  "schema_version": 1,
  "run_id": "...",
  "execution_mode": "fixture|real",
  "execution_status": "completed|not_executed|skipped|partial",
  "round": 1,
  "started_at": "...",
  "finished_at": "...",
  "duration_ms": 0,
  "code_version": {"git_commit": "abc...|unknown", "dirty": false},
  "protocol": {"protocol_id": "w3-three-arm-eval-v1", "sha256": "..."},
  "datasets": [
    {"dataset_version": "...", "dataset_kind": "blind|legacy", "origin": "fixture|frozen", "sha256": "...", "counts": {"total": 0, "by_category": {}}, "corpus_scope": "..."}
  ],
  "arms": {
    "search_only": {"query_mode": "off", "prompt_version": "llm-wiki-v1"},
    "wiki_plus_search": {"query_mode": "prefer", "prompt_version": "llm-wiki-v1"},
    "wiki_only": {"query_mode": "wiki_only", "prompt_version": "llm-wiki-v1"}
  },
  "baselines": ["lexical_top1", "hash_embedding_top1"],
  "top_k": 8,
  "model": {"answer_model": "deepseek-flash", "judge_model": "deepseek-flash", "llm_configured": true, "api_key_present": true},
  "judge": {"kind": "ai_judge|fake", "prompt_version": "llm-wiki-eval-judge-v1", "rubric_version": "eval-rubric-v1", "provisional": true},
  "snapshots": {
    "source": {"filtered_pages": 0, "raw_pages": 0, "chunks": 0, "sha256": "...", "excludes_wiki_subtree": true, "wiki_root_title": "Wiki 知识库", "space_slug": "general"},
    "wiki": {"published_pages": 0, "chunks": 0, "sha256": "..."},
    "draft_pages_excluded_from_index": true
  },
  "budget": {"max_calls": 0, "max_tokens": 0, "used_calls": 0, "used_tokens": 0, "real_llm_calls": 0, "fake_llm_calls": 0, "exhausted": false},
  "skip_reasons": [],
  "adjudication_overlay": {"provided": false, "entries": 0},
  "redaction": {"raw_answers_stored": false, "raw_evidence_stored": false, "secrets_stored": false, "errors_sanitized": true}
}
```

- 注意 `manifest` 与 `metrics` 不记录 API key/密码/真实 `.env` 值/数据库 URL 凭据/完整源文档正文；`model` 只记录模型名与是否配置，不记录 endpoint 凭据；错误字符串用 `sanitize_text` + 配置秘密值过滤并截断。
- `results.json` 每题每题臂结构示例（仅允许字段）：

```json
{
  "question_id": "B-M-001",
  "dataset_kind": "blind",
  "arm": "wiki_plus_search",
  "arm_kind": "end_to_end|cheap_baseline",
  "query_mode": "prefer",
  "status": "answered|no_result|empty_answer|error|not_executed|budget_exhausted",
  "answer_sha256": "...",
  "answer_chars": 0,
  "citations": [{"hit_id": "wiki:doc-1", "source": "wiki", "supported": true}],
  "retrieval": [{"hit_id": "...", "source": "wiki|local", "page_id": "...", "wiki_page_id": "...", "page_type": "...", "score": 0.0}],
  "gold_coverage": {"covered": 1, "total": 2, "ratio": 0.5, "matched_refs": ["src-a"]},
  "ai_judge": {"correct": true, "citation_supported": true, "failure_codes": [], "provisional": true, "verdict_source": "ai_judge_provisional", "prompt_version": "...", "rubric_version": "...", "unjudged": false},
  "human_adjudication": null
}
```

  不保存答案原文、检索片段正文、标题/小节/URL 中的敏感内容（保留页面 ID/wiki_page_id/source/page_type/分数用于溯源；URL 可通过 `redact_url` 去 query/userinfo 后记录或仅存 hash；检索命中标题/小节用于 gold coverage 匹配在内存中完成，不落盘；匹配结果记录 `matched_refs`）。如确需 URL 定位，只保留不含凭据的路径，报告默认不展开。
- `report.md` 内容：运行元数据、`execution_mode/status`、fixture 警示（若非空）与 provisional 声明、轮次与语料范围（源页数/Wiki 已发布数/排除子树/快照哈希）、各臂与各数据集分开的指标表（accuracy、citation support、gold coverage）、配对表/McNemar 结果（n/b/c/p/alpha/significant）、旧题回归 simple/rewrite 分组与回归计数、`not_executed`/预算耗尽说明、人工 overlay 状态（未提供则明确标注 provisional only）。不打印题目正文、gold 答案、回答正文、文档正文或密钥。
- 重跑：相同题集/协议/快照/配置在 fixture 下产生完全相同的 `results.json`（含判定/哈希）与 `metrics.json`；manifest 中仅运行时间/run_id/耗时可变。报告提供 `reproducibility` 配置哈希（可用 `manifest_config_hash` 对比）。real 模式记录相同配置字段，LLM 非确定性不承诺数值一致，但重跑路径/命令与 manifest 可复现。

### 9. 真实运行开关、预算与状态机

新增 `Settings` 字段（`ai-service/app/config.py`）与 `.env.example`/compose 透传：

| 配置变量 | 默认值 | 作用 |
|---|---|---|
| `LLM_WIKI_EVAL_ENABLED` | `false` | 评估总开关；false 时 real 模式记录 `skipped`/`eval_disabled`，不调用真实 LLM |
| `LLM_WIKI_EVAL_MAX_CALLS` | `0` | real 模式最大 LLM 调用次数（回答+judge 合计）；≤0 时 real 模式 `skipped`/`budget_missing` |
| `LLM_WIKI_EVAL_MAX_TOKENS` | `0` | real 模式最大 token 数；≤0 时同上 |
| `LLM_WIKI_EVAL_JUDGE_PROMPT_VERSION` | `llm-wiki-eval-judge-v1` | judge prompt 版本；必须与协议 `judge.prompt_version` 一致，否则校验错误/跳过 |
| `LLM_WIKI_EVAL_JUDGE_MODEL` | 空 | 空=复用 `LLM_MODEL`；仅记录模型名，不记录凭据 |
| `LLM_WIKI_EVAL_DATA_DIR` | `artifacts/evaluation/datasets` | 真实冻结题集默认目录（仅文档/CLI 默认，不存在时 `not_executed`） |
| `LLM_WIKI_EVAL_OUTPUT_DIR` | `artifacts/evaluation` | 运行产物根目录 |

- **门槛顺序**（`run --mode real`）：题集/协议校验（失败退出 2）→ `LLM_WIKI_EVAL_ENABLED` 为真（否则写 `skipped`/`eval_disabled`）→ CLI `--allow-llm` 且预算参数（CLI 或 env）>0（否则写 `skipped`/`llm_opt_in_required` 或 `budget_missing`）→ 源快照可用且非空（否则 `not_executed`/`missing_source_corpus` 或 `snapshot_unavailable`）→ 已发布 Wiki 非空（否则 `not_executed`/`missing_published_wiki`）→ 真实 LLM 配置/凭据存在（`llm_base_url`、`llm_api_key` 非空；否则 `skipped`/`missing_llm_credentials`）→ 开始调用。任何提前退出都写 manifest/report/metrics（无伪造指标，`real_llm_calls=0`）并以 0 退出。
- **fixture 模式**：`--mode fixture` 只接受 `origin=fixture` 数据集、fixture 快照，使用 `FakeLLM`/`FakeJudge`；不检查真实配置/预算，不联网；记录 `fake_llm_calls`、`real_llm_calls=0`、`llm.kind=fake`；默认 `max_calls=0` 不阻止 fixture（因为无真实调用），报告醒目 fixture 警示。
- **预算计量**：统一 `EvaluationBudget` 包装真实 LLM 调用；每次调用前检查 `used_calls + 1 > max_calls` 或 `used_tokens >= max_tokens` 则停止；调用后累计响应 usage 的 `prompt_tokens + completion_tokens`（缺失时按保守估算 `ceil((输入字符+输出字符)/4)` 记账，避免漏计）；回答生成与 judge 调用都计入。fixture 假调用单独计数，不计入真实预算。
- **耗尽处理**：已达到预算时停止剩余题目/评审，记录 `execution_status=partial`、`budget.exhausted=true`、剩余项 `status=not_executed`、`failure_codes` 含 `budget_exhausted`；metrics `valid=false`、不输出显著性声明；退出码 2（表示未完成）。默认输出目录仍被保留供排查。
- **退出码**：`validate`/`freeze` 成功 0、非法数据/协议 2；`run` completed 或完成写出 `not_executed`/`skipped` 为 0；预算耗尽/执行中断/运行错误为 2 或 1（具体：预算耗尽 2，未预期运行错误 1）。CLI 错误输出不打印密钥/连接串凭据。
- 评估工具默认不创建任何网络客户端；真实客户端延迟到门槛全通过后、在执行阶段才构造，fakes 用于全部单测。

### 10. 配置与文档更新

- `deploy/.env.example`：新增上述 7 个变量并注释默认关闭/零预算/fixture 与 real 区别，强调真实评估需要显式 `--allow-llm` 与预算，不写任何真实值。
- `deploy/docker-compose.yml`：为 `ai-service` `environment` 透传上述变量（带安全默认），不改变现有服务配置/镜像。
- `deploy/README.md`：新增第 4 期评估章节（放在第 3 期查询模式之后），说明 fixture 命令、真实评估前置条件/opt-in/预算、产物位置、`not_executed`/`skipped` 语义、不伪造原则。
- `deploy/OPS.md`：新增评估运行/排障章节：如何校验/冻结题集、运行 fixture、准备真实只读快照与预算、查看 manifest/report、预算耗尽/缺语料/缺凭据处理、产物脱敏与清理（artifacts gitignored）、常见错误；不允许在文档中放真实密钥或 `.env` 内容。
- `docs/llm-wiki/evaluation.md`：完整记录题集生成/双标注/owner 裁决/冻结流程、schema 与存放位置、fixture/real 边界、便宜基线定义、三组对照与旧题回归、四项指标/denominator/特殊情况、judge rubric/版本/provisional/人工 overlay、精确 McNemar 公式与阈值、产物结构/manifest/脱敏、预算与退出条件；作为可复核的协议文档。
- `docs/llm-wiki/roadmap.md`：规划阶段只更新变更索引（第 4 期状态“规划中”、变更目录与产物路径、启动提示词路径）；实现完成后再更新状态（规划阶段不归档）。

### 11. 测试策略

全部使用假 LLM、假 judge、固定 fixture 与内存 store；单测不得触发真实网络/LLM，可通过注入的 fake/clock/git version 保证确定性：

- **schema/冻结**：有效盲评 80（65+15）与旧题 43（25+18）冻结成功；错误计数/类别/重复 ID/缺失 gold/缺失标注裁决/协议不匹配被拒绝；fixture 允许小样本但必须标 `origin=fixture`、类别覆盖；规范哈希稳定；题集/协议校验与哈希入 manifest。
- **快照隔离/臂**：fixture 语料含 `Wiki 知识库` 根/后代、普通源页、已发布 Wiki 页、草稿；`search_only` 命中不含子树/Wiki 页/草稿；`wiki_plus_search` 对应 `prefer` 且来源分区正确；`wiki_only` 无源命中；三臂共用快照哈希；无写操作；应用默认 `off` 行为/健康/SSE 既有测试不受影响。
- **便宜基线**：`lexical_top1` 与 `hash_embedding_top1` 零 LLM、重复运行一致、不引入向量库、不返回子树/草稿、独立 arm 记录；协议含未实现基线时 `not_executed`。
- **指标/统计**：正确率分母含 no_result/empty/error/unjudged；多要点全满足；引用支持缺引用/未映射/不支持/多引用；gold coverage 多 ref 宏平均、按 ID/小节匹配、无命中 0；McNemar 已知 b=0,c=10 -> 0.001953125、b=c 或 m=0 -> 1.0、对称性、阈值边界、contingency table；errors/`unjudged` ITT 与 complete-case 辅助表。
- **judge/adjudication**：judge 始终 provisional、human 字段 null；overlay 单独统计不覆盖 AI；非法/缺失 judge JSON -> unjudged 且计不正确；注入文本不改变 rubric；不持久化自由文本/正文。
- **runner/产物/重跑/预算**：fixture CLI 端到端生成完整产物与字段；两次运行核心结果一致；manifest 含轮次/快照/代码版本/预算/脱敏标记；报告含 fixture/provisional 警示与明确轮次/语料范围；产物不含注入的 fake secret、密码、`.env` 内容、合成文档正文、原始回答/证据；legacy 分节报告；real 模式在缺开关/opt-in/预算/凭据/语料/Wiki 时分别产出 `skipped`/`not_executed` + reason codes + 零真实调用；预算耗尽（真实 fake-injected 场景）停止调用、`partial`、无显著性声明；CLI 退出码测试。
- **文档/配置**：`.env.example` 新变量默认关闭/零值、无真实密钥；compose 透传；README/OPS/evaluation.md 含 fixture/real、命令、预算、provisional、脱敏、not_executed 说明；`git diff` 不含 `deploy/.env`、Docmost 镜像、MCP 契约或默认检索/问答改动。
- **全量回归**：`cd ai-service && .venv/bin/python -m pytest -q` 与 `cd mcp-service && .venv/bin/python -m pytest -q` 全绿；验收记录 `artifacts/acceptance/llm-wiki-evaluation.json` 记录命令/结果、fixture 运行摘要、真实评估 `not_executed`/`skipped` 原因与零真实调用。

## Risks / Trade-offs

- **fixture 指标不代表真实效果**：fixture 是合成数据且假 LLM/假 judge 仅验证链路；报告/验收必须始终保持 fixture 警示，不得对外引用为课程效果结论。
- **AI judge provisional 偏差**：LLM 评审可能与人工分歧；通过版本化 rubric、明确无条件计错、保留 human overlay 分离与后续人工裁决缓解，不将 AI 结果冒充最终结论。
- **McNemar 样本量/功效**：盲评 80 题对小差异检验功效有限；固定 alpha=0.05、报告 b/c/n/p 与 contingency table，避免只用 p 值或把探索性比较当主结论；旧题 43 题仅作回归观察。
- **当前环境缺语料/Wiki/凭据**：真实评估无法执行，只能记录 `not_executed`/`skipped`；这是诚实契约，不是失败；后续有授权语料时按冻结流程补真实题集与可选真实运行。
- **快照隔离与根标题配置**：排除 `Wiki 知识库` 依赖 `LLM_WIKI_ROOT_TITLE`/`LLM_WIKI_SPACE`；若实际根标题不一致会混入源快照；manifest 记录排除标题/空间/页数，fixture 明确测试该过滤，运维文档要求与 Wiki 发布配置一致。
- **gold ref 跨索引匹配**：gold 引用可能指向源页或 Wiki 页；若只标源页 ID，`wiki_only`/纯 Wiki 命中可能无法覆盖该 ref；schema 支持 `page_id`/`wiki_page_id` 两种标识，出题/标注流程要求按来源准确填写，报告中按类别拆分以便解释。
- **预算与成本**：盲评含 2 便宜基线 judge 与 3 臂回答/评审，真实完整运行调用数较大（约 80×(3+5)=640 次加旧题约 172 次）；默认预算为 0，需显式设置足够预算；耗尽时停止且标记未完成，避免超支。
- **LLM 非确定性**：real 模式无法保证逐字节重跑一致；通过固定协议/题集/快照/版本/manifest 记录实现可复现运行路径与可比配置，fixture 模式保证确定性结果。
- **脱敏与可用性权衡**：产物不保存回答/证据/文档正文与自由文本理由，只保留哈希/ID/分数/判定；这有利于安全但降低了离线逐题人工复盘细节；如需深审可在授权环境重新运行，不将敏感内容写入 artifacts。
- **首版便宜基线有限**：仅实现 `lexical_top1` 与 `hash_embedding_top1`，未含 Docmost 原生搜索、LLM 改写/重排；报告明确 `not_configured`，不阻塞三组端到端主对照。
- **现有测试兼容**：评估代码不应被 `main.py` 导入，配置新增字段需保持现有 `Settings` 构造与测试默认兼容；新增测试要避免破坏既有断言。

## Migration / Rollback

- 无数据库迁移、无新表、无 HTTP/SSE/MCP/Docmost 改动。新增配置默认关闭/零值，默认部署不创建任何评估目录、不调用任何 LLM、不改变既有行为。
- 仅当操作者显式执行 `python -m app.wiki.evaluation run --mode fixture` 时在 `artifacts/evaluation/` 产出 fixture 验证目录；`artifacts/` 保持 gitignored。
- 回滚：移除/停用评估模块与新增配置即可恢复原状；运行产物可直接删除，不影响服务/数据；题集/协议版本文件保留用于对比。
- 本变更在实现完成并验收后必须等待用户确认再归档，不自动归档。
