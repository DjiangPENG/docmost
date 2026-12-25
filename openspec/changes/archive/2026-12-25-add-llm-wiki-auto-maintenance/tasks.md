# Tasks: add-llm-wiki-auto-maintenance

## 1. 配置视图与持久化表

- [x] 1.1 在 `ai-service/app/wiki/auto_maintenance.py` 定义 `AutoMaintenanceConfig`（基于现有 `Settings` 计算 `effective = llm_wiki_enabled and llm_wiki_auto_maintenance`，读取 interval/debounce/stale/max_attempts/max_jobs/budget/prompt_version/各功能开关，安全处理 <=0 间隔/预算并暴露配置诊断），不新增必填配置项、不改变 `Settings` 既有默认值。
- [x] 1.2 扩展 `ai-service/app/wiki/schema.py`：追加 `wiki_pending_changes`、`wiki_jobs`、`wiki_cycles`、`wiki_topics` 的幂等 `CREATE TABLE IF NOT EXISTS` / 索引 DDL（含活动状态部分唯一索引与查询索引），提供单独 `ensure_auto_maintenance_schema()` 或等效函数；保留既有六表 DDL 与数据不变，确保重复执行/旧库迁移幂等且失败可隔离。
- [x] 1.3 扩展 `ai-service/app/wiki/store.py`：为 Memory 与 Postgres 增加同构数据类/方法——账本原子 upsert 与快照水位线事务、任务创建/幂等 upsert、原子 `claim_jobs(limit, now, owner)`（Postgres `FOR UPDATE SKIP LOCKED` 或等效，Memory 锁）、stale 回收、任务/账本状态迁移、`done` 任务按 `job_key`/指纹查询、周期记录与 `cycle_report` 持久化、主题 upsert/查询/去重、organizer 建议读写、周期互斥锁 `acquire_cycle_lock`/释放；错误消息经脱敏截断。
- [x] 1.4 扩展 `ai-service/app/wiki/schema.py`/`store.py` 兼容性检查测试基础：确认旧六表 `WIKI_TABLES` 与现有 schema 测试断言不变，新表初始化失败不影响服务启动与既有接口。

## 2. 调度器与生命周期

- [x] 2.1 实现 `WikiAutoMaintenanceScheduler`：可注入 clock/sleep/stop event；`start()` 在生效时立即执行一轮（`trigger="startup"`），之后按 `LLM_WIKI_SCAN_INTERVAL` 等待并执行周期（`trigger="schedule"`）；`stop()`/取消时设置停止信号、取消等待/任务并等待退出，无悬挂 task；单周期异常捕获写脱敏错误且不终止循环。
- [x] 2.2 实现 lint/dream 轮转：根据最近 `done` 的 `lint`/`dream` 任务或首个周期时间判断 `LLM_WIKI_LINT_INTERVAL`/`LLM_WIKI_DREAM_INTERVAL` 到期；到期创建并执行确定性本地审计任务（零 LLM），未到期跳过；结果计入 `cycle_report`。
- [x] 2.3 集成 `ai-service/app/main.py` lifespan：仅当 `effective=true` 且自动维护 schema 成功时创建 manager/service/scheduler 并启动；关闭、schema 失败或 lifespan 退出时正确清理；默认关闭不启动任务、不初始化新表、不改变既有启动/关停路径；健康对象在禁用时不访问新表。
- [x] 2.4 为 `create_app` 增加可注入的自动维护 manager/clock（仅供测试），保证现有 `create_app` 调用兼容。

## 3. 变更账本、水位线、队列与预算

