# Docmost LLM Wiki 集成分期总方案

- 状态：第 1–5 期均已实现、验收并归档，delta specs 已同步主 specs；第 5 期（`add-llm-wiki-auto-maintenance`）已归档至 `openspec/changes/archive/2026-12-25-add-llm-wiki-auto-maintenance/`
- 日期：2026-12-25
- 依据：Docmost 分享文档《Docmost LLM Wiki 开发》（`/share/jh7av3w37e/p/docmost-llm-wiki-YDLTWKhPL6`）及当前仓库现状
- 适用仓库：`/home/deploy/projects/docmost`

## 变更索引

本文件是父级总方案，每期对应一个独立的平级 OpenSpec 变更；新会话只加载本文件与当前期的变更目录。

### 第 1 期：只读底座（OpenSpec: `add-readonly-link-graph`）

- 变更目录：`openspec/changes/archive/2026-12-25-add-readonly-link-graph/`
  - `proposal.md`：目标、改动范围与影响
  - `specs/document-links/spec.md`：链接图、健康暴露、相关页面、只读审计与规范页分类
  - `specs/ai-assistant/retrieval/spec.md`：检索结果附带相关页面
  - `specs/mcp-service/spec.md`：只读 `get_page_links` 工具与插件说明
  - `design.md`：链接图解析、刷新、MCP 与审计实现方案
  - `tasks.md`：15 项实施与验收任务
- 状态：15/15 已完成并归档；delta specs 已同步到主 `openspec/specs/`；验收记录见 `artifacts/acceptance/readonly-link-graph.json`

### 第 2 期：Wiki 核心闭环（OpenSpec: `add-llm-wiki-core`）

- 变更目录：`openspec/changes/archive/2026-12-25-add-llm-wiki-core/`
  - `proposal.md`：目标、改动范围与影响
  - `specs/llm-wiki/core/spec.md`：数据存储、来源治理、页面规则、校验、生成与健康配置
  - `specs/llm-wiki/publishing/spec.md`：审阅、批准、专用账号发布、快照回滚与冲突保护
  - `design.md`：模块、表结构、规则、发布与回滚设计
  - `tasks.md`：实施与验收任务
- 启动提示词：`docs/llm-wiki/phase2-start-prompt.md`
- 状态：23/23 任务已完成并归档，delta specs 已同步到主 `openspec/specs/`；`ai-service` 100 项测试与 `mcp-service` 22 项回归测试通过；临时 PostgreSQL 集成验证 `wiki_*` 表与 store CRUD；验收记录见 `artifacts/acceptance/llm-wiki-core.json`。真实环境私有测试空间 mention 反链实验与 Pilot A/B 因当前环境未配置专用账号且规范语料为空，记录为 `not_executed`/`skipped`，未伪造结果。

### 第 3 期：查询模式（OpenSpec: `add-llm-wiki-query-modes`）

- 变更目录：`openspec/changes/archive/2026-12-25-add-llm-wiki-query-modes/`
  - `proposal.md`：目标、改动范围与影响
  - `specs/llm-wiki/query/spec.md`：查询模式配置与生效边界、独立 Wiki BM25 索引、四模式路由、权限与草稿隔离、来源分区、健康与部署文档
  - `specs/ai-assistant/retrieval/spec.md`：查询模式感知的检索、源索引排除 Wiki 子树与 `search_docs` 工具一致性
  - `design.md`：模式语义、Wiki 索引、路由配额、提示词分区、健康刷新与配置实现方案
  - `tasks.md`：实施、测试与验收任务
- 启动提示词：`docs/llm-wiki/phase3-start-prompt.md`
- 状态：18/18 任务已完成并归档，delta specs 已同步到主 `openspec/specs/`；OpenSpec 严格校验通过；`ai-service` 115 项测试与 `mcp-service` 22 项回归测试通过；验收记录见 `artifacts/acceptance/llm-wiki-query-modes.json`。

### 第 4 期：评估体系（OpenSpec: `add-llm-wiki-evaluation`）

