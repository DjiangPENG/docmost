# Proposal: add-llm-wiki-auto-maintenance

## Why

第 1–4 期已交付只读底座、`wiki_*` 草稿与发布/回滚闭环、四种查询模式与可复现评估工具。Wiki 内容目前仍主要依赖管理员手工触发生成、审阅与发布；源页新增、改写、归档或删除后，缺少受控的自动感知、变更账本、周期调度与安全自动发布边界，长期维护会积累过期摘要、遗漏章节和重复主题。第 5 期按 `docs/llm-wiki/roadmap.md` 建设「自动维护」：所有自动能力默认关闭，启用后以可审计的队列、预算、幂等指纹和确定性发布门维护 Wiki，且不修改原始课程页、已发布 Wiki 页面内容、默认问答/查询/评估行为或 Docmost/MCP 契约。

## What Changes

- 新增自动维护调度器：仅当 `LLM_WIKI_ENABLED` 与 `LLM_WIKI_AUTO_MAINTENANCE` 同时开启时随 ai-service lifespan 启动；启用后立即执行一轮，之后按 `LLM_WIKI_SCAN_INTERVAL`（默认 900 秒）扫描，`LLM_WIKI_LINT_INTERVAL`/`LLM_WIKI_DREAM_INTERVAL`（默认 86400 秒）轮转 lint/dream；无变更周期零 LLM 调用；失败隔离、可重试、健康可见；关闭时正确取消任务，默认配置不改变现有启动路径。
- 在 Docmost PostgreSQL 以 `wiki_` 前缀新增表：`wiki_pending_changes`、`wiki_jobs`、`wiki_cycles`、`wiki_topics`，沿用幂等 `CREATE TABLE IF NOT EXISTS` 建表；与现有 `wiki_source_pages` 的 `content_hash`、`processed_hash`、`synced_at` 水位线衔接，检测规范源页新增、改写、删除与分类变化。
- 实现变更账本与任务状态机：`pending/applying/done/failed/paused`，支持稳定幂等键、防抖、单批 `LLM_WIKI_MAX_JOBS` 限制、`LLM_WIKI_MAX_ATTEMPTS` 重试、`LLM_WIKI_JOB_STALE_SECONDS` 超时回收、暂停原因（`human_conflict`、`human_edited`、`source_removed`、`awaiting_manual_review`）与结构化 `cycle_report`；每个周期共享调用次数/token 预算，失败重试复用已持久化结果，不重复成功 LLM 调用或重复发布。
- 自动章节补齐（`LLM_WIKI_AUTO_BACKFILL_CHAPTERS`）：为缺失或过期的“第 N 章”规范来源页生成/更新 `source_summary` 草稿；按提示词 hash 与来源内容指纹去重，未变更/已处理项不重复调用 LLM。
- 自动主题发现（`LLM_WIKI_AUTO_TOPIC_DISCOVERY`）：发现 `entity`/`concept`/`comparison` 主题与草稿；按规范标题/别名与反向对比（A vs B 与 B vs A）去重，输入指纹包含提示词 hash 与相关源页内容指纹，同一输入成功后不重复调用 LLM，记录到 `wiki_topics`。
- organizer 建议（`LLM_WIKI_ORGANIZER_ENABLED`）：输出合并、冲突、重定向、索引一致性等建议并持久化；只建议不自动应用；受控 apply 必须管理员显式批准，并走现有审计、发布门、快照回滚机制，默认关闭。
- 自动发布保护不变：草稿仅在页面规则、逐字引用、密钥扫描、来源数量、链接可解析等全部校验通过且 `LLM_WIKI_AUTO_PUBLISH=true` 时才可自动发布；自动发布关闭只留下草稿；写前快照、回读校验、失败回滚、`human_edited`/`human_conflict` 跳过与周期预算均保留，人工编辑/冲突页不得被自动改写。
- 评论软边明确不在本阶段实现：`LLM_WIKI_COMMENTS_ENABLED` 保持默认关闭，不改变默认行为；置位时明确记录为未实现/未启用，不产生评论写入或 LLM 调用。
- `/ai/healthz` 新增顶层 `wiki_auto_maintenance` 分节：启用状态、调度器运行状态、当前/最近 cycle_report、队列与失败/暂停/重试/超时计数、预算与 LLM 调用/token 使用、自动发布统计、评论软边状态与脱敏错误；保持既有 `/health`、`/ai/health`、`wiki`、`llm_wiki`、`wiki_query`、`index`、`links`、`langfuse` 字段兼容且不泄露草稿正文、引用原文或密钥。
- 增加管理员管理接口与 CLI（手动触发周期、查看周期/队列/主题/建议、显式批准 organizer apply）；更新 `deploy/.env.example`、`deploy/docker-compose.yml`、`deploy/README.md`、`deploy/OPS.md` 并新增 `docs/llm-wiki/auto-maintenance.md`；全部单测使用假 LLM、内存 store 与固定时间，生成脱敏验收记录 `artifacts/acceptance/llm-wiki-auto-maintenance.json`，真实环境未执行项如实记录原因。
- 本变更先完成 OpenSpec 规划并停下等待用户确认；不实现其他阶段、不改 Docmost 服务端镜像、不改 MCP 12 工具契约/插件说明、不引入向量库、不重写 BM25、不复用远端 plus6 实现或数据。