- [x] 3.1 实现只读规范源快照采集：复用现有 `wiki_source_provider`/`fetch_source_pages_from_db`、`exclude_wiki_subtree`、目标空间与 `classify_page`；快照只保留 ID/标题/内容 hash/分类等元数据，不写源页、不将正文写入账本/日志。
- [x] 3.2 实现 `apply_source_snapshot` 事务：按设计 4.2 比较当前快照与 `wiki_source_pages` 检测 added/content_changed/category_changed/removed（含重新出现与最近事件判断）；在单事务内更新源页水位线元数据（保留 `processed_hash`/`processed_at`）、写入 `wiki_pending_changes`（`dedupe_key`、`available_at=now+debounce`、`fingerprint`、脱敏 `last_error`），删除来源不物理删除行、不生成自动删除动作。
- [x] 3.3 实现任务状态机：`pending/applying/done/failed/paused`；支持 `LLM_WIKI_DEBOUNCE_SECONDS` 防抖、单周期 `LLM_WIKI_MAX_JOBS` 领取上限与 `deferred`、`LLM_WIKI_MAX_ATTEMPTS` 重试、`LLM_WIKI_JOB_STALE_SECONDS` stale 回收与 `timeouts/stale_recovered` 计数、四类暂停原因（`human_conflict`/`human_edited`/`source_removed`/`awaiting_manual_review`）；领取使用 `claimed_by`/`claimed_at` 乐观校验避免回收后双写。
- [x] 3.4 实现共享 `GenerationBudget` 周期预算：按 `LLM_WIKI_MAX_CALLS`/`LLM_WIKI_MAX_TOKENS` 覆盖章节补齐、主题扫描/草稿；调用前检查耗尽即停止新 LLM 调用并保留待办；记录 calls/tokens/上限/耗尽状态；`<=0` 预算不允许真实 LLM 调用但允许确定性维护。
- [x] 3.5 实现幂等失败恢复：LLM 成功立即持久化结果到任务 `result_json`（草稿落库后替换为指针）；草稿/任务/主题/水位线更新事务边界；重试顺序先复用 `draft_slug`/已持久化结果，不重复调用 LLM；自动发布前/重试时先检查已发布 revision/hash，不重复发布成功版本。
- [x] 3.6 实现 `run_cycle` 编排与结构化 `cycle_report`（字段按 design 6.2），持久化 `wiki_cycles`（含 trigger/actor/时间/预算/使用/status/report/脱敏 error）；周期锁忙时调度跳过、手动触发返回 busy；周期内步骤与任务错误隔离、预算耗尽即时停止并记录 partial/deferred。

## 4. 自动章节补齐

- [x] 4.1 实现“第 N 章”标题匹配（阿拉伯数字与中文数字，允许空格/前后空白/标题后缀），仅对规范来源且未归档/非排除页生效；非章节页不进入补齐候选。
- [x] 4.2 实现章节摘要候选与输入指纹：包含 `prompt_version`、静态 `prompt_hash`、`source_page_id`、当前 `content_hash`；对照 `processed_hash`、既有 `done` 任务指纹与已有草稿判断缺失/过期/未变更；相同输入成功跳过且零 LLM；提示词/内容变化才重新处理。
- [x] 4.3 实现章节补齐任务处理：目标页面 `human_edited`/`human_conflict` 时调用 LLM 前暂停并记录原因；复用 `build_generation_messages`/`parse_llm_json`/`finalize_generated_draft`/`validate_draft` 生成或修订 `source_summary` 草稿；成功事务更新草稿、任务指针、来源 `processed_hash` 与账本状态；校验失败保留可审阅草稿/错误而不发布。
- [x] 4.4 将章节补齐接入周期队列、预算、`cycle_report.drafts` 与 `wiki_cycles` 统计，保证自动发布关闭时仅留下待审阅草稿。

## 5. 自动主题发现

- [x] 5.1 实现主题规范化与去重键：NFKC + casefold + 标点/空白规范化；`entity`/`concept`/`comparison` 类型校验；对比按 `vs/vs./versus/对比` 拆分两侧排序生成规范 `topic_key`，确保 `A vs B` 与 `B vs A` 同键；标题/别名集合与现有 `wiki_pages`（含草稿/已发布/归档）、`wiki_topics`、活动任务去重。
- [x] 5.2 实现主题发现扫描与输入指纹：全量规范来源集合指纹（含 `prompt_version`、`prompt_hash`、排序的 `{page_id, content_hash}`）门控发现 LLM 调用，未变化成功后零调用；解析候选、过滤非规范/归档来源与非法类型；将候选与相关来源指纹暂存任务 `result_json` 并转为 `topic_draft` 任务；扫描成功/部分完成支持幂等恢复。
- [x] 5.3 实现主题草稿生成：候选草稿指纹包含 `prompt_version`、`prompt_hash`、`topic_type`、`topic_key`、相关规范来源内容指纹；复用 `generate_topic`/规则校验生成 `entity`/`concept`/`comparison` 草稿；相同指纹已成功不调用 LLM；与现有自动主题同键指纹变化时更新/修订而不重复建题；人工保护/归档主题跳过并记录。
- [x] 5.4 实现 `wiki_topics` 持久化与状态（`discovered/draft/published/archived/failed`、指纹/来源元数据/关联 slug/脱敏错误），接入队列预算、`cycle_report.topics`、周期报告去重计数与自动发布候选；非规范/归档来源不产生主题记录或调用。

## 6. organizer 建议与受控 apply