- 变更目录：`openspec/changes/archive/2026-12-25-add-llm-wiki-evaluation/`
  - `proposal.md`：目标、范围、fixture/real 边界与影响
  - `specs/llm-wiki/evaluation/spec.md`：题集冻结/协议、只读快照隔离、便宜基线、三组对照与旧题回归、四项指标/精确 McNemar、provisional judge、产物脱敏、默认关闭/预算与验收条件
  - `design.md`：离线评估入口、数据格式/存放位置、生成/标注/裁决流程、快照隔离、指标 rubric、人工 overlay、产物 manifest 与运行开关设计
  - `tasks.md`：实施、测试与验收任务
- 启动提示词：`docs/llm-wiki/phase4-start-prompt.md`
- 状态：37/37 任务已完成并归档，delta specs 已同步到主 `openspec/specs/llm-wiki/evaluation/spec.md`；OpenSpec 严格校验通过；`ai-service` 133 项与 `mcp-service` 22 项回归测试通过；fixture 两次端到端运行 `fixture-e2e-1`/`fixture-e2e-2` 的 `results.json` 与 `metrics.json` 字节一致、零真实 LLM 调用；真实评估因当前环境缺少授权语料/已发布 Wiki/真实冻结题集且默认关闭零预算，如实记录为 `not_executed`（见验收记录）。评估产物见 `artifacts/evaluation/<run-id>/`、验收记录见 `artifacts/acceptance/llm-wiki-evaluation.json`。

### 第 5 期：自动维护（OpenSpec: `add-llm-wiki-auto-maintenance`）

- 变更目录：`openspec/changes/archive/2026-12-25-add-llm-wiki-auto-maintenance/`
  - `proposal.md`：目标、改动范围、影响与非目标
  - `specs/llm-wiki/auto-maintenance/spec.md`：调度与默认关闭、四表持久化、账本/水位线/状态机、预算与幂等恢复、章节补齐、主题发现、organizer 仅建议与人工批准 apply、自动发布保护、评论软边不实现、健康观测、管理员 API/CLI、配置文档与验收条件
  - `design.md`：表结构、调度/状态机/并发锁/事务边界、指纹去重、重试不重复 LLM/发布、健康字段与运维界面设计
  - `tasks.md`：实施、测试、文档与验收退出任务
- 启动提示词：`docs/llm-wiki/phase5-start-prompt.md`
- 运行手册：`docs/llm-wiki/auto-maintenance.md`（调度、账本/状态机、预算、章节补齐/主题发现、organizer 人工批准 apply、自动发布保护、健康/API/CLI、排障与评论边界）；部署说明见 `deploy/README.md` 第 15 节与 `deploy/OPS.md` 第 14 节
- 范围见「8. 分期路线图 · 第 5 期」。
- 状态：50/50 任务已完成并归档，delta specs 已同步到主 `openspec/specs/llm-wiki/auto-maintenance/spec.md`；OpenSpec 严格校验通过；`ai-service` 169 项与 `mcp-service` 22 项全量测试通过；验收记录见 `artifacts/acceptance/llm-wiki-auto-maintenance.json`；真实环境未执行项已如实记录。

## 1. 目标与非目标

**目标**：在现有 Docmost + ai-service + mcp-service 平台上实现 LLM Wiki——原始课程页保持只读作为唯一事实源；在 `general` 空间建立独立的 `Wiki 知识库` 子树；AI 生成来源摘要/实体/概念/对比/综合页，每条事实带可回原文的引用，页面间用 mention 进入原生反链；草稿经机器审计、人工审阅后发布；查询默认 `wiki + 搜索`；最后按 owner 批准开启自动维护。同时按文档要求给 MCP 增加只读 `get_page_links` 并更新 Claude Code Skill。

**非目标**：