## Capabilities

### New Capabilities

- `llm-wiki/auto-maintenance`: 自动维护调度与启用边界、幂等 `wiki_*` 持久化、变更账本/水位线/去重队列与状态机、周期预算与幂等失败恢复、章节来源摘要补齐、自动主题发现与指纹去重、organizer 只建议与人工批准 apply、自动发布保护与人工冲突跳过、评论软边明确不启用、健康观测、管理员 API/CLI、配置文档与验收条件。

### Modified Capabilities

- 无。既有 `llm-wiki/core`、`llm-wiki/publishing`、`llm-wiki/query`、`llm-wiki/evaluation`、`ai-assistant/retrieval`、`ai-assistant/chat`、`document-links`、`mcp-service` 的既有要求与契约保持兼容；`/ai/healthz` 仅新增顶层 `wiki_auto_maintenance` 字段，不改变既有字段与默认行为。

## Impact

- 代码：扩展 `ai-service/app/wiki/schema.py`、`store.py`（新增四表与 Memory/Postgres store 方法）、`service.py`、`generator.py`（主题发现/哈希）、`publisher.py`（按需暴露受控 index 重建辅助）、`cli.py`；新增 `ai-service/app/wiki/auto_maintenance.py`（调度器、账本、状态机、章节补齐、主题发现、organizer、cycle report）；扩展 `ai-service/app/main.py`（lifespan 条件任务、`/ai/healthz` 分节、管理员路由）与 `ai-service/app/config.py`（复用既有 `LLM_WIKI_*` 配置，不新增必填配置）。
- 数据：新增 `wiki_pending_changes`、`wiki_jobs`、`wiki_cycles`、`wiki_topics` 四张表；不修改 `pages` 表、不新增 Docmost 服务端迁移、不修改既有 `wiki_*` 表结构（使用既有 `wiki_source_pages.synced_at` 与哈希字段）。
- 配置/文档：更新 `deploy/.env.example`、`deploy/docker-compose.yml`、`deploy/README.md`、`deploy/OPS.md`，新增 `docs/llm-wiki/auto-maintenance.md`；所有自动开关默认 `false`/安全零值，`deploy/.env` 保持 600 权限与 gitignore。
- 测试与验收：新增 `ai-service/tests/test_wiki_auto_maintenance*.py`，覆盖调度、队列、状态机、预算、章节补齐、主题去重、organizer 人工批准、自动发布保护、冲突跳过、健康可见、默认关闭与脱敏；保持 `ai-service` 与 `mcp-service` 全量测试通过；生成脱敏验收记录，真实环境缺少语料/专用账号时明确记录 `not_executed` 与原因。
- 非目标：不实现评论软边实验、前端审阅 UI、新查询模式、评估体系变更、Docmost 服务端改动、MCP 工具改动或远端 plus6 代码复用；不自动归档变更，等待用户确认。