- [x] 6.1 实现 organizer 确定性分析（仅当 `LLM_WIKI_ORGANIZER_ENABLED=true`）：从已存储页面/链接/引用/来源水位线/索引状态生成 `merge`/`conflict`/`redirect`/`index_consistency` 建议，稳定 `suggestion_id`/指纹去重，建议只含目标 ID/slug/哈希/摘要元数据（无正文）；写入 `wiki_jobs` organizer 结果并投影至周期报告；确认不自动应用、不写草稿/页面/索引、不调用 LLM。
- [x] 6.2 实现 organizer 证据过期检查与查询：读取最新/历史建议并校验当前目标指纹；记录 suggestion 状态（open/applied/skipped/acknowledged）与操作者/时间；重复周期同指纹不重复生成。
- [x] 6.3 实现受控 apply 服务逻辑：校验管理员显式批准与 actor、建议存在/开放/未过期；`index_consistency` 走既有确定性索引重建/发布/快照/回读/失败回滚，遇人工编辑/冲突跳过记录；`merge`/`redirect` 仅生成或修订草稿并走既有校验/审计（不自动发布）；`conflict` 仅记录确认/忽略，不改写内容；重复 apply 幂等、不重复写入。

## 7. 自动发布保护与人工冲突跳过

- [x] 7.1 实现自动维护草稿发布门：仅当 `LLM_WIKI_AUTO_PUBLISH=true`、草稿来源/指纹与任务一致、`validate_draft` 全通过（页面规则/逐字引用/密钥扫描/来源数量/链接解析/对比与摘要约束）、目标无 `human_edited`/`human_conflict` 且发布前 Docmost 快照无漂移时，才通过既有 `audit_draft` → 审批哈希绑定（auto-maintenance actor）→ `WikiPublisher.publish` 自动发布；关闭时一律仅保留草稿并计 `awaiting_review`。
- [x] 7.2 保留写前快照、readback 校验、失败自动回滚、revision 记录与人工冲突检测；发布前检查并处理人工冲突/人工编辑/漂移（设置/保留冲突标记、跳过、暂停原因与报告计数），人工页面内容不被覆盖。
- [x] 7.3 实现自动发布幂等：发布成功立即持久化 revision/docmost id/hash 并标记 done；重试先检查已发布匹配状态直接复用；发布失败回滚后按预算/重试策略处理，绝不重复发布成功版本。
- [x] 7.4 接入周期报告 `auto_publish` 统计（published/skipped/rolled_back/reasons）与健康字段，并验证自动发布关闭/校验失败/冲突/回滚各路径。

## 8. 健康观测、管理 API/CLI 与评论软边

- [x] 8.1 扩展 `/ai/healthz` 顶层 `wiki_auto_maintenance` 分节（字段按 design 10.1）：禁用静态返回且不查询新表；启用返回 configured/enabled/effective/scheduler_running/status/schema_ready/current_cycle/latest_cycle_report/queue 计数与 paused_reasons/retries/timeouts/deferred/llm 预算与使用/auto_publish 统计/comments_soft_edge/last_error（脱敏）；查询异常隔离；保持既有 `/health`、`/ai/health`、`llm_wiki`、`wiki_query`、`wiki` 键集合兼容。
- [x] 8.2 实现管理员路由（design 10.2）：`GET status/cycles/queue/topics/organizer/suggestions`、`POST run`、`POST organizer/suggestions/{id}/apply`；沿用 `get_current_user` + `require_wiki_admin`，401/403/400/404/409 正确；关闭时 run 零写入零调用；apply 需 `approved=true` 并记录 actor/走既有审计发布回滚；所有响应/日志脱敏。
- [x] 8.3 扩展 `ai-service/app/wiki/cli.py` 子命令：`auto-status`、`auto-run`、`auto-cycles`、`auto-queue`、`auto-topics`、`auto-organizer-suggestions`、`auto-apply-suggestion --id --approve`；显式批准校验、关闭时退出码 2 且无副作用、错误脱敏、不打印密钥/正文。
- [x] 8.4 实现评论软边边界：`LLM_WIKI_COMMENTS_ENABLED` 默认 false；置 true 时周期/健康固定 `comments_soft_edge="not_implemented"`，不新增评论写入/同步/LLM 调用，不改默认评论行为；将该决定写入文档与测试断言。

## 9. 配置与部署文档

- [x] 9.1 核对并更新 `deploy/.env.example`：所有第 5 期开关/间隔/预算变量默认关闭或安全零值并带清晰注释（尤其双开关生效边界、自动发布保持关闭、organizer 仅建议、评论软边不实现），不写真实密钥或 `.env` 内容。
- [x] 9.2 更新 `deploy/docker-compose.yml`：确认 ai-service 透传全部第 5 期变量且默认安全；不修改 Docmost 镜像、MCP 服务/工具与既有变量语义。
- [x] 9.3 更新 `deploy/README.md`：补充第 5 期自动维护说明（默认关闭、启用顺序、自动发布风险与建议先人工审阅、评论软边不实现、测试/验收入口、人工批准 apply 流程）。
- [x] 9.4 更新 `deploy/OPS.md` 并新增 `docs/llm-wiki/auto-maintenance.md` 运行手册：调度机制与立即首轮/扫描/lint/dream、状态机/暂停原因/重试/超时/防抖/队列上限、周期预算与 cycle_report、章节补齐/主题发现指纹、organizer 仅建议与人工批准 apply、自动发布保护/冲突跳过/回滚、健康字段与排障、关闭方式、脱敏与安全边界、未执行项说明；同步 `docs/llm-wiki/roadmap.md` 第 5 期状态与文档索引。