- 不修改原始文档；原始资料是唯一事实源。
- 不用 wiki 取代搜索；默认是 `wiki + 搜索` 组合。
- 不引入向量数据库或重写现有检索架构。
- 不自动覆盖人工编辑过的页面。
- 不修改 Docmost 服务端镜像；沿用现有前端补丁与侧车服务模式。
- 首版不做前端审阅 UI（人工审阅通过导出文档 + 评论/裁决 + CLI 完成）。
- 不复用远端 plus6 实例的实现代码或数据。

## 2. 当前基线

- `ai-service`（FastAPI，3050）：`app/rag/*` 对全部 `pages` 做 BM25 分块检索；`app/main.py` 提供 `/ai/chat` SSE 与 `/ai/health`；会话表 `ai_sessions`、`ai_messages`、`ai_feedback` 存于 Docmost PostgreSQL；写入经 `editing-proxy` 的 Markdown 接口（管理员凭据/用户令牌）。
- `mcp-service`（FastMCP，3060）：第 1 期后 12 个工具、三层令牌、`/mcp`；插件 Skill 位于 `plugins/docmost-ai/skills/docmost-ai/SKILL.md`。
- 网关与部署：Nginx 3020，`/ai/` 转发到 ai-service，`/mcp` 转发到 mcp-service；备份脚本 `pg_dump` 默认覆盖同库新增表。
- 第 1 期只读底座已实现：`links.py` 链接图、`/ai/healthz`、`wiki/` 只读审计与规范页决定文件、检索相关页面、MCP `get_page_links`（12 个工具）；本地环境尚无课程语料，Pilot A/B 前需准备私有测试空间样例。
- 现有 OpenSpec 能力共 14 个：`ai-assistant/{access-control,chat,retrieval,writeback}`、`api-gateway`、`collaborative-editing`、`diagram-generation`、`document-import`、`document-links`、`frontend-experience`、`mcp-service`、`observability`、`platform-deployment`、`user-registration`。

## 3. 总体架构

```text
                         +-------------------------------+
                         |   Docmost (0.98.1 + 前端补丁)  |
                         |  general: 源页(只读) + 知识地图 |
                         |          Wiki 知识库(子树)      |
                         +---------+---------------------+
                                   ^  |  ProseMirror JSON
                    mention 节点写回|  |  读 pages.content
                                   |  v
+------------------+     +---------+------------------------------+
| mcp-service      |     | ai-service (3050)                    |
| 11 工具 +        |     |  - 只读底座: 链接图 / 审计 / 相关页面  |
| get_page_links   |     |  - Wiki store: Postgres wiki_* 表     |
| (只读)           |     |  - 生成/校验/审阅/发布/回滚/快照       |
+--------+---------+     |  - 查询: search-only / prefer / ...  |
         |               |  - 评估工具 + 自动维护调度器           |
         |               +---------+----------------------------+
         |                         |  复用 DOCMOST_URL / LLM_* / Postgres
         v                         v
   Docmost API <------------- 专用写入账号(仅 Wiki 子树可编辑)
         ^
         |  /mcp, /ai/ 经 Nginx 3020 同源路由
```

## 4. 核心架构决策