## 10. 单元测试（全部假 LLM/内存 store/固定时间快照）

- [x] 10.1 新增调度/生命周期测试：默认关闭无调度/无新表写入/无 LLM；仅单开关不生效；双开关立即一轮与扫描间隔（假 clock）；lint/dream 到间隔触发/未到跳过且零 LLM；无变更周期 `llm_calls=0`；周期异常隔离；lifespan 退出取消任务无悬挂；schema 初始化失败隔离。
- [x] 10.2 新增账本/水位线/状态机测试：新增/改写/分类/删除入队与重新出现；重复扫描不重复；删除不自动改已发布页；防抖/队列上限/deferred；最大重试；stale 超时回收；四类暂停原因；原子领取并发互斥；恢复后乐观校验不双写；源页只读且草稿隔离。
- [x] 10.3 新增预算/失败恢复/幂等测试：calls/tokens 预算耗尽停止且无超限调用；LLM 成功后下游失败重试不重复调用 LLM；发布成功后重试不重复发布；草稿复用；同 `job_key` 不重复创建活动任务；cycle_report 持久化/脱敏。
- [x] 10.4 新增章节补齐测试：阿拉伯/中文数字章标题匹配与非章节跳过；缺失生成 `source_summary` 草稿；已处理/未变更/相同指纹零 LLM；提示词或内容变更触发；人工编辑/冲突页调用前暂停；校验失败不自动发布。
- [x] 10.5 新增主题发现测试：entity/concept/comparison 发现与草稿；标题/别名/反向对比（A vs B vs B vs A）去重；全量与候选指纹均含提示词 hash 与源内容 hash；同输入成功后零再调用；提示词/来源变化重新处理；非规范/归档源与现有页面/归档主题去重；hash 稳定。
- [x] 10.6 新增 organizer 测试：四类建议生成/指纹去重/只建议不自动应用；未登录/非管理员/未批准拒绝；显式批准后 index_consistency 走快照/回读/回滚，merge/redirect 仅草稿，conflict 不改写，人工冲突跳过；重复 apply 幂等。
- [x] 10.7 新增自动发布测试：关闭仅草稿；全通过才发布（逐项校验失败阻断并记录原因）；写前快照/readback 失败自动回滚；`human_edited`/`human_conflict`/Docmost 漂移跳过与暂停；actor/审计记录；重试不重复发布且不覆盖人工页。
- [x] 10.8 新增健康/API/CLI/脱敏/评论测试：`wiki_auto_maintenance` 字段与 `latest_cycle_report`；既有 `/health`、`/ai/health`、`llm_wiki`、`wiki_query` 键集合兼容；401/403/400/404/409；手动触发关闭无副作用；CLI 命令/退出码；注入密钥/连接串/草稿与引用正文后 health/报告/日志/产物无泄漏；评论开关默认关闭与置位 no-op 标记。
- [x] 10.9 新增配置/文档/范围断言测试：`.env.example`/compose 变量默认关闭安全零值且无真实密钥；README/OPS/runbook 包含调度、状态机、人工批准、预算、关闭、排障、评论边界；确认未修改 Docmost 镜像、MCP 12 工具契约/插件文档、默认查询/问答/SSE/评估行为与既有六表 schema 测试。

## 11. 验收与退出条件

- [x] 11.1 运行 `cd ai-service && .venv/bin/python -m pytest -q` 与 `cd mcp-service && .venv/bin/python -m pytest -q` 并保持全绿，记录命令与通过摘要（不含敏感信息）。
- [x] 11.2 验证默认关闭路径：启动/health/测试断言无调度任务、无新表写入、无 LLM 调用、无 Docmost 页面写入，既有 `/health`、`/ai/health`、`/ai/healthz` 兼容。
- [x] 11.3 生成脱敏验收记录 `artifacts/acceptance/llm-wiki-auto-maintenance.json`：测试命令/结果、场景覆盖证明、默认关闭/预算/幂等/脱敏检查、真实环境未执行项与原因（如缺少授权课程语料/专用发布账号/未启用真实 LLM 与预算则标 `not_executed` 并说明）、`git diff` 范围检查摘要（无 `deploy/.env`/密钥/Docmost 镜像/MCP 契约/默认行为改动）。
- [x] 11.4 确认全部任务完成、代码/文档/验收符合硬约束、变更未归档且无自动发布/写入副作用后，停下等待用户确认是否归档；不自动归档。