1. **Wiki 核心放在 ai-service**：不新建服务、不修改 Docmost 服务端镜像；mcp-service 只新增只读 `get_page_links`，保持现有 11 个工具契约不变。
2. **复用 Docmost PostgreSQL**：wiki 表以 `wiki_` 为前缀，由 ai-service 启动时幂等建表（沿用 `sessions.py` 的 `ensure_schema` 风格）。备份脚本无需改动即可覆盖 wiki 数据。
3. **源页只读与双索引**：wiki 启用后，源索引排除 `Wiki 知识库` 子树；wiki 页使用独立 BM25 索引；草稿只存数据库，不进 Docmost、不进任何索引、不可被搜索。
4. **专用写入身份与写回机制**：专用写入账号（`DOCMOST_WIKI_EMAIL` / `DOCMOST_WIKI_PASSWORD`，非管理员，权限限定 Wiki 子树）登录换取会话；通过 Docmost `/api/pages/create|update` 的 `format=json` 写 ProseMirror，页面互链写 `mention` 节点（`entityType: "page"`、`entityId`、`slugId`、`label`、`creatorId`），等待 Docmost 队列生成原生反链（异步，通常约 60 秒）；每次写前存完整快照，回读校验，失败可回滚。
5. **确定性发布门**：页面类型规则、逐字引用校验、来源数量、密钥扫描、冲突显式标注、链接可解析、对比页维度约束和索引目录全部由代码校验，不依赖模型自觉。
6. **查询模式**：`LLM_WIKI_QUERY_MODE` 取值 `off`（代码默认）/ `prefer` / `wiki_only` / `fallback`。`prefer` = 先给 wiki 整理内容，再附排除 wiki 后的原文片段，不是二选一。
7. **安全默认**：`LLM_WIKI_ENABLED`、自动维护、自动发布、自动主题发现、organizer、评论软边全部默认关闭；生产观察期通过 `deploy/.env` 显式开启；自动发布仍受引用校验、密钥扫描、写前快照、`human_conflict` 保护；organizer 只产出建议，不自动应用。
8. **模型与预算**：复用现有 `LLM_BASE_URL` / `LLM_API_KEY` / `LLM_MODEL`；提示词带版本号（如 `llm-wiki-v7`）；周期预算与调用上限可配；单测一律使用假 LLM，真实调用只发生在显式试点的调用次数预算内。
9. **健康与观测**：新增 `/ai/healthz` 汇总 chunks、links、wiki、llm_wiki、wiki_query、langfuse 状态，保留现有 `/health` 与 `/ai/health`；不输出密钥或草稿正文。
10. **权限边界**：现有 MCP/编辑写入管理员通道不变；wiki 发布链独立使用专用账号，避免 AI 获得管理员权限。

## 5. 页面类型与内容规则

| 类型 | 用途 | 关键约束 |
|---|---|---|
| `source_summary` | 一篇源页对应一篇摘要 | 末尾 `Key Takeaways`；存在冲突时 `Contradictions / Updates` |
| `entity` | 人/工具/项目 | 发布需 ≥2 个独立来源 |
| `concept` | 方法/指标/机制 | 发布需 ≥2 个独立来源 |
| `comparison` | A vs B 对照 | ≥2 个独立来源；固定维度（定义与定位、核心机制、适用场景、优点、局限与风险、选型建议），≥4 个维度、每侧 ≥2 条、引用占比 10%–60% |
| `synthesis` | 跨文档综合 | ≥2 个独立来源 |
| `index` | `Wiki 知识库` 根目录 | 只由确定性构建器从已发布页面生成，AI 不编排目录 |

统一规则：每条事实带来源页 + 小节 + 原文；来源冲突并列双方；单来源只能做摘要/草稿；页面互链使用 mention；日志不作为正式页面类型。

## 6. 数据模型（Postgres，`wiki_` 前缀）

- `wiki_source_pages`：源页指纹（content hash、updated_at）、规范/归档/待清理分类、处理水位。
- `wiki_pages`：草稿/已发布/已归档 wiki 页，`docmost_page_id`、类型、slug、标题、正文、元数据、revision、`human_edited`、来源页列表。
- `wiki_items`、`wiki_citations`：结构化事实条目与逐字引用（来源页、小节、原文、校验结果）。
- `wiki_links`：wiki 页互链、来源引用链接、解析/悬空状态。
- `wiki_revisions`：发布前快照与回滚记录（含 Docmost 原始 content JSON）。
- 自动维护阶段增加 `wiki_pending_changes`、`wiki_jobs`、`wiki_cycles`、`wiki_topics`。

评估结果落 `artifacts/` 文件，不强制入库。

## 7. 配置与默认值

| 变量 | 默认值 | 说明 |
|---|---|---|
| `LLM_WIKI_ENABLED` | `false` | Wiki 总开关（生成/发布/查询前置条件） |
| `LLM_WIKI_QUERY_MODE` | `off` | `off` / `prefer` / `wiki_only` / `fallback` |
| `LLM_WIKI_SPACE` | `general` | 目标空间 slug |
| `LLM_WIKI_ROOT_TITLE` | `Wiki 知识库` | Wiki 子树根页标题 |
| `LLM_WIKI_AUTO_MAINTENANCE` | `false` | 自动维护调度器 |
| `LLM_WIKI_AUTO_PUBLISH` | `false` | 自动发布（仍受发布门保护） |
| `LLM_WIKI_ORGANIZER_ENABLED` | `false` | 组织者建议（只建议不自动应用） |
| `LLM_WIKI_AUTO_BACKFILL_CHAPTERS` | `false` | 自动补齐“第 N 章”来源摘要 |
| `LLM_WIKI_AUTO_TOPIC_DISCOVERY` | `false` | 自动主题发现与对比页创建 |
| `LLM_WIKI_COMMENTS_ENABLED` | `false` | 评论软边实验（默认关闭） |
| `LLM_WIKI_SCAN_INTERVAL` | `900` | 调度扫描间隔（秒） |
| `LLM_WIKI_DEBOUNCE_SECONDS` | `120` | 源页变更防抖（秒） |
| `LLM_WIKI_LINT_INTERVAL` | `86400` | 结构检查间隔（秒） |
| `LLM_WIKI_DREAM_INTERVAL` | `86400` | 离线整理间隔（秒） |
| `LLM_WIKI_JOB_STALE_SECONDS` | `1800` | 任务超时回收（秒） |
| `LLM_WIKI_MAX_ATTEMPTS` | `3` | 任务最大重试次数 |
| `LLM_WIKI_MAX_JOBS` | `10` | 单批任务上限 |
| `LLM_WIKI_PROMPT_VERSION` | `llm-wiki-v1` | 提示词版本标识 |
| `LLM_WIKI_MAX_CALLS` / `LLM_WIKI_MAX_TOKENS` | `10` / `60000` | 周期生成预算上限；`<=0` 禁止真实 LLM 调用，确定性维护仍可运行 |
| `DOCMOST_WIKI_EMAIL` / `DOCMOST_WIKI_PASSWORD` | 无 | 专用写入账号，仅存 600 权限的 `deploy/.env` |

规范页决定文件：`ai-service/app/wiki/data/canonical-decisions.json`，包含 `space`、`confirmed_at`、`canonical`、`archived`、`pending_cleanup` 列表。

## 8. 分期路线图

### 第 1 期：只读底座（对应文档阶段 1–2）

- 只读审计：从数据库统计页数/字数/空页/重复页，按规范页决定文件输出审计报告；不写库。
- 链接图：解析 ProseMirror 内容，抽取 `hierarchy`、`mention`、`link_internal`、`link_plain` 四类边；统计 `pages/edges/by_kind/dangling/zero_incoming`；提供按权限过滤的相关页面查询。
- 检索集成：搜索命中附带相关页面，`search_docs` 工具返回相关页，提示词加入「相关页面」小节。
- MCP 与 Skill：新增只读 `get_page_links(page_id)`（走 `/api/pages/backlinks` 与页面内容解析），工具数 11 → 12；更新插件 `SKILL.md` 与 README。
- 内容治理（运营动作，非代码）：在目标实例确认规范页、设置 `知识地图`、补入口导航链接。
- 退出条件：单测覆盖四类边、悬空/零入链与权限过滤；`/ai/healthz` 暴露链接统计；现有测试全通过；无任何写入。

### 第 2 期：Wiki 核心闭环（对应文档阶段 3–5）

- 建表与 Wiki store；六类页面规则与确定性校验器（逐字引用、来源数、密钥扫描、对比维度、目录生成、链接解析）。
- 生成管线：读只读源页与规范页清单 → 结构化草稿（含 items、citations、links、meta）→ 草稿入库；按来源页/主题生成；记录提示词版本；试调用有次数/token 预算。
- 审阅与发布：管理员 CLI/接口导出草稿、审计、批准、发布、回滚；发布使用专用账号写 Docmost JSON（含 mention 节点），写前快照，回读校验，检测 `human_conflict`。
- 前置验证：先在私有测试空间做一次 mention 写入实验，确认约 60 秒后进入原生反链。
- Pilot A/B：`评测与可观测性`、`RAG 与 Agent 工具链` 两主题；生成 → 审计 → 人工审阅 → 修订 → 私有空间验收 → 明确批准后发布。
- 退出条件：私有测试空间发布 v1 → v2 → 回滚 v1 成功；草稿不进索引；源页未改动；测试使用假 LLM；所有开关默认关闭。

### 第 3 期：查询模式（对应文档阶段 6 前半）

- 实现 `off / prefer / wiki_only / fallback`；wiki 独立索引，`prefer` 下源检索排除 wiki 子树，权限过滤同时作用于两者。
- `prefer` 提示格式：先 wiki 整理内容，再附原文片段；引用与来源标注可区分。
- 健康接口增加 wiki 统计；`off` 保持现有行为完全不变。
- 退出条件：四种模式单测通过；`wiki_only` 标明实验用途；默认 `off`。

### 第 4 期：评估体系（对应文档阶段 6–7）

- 冻结盲评题集（80 题：65 跨文档 + 15 单文档）与题集版本/协议号；生成/标注/裁决流程记录。
- 便宜基线 + 三组端到端对照（`search-only`、`wiki+search`、`wiki-only`）+ 旧题回归（25 简单 + 18 改写题）。
- 指标：正确率、引用支持率、gold 覆盖、McNemar 显著性；AI 评审标明 provisional；结果落 `artifacts/`，不在仓库存密钥。
- 退出条件：同一题集与协议可复现重跑；报告包含轮次与语料范围说明。

### 第 5 期：自动维护（对应文档阶段 9）

- 调度器：启用后立即一轮，之后每 900 秒扫描；夜间 lint/dream 按 86400 秒轮转；无变更周期调用次数为 0。
- 变更账本与水位线：源页新增/改写/删除入队，状态 `pending/applying/failed`，重试/超时/暂停类型/队列上限；每轮产出 `cycle_report`。
- 自动补齐“第 N 章”来源摘要；自动主题发现（entity/concept/comparison，标题/别名/反向对比去重，输入指纹含提示词 hash，成功后不重复调用 LLM）；organizer 只输出建议（合并、冲突、重定向、索引一致性），受控 apply 需人工批准。
- 自动发布保护不变：逐字引用校验、密钥扫描、写前快照、`human_conflict` 跳过、可回滚、周期预算；评论软边保持默认关闭。
- 退出条件：假 LLM 周期单测通过；无变更周期零调用；自动发布仅在全部校验通过时发生；人工编辑页被跳过；`cycle_report` 在 `/ai/healthz` 可见。

## 9. 测试与验收策略

- `ai-service` 与 `mcp-service` 的 pytest 全量通过；MCP 工具清单测试更新为 12；现有 MCP 工具契约不变。
- 写入相关验收全部在私有测试空间进行，先回滚演练再试点；真实 DeepSeek 仅用于显式试点并受预算限制。
- 每期更新 `deploy/.env.example`、`deploy/README.md`、`deploy/OPS.md` 对应开关与排障说明；不改动 Docmost 服务端镜像。
- 现有 OpenSpec 能力保持兼容；每期实现前先用 OpenSpec 建立对应变更（proposal/design/specs/tasks）。

## 10. 待确认与风险

1. **语料环境**：本地部署目前只有 3 个 smoke 页；Pilot A/B 需要先在目标实例导入课程资料到 `general`，或在私有测试空间准备样例语料。
2. **专用写入账号**：需要在目标实例创建账号并限定到 `Wiki 知识库` 可编辑权限，`deploy/.env` 增加对应变量。
3. **审阅载体**：首版不含前端审阅 UI，人工意见通过导出文档 + Docmost 评论 + CLI 批准完成；如需要 UI 另开变更。
4. **远端参考实例**：plus6 实例已运行一份 LLM Wiki 实现，可作为行为对照，但本方案按文档从零实现，不复用其代码或数据。
