# Docmost LLM Wiki 第 5 期：自动维护运行手册

本文档是第 5 期 `add-llm-wiki-auto-maintenance` 的运行、排障与安全边界说明。自动维护默认关闭，只读使用规范来源页，在 `wiki_*` 表中维护草稿/队列/周期/主题；不会写原始源页，也不会绕过既有审计、发布与回滚门。

## 1. 范围与安全默认

- 生效条件：`LLM_WIKI_ENABLED=true` 且 `LLM_WIKI_AUTO_MAINTENANCE=true`。任一为 `false` 时：
  - 不启动调度器或后台任务；
  - 不初始化/查询自动维护四张表（`wiki_pending_changes`、`wiki_jobs`、`wiki_cycles`、`wiki_topics`）；
  - 不写账本/任务/周期/主题，不调用 LLM，不写入 Docmost；
  - `/ai/healthz.wiki_auto_maintenance` 返回静态 `disabled` 视图，既有 `/health`、`/ai/health`、`llm_wiki`、`wiki_query` 等字段与键集合保持不变。
- 默认关闭的功能开关：`LLM_WIKI_AUTO_PUBLISH=false`、`LLM_WIKI_ORGANIZER_ENABLED=false`、`LLM_WIKI_AUTO_BACKFILL_CHAPTERS=false`、`LLM_WIKI_AUTO_TOPIC_DISCOVERY=false`、`LLM_WIKI_COMMENTS_ENABLED=false`。
- 既有六张 `wiki_*` 表结构与数据不变；新增四表使用独立幂等 `CREATE TABLE/INDEX IF NOT EXISTS` DDL，失败隔离并记录脱敏错误，不阻断服务启动。
- 不修改 Docmost 服务端镜像、MCP 12 工具契约/插件文档、默认查询/问答/SSE/会话/评估行为；不引入向量库、不重写 BM25、不复用远端 plus6 实现或数据。
- 所有测试使用假 LLM、内存 store 与固定时间；周期内 LLM 调用受 `LLM_WIKI_MAX_CALLS`/`LLM_WIKI_MAX_TOKENS` 硬上限约束。健康、API、CLI、日志与周期报告中的错误统一经 `sanitize_error_text` 截断脱敏（<=300 字符），不包含密钥、密码、连接串凭据、草稿正文或引用原文。

## 2. 配置项（均复用既有 `LLM_WIKI_*`，无新增必填项）

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `LLM_WIKI_AUTO_MAINTENANCE` | `false` | 自动维护开关；还需总开关 `LLM_WIKI_ENABLED=true` |
| `LLM_WIKI_AUTO_PUBLISH` | `false` | 自动发布保护开关；只在全部校验通过时发布 |
| `LLM_WIKI_ORGANIZER_ENABLED` | `false` | organizer 建议（只建议不自动应用） |
| `LLM_WIKI_AUTO_BACKFILL_CHAPTERS` | `false` | “第 N 章”来源摘要自动补齐 |
| `LLM_WIKI_AUTO_TOPIC_DISCOVERY` | `false` | entity/concept/comparison 自动主题发现 |
| `LLM_WIKI_COMMENTS_ENABLED` | `false` | 预留评论软边；第 5 期不实现 |
| `LLM_WIKI_SCAN_INTERVAL` | `900` | 启动立即一轮后的扫描间隔（秒）；`<=0` 回退 900 并记录诊断 |
| `LLM_WIKI_DEBOUNCE_SECONDS` | `120` | 源页变更防抖（秒）；`<=0` 视为 0 |
| `LLM_WIKI_LINT_INTERVAL` / `LLM_WIKI_DREAM_INTERVAL` | `86400` | 确定性 lint/dream 间隔（秒）；`<=0` 回退 86400 |
| `LLM_WIKI_JOB_STALE_SECONDS` | `1800` | `applying` 任务超时回收阈值（秒）；`<=0` 回退 1800 |
| `LLM_WIKI_MAX_ATTEMPTS` | `3` | 任务最大尝试次数；`<=0` 回退 3 |
| `LLM_WIKI_MAX_JOBS` | `10` | 单周期最多领取任务数；`<=0` 回退 10 |
| `LLM_WIKI_PROMPT_VERSION` | `llm-wiki-v1` | 提示词版本，参与输入指纹与 `prompt_hash` |
| `LLM_WIKI_MAX_CALLS` / `LLM_WIKI_MAX_TOKENS` | `10` / `60000` | 每周期共享预算；`<=0` 禁止真实 LLM 调用但允许确定性维护 |

## 3. 调度与生命周期

- `WikiAutoMaintenanceScheduler` 仅由 `main.py` lifespan 在 `effective=true` 且自动维护 schema 初始化成功后启动。启动后立即执行一轮 `trigger="startup"`，随后每 `LLM_WIKI_SCAN_INTERVAL` 执行 `trigger="schedule"`；每轮在线程池运行同一 `run_cycle` 路径，使用与手动触发相同的锁、账本、预算、去重与发布保护。
- 周期内单任务/步骤异常被隔离写入脱敏 `report.errors` 与 `last_error`，不终止服务或调度循环；周期本身不自动重试，只按下一计划周期继续。调度器在单轮抛异常时仍继续等待下一轮。
- `stop()`/lifespan 退出时设置停止事件、取消等待/任务并等待退出，不留下悬挂 task；`scheduler_running` 变为 `false`。
- lint/dream 轮转：根据最近 `done` 的 `lint`/`dream` 任务完成时间或首个周期开始时间判断到期；到期创建并执行确定性本地审计任务（零 LLM），未到期跳过。`lint` 统计有未验证引用或未解析链接的页面数；`dream` 统计重复归一化标题页与失败主题数。
- 无变更周期不调用 LLM（`llm.calls=0`、`tokens=0`），仍持久化 `wiki_cycles` 与 `cycle_report`。
- 周期互斥：Memory store 使用进程内锁，Postgres 使用 `pg_try_advisory_lock(hashtext('llm_wiki_auto_maintenance'))`；忙时调度器跳过（`skipped_busy`），手动触发返回 409 `cycle_running`（`CycleRunningError`）。

## 4. 变更账本、水位线与去重队列

- 每轮只读获取规范源快照（复用 `wiki_source_provider`/DB 只读查询、排除 `Wiki 知识库` 子树、目标空间过滤、`classify_page`），比较 `wiki_source_pages` 的 `content_hash`/`category`/既有源列表，检测：
  - `added`：新来源或上次事件为 `removed` 后重新出现；
  - `content_changed`：内容 hash 变化；
  - `category_changed`：规范/归档/待清理/未分类变化；
  - `removed`：既有来源不在当前快照。
- 变化写入 `wiki_pending_changes`：`dedupe_key` 为稳定哈希（workspace/space/source/change_type/content_hash/category），活动状态（`pending/applying/failed/paused`）通过部分唯一索引保证同来源同内容同类型不重复入队；`fingerprint` 包含提示词版本/hash、来源 ID、内容 hash、分类与变化类型；`available_at = now + LLM_WIKI_DEBOUNCE_SECONDS`。
- 快照事务同时更新源页水位线元数据，保留既有 `processed_hash`/`processed_at`；删除来源不物理删除 `wiki_source_pages` 行，也不生成自动删除 Wiki 页动作。删除事件暂停为 `source_removed`；非规范/归档来源事件暂停为 `awaiting_manual_review`。既有 Wiki 页面保持原样等待人工处理。
- 快照只保存 ID/标题/内容 hash/分类元数据，不把源页正文写入账本、健康、日志或周期报告。相同快照重复扫描不产生重复记录。

## 5. 任务状态机、暂停原因、重试与并发

- 变更/任务共用状态：`pending` → `applying` → `done`；可重试失败 → `failed`（下一周期可再次领取）；达到 `LLM_WIKI_MAX_ATTEMPTS` → 保持 `failed` 终止；人工保护/来源移除 → `paused`。`done` 任务保留历史用于输入指纹幂等判断，活动部分唯一索引仅覆盖 `pending/applying/failed/paused`。
- 原子领取：Memory 在锁内筛选并标记；Postgres 使用 `SELECT ... FOR UPDATE SKIP LOCKED` 后 `UPDATE ... RETURNING`。领取更新 `status='applying'`、`attempts+1`、`claimed_at=now`、`claimed_by=owner`、`cycle_id`。
- stale 回收：周期开始把 `status='applying'` 且 `updated_at < now - stale_seconds` 的任务按 `attempts < max_attempts` 回收为 `pending`（`available_at=now`）或置 `failed`；对应账本事件同步更新；计数 `timeouts` 与 `stale_recovered`，可重试计 `retries`。
- 乐观租约：任务更新传入领取时的 `claimed_at`（Postgres `WHERE id=%s AND claimed_at=%s`，Memory 比较），不匹配抛 `StaleJobLeaseError`，旧租约持有者不覆盖新状态，避免回收后双写。
- 暂停原因：`human_conflict`（人工冲突/Docmost 漂移）、`human_edited`（人工编辑保护）、`source_removed`（来源移除/相关规范来源不足）、`awaiting_manual_review`（归档/非规范/待人工审阅）。人工保护页在调用 LLM 前即暂停并记录，不覆盖内容。
- 队列治理：防抖期内不领取；单周期最多领取 `LLM_WIKI_MAX_JOBS` 个任务，其余保留并计 `deferred`；最大尝试次数限制重试；`failed` 任务的重试时间按 `LLM_WIKI_SCAN_INTERVAL` 顺延。

## 6. 周期预算、幂等恢复与 cycle_report

- 每周期创建共享 `GenerationBudget(max_calls, max_tokens)`：调用前检查上限并预占调用次数（失败调用同样计入已尝试调用预算），响应记录 token；耗尽时立即停止新 LLM 调用并回退未执行任务的领取（`attempts` 不增加、任务保持 pending），记录 `llm.exhausted=true`、`deferred` 与 `partial` 状态。`<=0` 预算不发起真实 LLM 调用，但 lint/dream/organizer 等确定性任务仍可运行。
- 幂等恢复顺序：
  1. LLM 成功后立即将解析结果持久化到任务 `result_json`（`generated_payload` 或扫描 `candidates`），再创建/修订草稿；
  2. 草稿创建后立即写入 `draft_page_id`/`draft_slug`/`draft_hash`/`input_fingerprint` 指针与水位线；
  3. 重试先复用任务已持久化结果/指针或既有草稿，不重复调用成功 LLM；
  4. 自动发布前检查已发布 revision/hash，重试不会重复发布成功版本。
- 每周期持久化 `wiki_cycles`（`cycle_id`、`trigger`、`actor`、`status=running/succeeded/partial/failed`、时间、LLM 调用/token、预算上限、是否耗尽、完整 `cycle_report`、脱敏 `error`）。
- `cycle_report` 字段：`cycle_id/trigger/status/started_at/finished_at/flags/source_changes/jobs{claimed,done,failed,paused,deferred,retried,stale_recovered}/pause_reasons/retries/timeouts/deferred/llm{calls,tokens,budget_max_calls,budget_max_tokens,exhausted}/drafts{created,reused,awaiting_review}/topics{discovered,updated,deduped,invalid,drafts_created}/organizer{suggestions,by_type,applied}/auto_publish{enabled,published,skipped,rolled_back,reasons}/lint/dream/comments_soft_edge/errors`。周期级错误使状态 `failed`；仅任务级失败/延迟/预算停止为 `partial`。

## 7. 自动章节补齐

- 开关：`LLM_WIKI_AUTO_BACKFILL_CHAPTERS=true`。
- 标题匹配：`^第\s*(阿拉伯数字或中文数字)\s*章`，允许数字前后空白与标题后缀；如 `第 1 章 Docker 基础`、`第1章`、`第十二章 总结`。仅规范来源且目标空间内页面参与；非章节页、归档/排除页不处理。
- 输入指纹：`prompt_version`、静态模板 `prompt_hash`、`source_page_id`、来源 `content_hash`。判断依据：既有 `source_summary` 草稿（且 `source_page_ids == [source_id]`）、来源 `processed_hash`、`prompt_version` 与 done 任务历史。相同输入且页面已处理跳过并零 LLM；内容/提示词变化或 A→B→A 回流时更新既有草稿（保留原 slug/页面 ID，递增 revision），不重复建页；非章节页不进入候选。
- 人工保护：目标页面 `human_edited` 或 `human_conflict` 时在 LLM 调用前暂停并记录原因；`LLM_WIKI_AUTO_PUBLISH=true` 时同时计 `auto_publish.skipped` 与原因。
- 生成复用既有 `build_generation_messages`/`parse_llm_json`/`finalize_generated_draft`/校验门生成 `source_summary` 草稿；成功后更新草稿、任务指针、来源 `processed_hash` 与账本状态；校验失败保留可审阅草稿/错误而不发布。自动发布关闭时只留下待审阅草稿并计 `awaiting_review`。

## 8. 自动主题发现

- 开关：`LLM_WIKI_AUTO_TOPIC_DISCOVERY=true`。
- 规范化与去重：NFKC + casefold + 空白/标点规范化；类型仅允许 `entity`/`concept`/`comparison`。对比按 `vs/vs./versus/对比` 拆分两侧排序生成规范 `topic_key`（如 `comparison:docker|kubernetes`），确保 `A vs B` 与 `B vs A` 同键；候选标题/别名与既有 `wiki_pages`（草稿/已发布/归档）、`wiki_topics`（含归档主题跳过）与同批候选去重。重复计数写入 `report.topics.deduped`。
- 扫描门控：全量规范来源集合指纹（`prompt_version`、扫描模板 `prompt_hash`、排序的 `{page_id, content_hash}`）决定是否调用扫描 LLM；相同输入成功后零调用。扫描结果持久化在任务 `result_json.candidates`，再按候选转为 `topic_draft` 任务；候选必须引用至少 2 个当前规范来源，非法类型/非规范/归档来源计 `invalid` 且不建主题/草稿。归档主题再次出现时跳过。若规范内容回退导致既有主题指纹过期，扫描任务复用已持久化候选而不重复调用扫描 LLM。
- 草稿指纹：`prompt_version`、草稿模板 `prompt_hash`、`topic_type`、`topic_key`、相关规范来源内容指纹。相同输入成功跳过；提示词/来源变化更新既有主题与草稿（保留 slug/页面 ID）不重复建题；扫描/生成均受周期预算限制。
- `wiki_topics` 状态：`discovered`/`draft`/`published`/`archived`/`failed`，保存指纹、提示词版本/hash、来源指纹、关联 slug 与脱敏错误；失败任务更新主题为 `failed` 并记录脱敏错误；自动发布成功后更新为 `published`。非规范/归档来源不产生主题记录或调用。

## 9. organizer 建议与受控 apply

- 开关：`LLM_WIKI_ORGANIZER_ENABLED=true`；确定性本地分析，零 LLM。
- 建议类型：`merge`（重复归一化标题）、`redirect`（已发布与其他重复页）、`conflict`（人工冲突/编辑/冲突组）、`index_consistency`（重复已发布 slug 或发布元数据不完整）。建议只包含摘要、目标 ID/slug/revision/状态/哈希等元数据，无正文；使用稳定 `suggestion_id` 与指纹去重；保存在 `wiki_jobs`（`job_type='organizer'`, `status='done'`, `result_json.suggestions`）并投影到周期报告。
- organizer **绝不自动应用**任何建议，不自动写草稿、页面或索引，不调用 LLM；重复周期同状态指纹不重复生成。
- 受控 apply：
  - 入口：管理员 `POST /ai/wiki/auto-maintenance/organizer/suggestions/{suggestion_id}/apply`，请求体必须 `{"approved": true}`；否则 400。CLI `auto-apply-suggestion --id <ID> --approve --actor <NAME>`；缺少 `--approve` 退出码 2。未找到 404；建议目标已变化（revision/status/人工标记/发布元数据等）409；未登录 401、非管理员 403。
  - `index_consistency`：仅走既有确定性索引重建（`WikiService.rebuild_index` → `WikiPublisher.rebuild_index`），保留根页快照、回读签名校验与失败恢复；若已发布页面存在 `human_edited`/`human_conflict` 则跳过并记录 `status="skipped"`/`human_conflict|human_edited`，不写根页。
  - `merge`/`redirect`：仅复制目标页面元数据/引用/链接生成新草稿并执行既有 `audit_draft`，**不自动发布**；审计失败记录错误码并抛出校验错误；审计通过记录目标草稿 ID。
  - `conflict`：仅记录确认（`acknowledged`），不改写页面内容。
  - 重复 apply 幂等：`applied`/`acknowledged`/`skipped` 状态再次调用返回 `already_applied=true`，不重复写入；状态/操作者/时间记录在建议条目及 `wiki_jobs.result_json`。

## 10. 自动发布保护

- 开关：`LLM_WIKI_AUTO_PUBLISH=true`。关闭时草稿只保留为 draft 并计 `awaiting_review`，不写 Docmost 页面，不进入索引。
- 开启时，草稿必须同时满足：
  1. 页面无 `human_edited`/`human_conflict` 标记；
  2. 草稿来源/指纹与任务一致：任务记录 `input_fingerprint`、`draft_hash` 与当前草稿匹配；章节任务来源为当前规范来源、页面类型 `source_summary`、`source_page_ids == [source_page_id]`、提示词版本一致；主题任务主题指纹一致、页面类型/ slug 与主题一致、来源集合与主题指纹匹配；
  3. 确定性审计 `audit_draft` 全通过（六类页面规则、逐字引用、密钥扫描、来源数量、链接解析、对比维度/摘要约束等）；任何失败跳过并记录 `auto_publish.reasons.validation_failed` 与 `publish_error_codes`，保留草稿供人工处理；
  4. 通过既有 `approve_draft(actor="auto-maintenance")`（绑定当前内容哈希）与 `WikiPublisher.publish([page_id], actor="auto-maintenance")`。
- 发布链保留写前完整快照、批次逆序恢复、回读内容/标题签名校验、失败自动回滚、`wiki_revisions` 记录与 Docmost 人工编辑漂移检测。检测到人工修改时标记 `human_conflict`/`human_edited`、暂停任务、跳过自动发布且不覆盖页面。
- 幂等：发布成功立即写入 revision/docmost id/hash/主题状态；重试先检查已发布哈希/状态直接复用，不重复发布成功版本；发布失败回滚后按重试与预算策略处理。
- 周期报告与健康统计 `auto_publish{published,skipped,rolled_back,reasons}`。发布/索引重建成功后自动刷新 Wiki 查询索引（非 `off` 模式）。

## 11. 健康字段与口径

`/ai/healthz` 新增顶层 `wiki_auto_maintenance`（既有字段保持兼容）：

```json
{
  "configured": false,
  "enabled": false,
  "effective": false,
  "scheduler_running": false,
  "status": "disabled",
  "schema_ready": false,
  "current_cycle": null,
  "latest_cycle_report": null,
  "queue": {"pending": 0, "applying": 0, "failed": 0, "paused": 0, "done": 0, "paused_reasons": {}},
  "retries": 0,
  "timeouts": 0,
  "deferred": 0,
  "llm": {"calls": 0, "tokens": 0, "budget_max_calls": 10, "budget_max_tokens": 60000, "budget_exhausted": false},
  "auto_publish": {"enabled": false, "published": 0, "skipped": 0, "rolled_back": 0},
  "comments_soft_edge": "not_implemented",
  "last_error": ""
}
```

- 禁用时静态返回，不查询新表。启用时返回真实 `scheduler_running`、`schema_ready`、当前/最近周期摘要、最近 `cycle_report`、队列按状态与暂停原因聚合、最近周期的重试/超时/延迟与 LLM/自动发布统计。口径为“队列/暂停原因取累计，retries/timeouts/deferred/LLM/auto_publish 取最近周期（`latest_cycle_report`）”，文档按此口径记录。
- `current_cycle` 在运行中显示当前周期；否则显示最近周期摘要（`cycle_id/trigger/started_at/status`）。`latest_cycle_report` 为完整结构化报告，不含正文/引用原文/密钥。
- 健康查询失败捕获异常、记录脱敏错误，不影响其他分节；`last_error` 经 `sanitize_error_text` 截断 <=300 字符；`comments_soft_edge` 固定 `not_implemented`。

## 12. 管理 API、CLI 与常用操作

管理路由均需登录管理员（未登录 401、非管理员 403），响应与错误脱敏：

| 方法与路径 | 用途 |
| --- | --- |
| `GET /ai/wiki/auto-maintenance/status` | 即时状态、最近报告摘要、待处理变化与建议计数 |
| `GET /ai/wiki/auto-maintenance/cycles?limit=N` | 最近周期记录列表（不含正文） |
| `GET /ai/wiki/auto-maintenance/queue?status=...` | 队列/账本/任务聚合与脱敏错误 |
| `GET /ai/wiki/auto-maintenance/topics?limit=N` | 主题元数据（标题/类型/状态/指纹/slug/别名） |
| `GET /ai/wiki/auto-maintenance/organizer/suggestions` | organizer 建议列表 |
| `POST /ai/wiki/auto-maintenance/run` | 手动触发一轮（与调度同账本/预算/发布保护；未生效 409 `auto_maintenance_disabled` 且零写入；忙 409 `cycle_running`） |
| `POST /ai/wiki/auto-maintenance/organizer/suggestions/{id}/apply` | 请求体必须 `{"approved": true}`；缺省/false 400，未找到 404，过期冲突 409 |

CLI 子命令（容器内 `python -m app.wiki.cli`）：

```bash
python -m app.wiki.cli auto-status
python -m app.wiki.cli auto-run --actor admin@example.com
python -m app.wiki.cli auto-cycles --limit 20
python -m app.wiki.cli auto-queue --status paused
python -m app.wiki.cli auto-topics --limit 100
python -m app.wiki.cli auto-organizer-suggestions
python -m app.wiki.cli auto-apply-suggestion --id <SUGGESTION_ID> --approve --actor admin@example.com
```

- `auto-run` 在未生效时打印错误并返回退出码 2，不写库/不调用 LLM；成功返回 0；部分失败/忙返回 2；失败返回 1。
- `auto-apply-suggestion` 缺少 `--approve` 返回 2；未找到/过期返回非 0；错误消息均脱敏。
- 命令不打印密钥、连接串、源页/草稿/引用正文或 `.env` 内容。

## 13. 启用、关闭与回退步骤

```bash
cd deploy
# 建议先完成第 2-4 期私有空间验证。自动维护启用顺序：
# 1) .env 设置 LLM_WIKI_ENABLED=true、LLM_WIKI_AUTO_MAINTENANCE=true；
#    保持 LLM_WIKI_AUTO_PUBLISH=false，先只产草稿供人工审阅。
# 2) 重建 ai-service
docker compose --env-file .env -f docker-compose.yml up -d ai-service
# 3) 检查健康（scheduler_running/status/schema_ready/latest_cycle_report）
curl -fsS http://127.0.0.1:3020/ai/healthz | python3 -m json.tool | grep -A20 wiki_auto_maintenance
# 4) 按需启用 LLM_WIKI_AUTO_BACKFILL_CHAPTERS / TOPIC_DISCOVERY / ORGANIZER_ENABLED；
#    自动发布须在充分人工审阅与校验门验证后再评估开启。
```

- 关闭：将 `LLM_WIKI_AUTO_MAINTENANCE=false`（或 `LLM_WIKI_ENABLED=false`）并重建 `ai-service`；lifespan 退出取消调度任务，新表不删除、仅保留历史，既有查询/问答/发布链不受影响。
- 若 schema 初始化失败，自动维护不启动但服务继续可用；修复数据库后重启即可；错误已隔离在 `wiki_auto_maintenance.last_error`。
- 数据回退：自动维护只新增四张 `wiki_*` 表；已发布 Wiki 页面仍按既有 `rollback`/`wiki_revisions` 流程处理，源页始终只读。

## 14. 排障

- `status=disabled`：确认 `LLM_WIKI_ENABLED=true` 且 `LLM_WIKI_AUTO_MAINTENANCE=true`，然后重建/重启 ai-service。
- `status=error` / `schema_ready=false`：检查数据库连接/凭据与 `last_error`（已脱敏）；确认 `wiki_*` 表创建权限；修复后重启。schema 失败不会阻断既有 `/health`、`/ai/health`。
- `scheduler_running=false`（effective=true）：查看启动日志是否 schema 失败；确认未在测试/嵌入场景传入 `start_auto_maintenance_scheduler=False`。
- 队列 `failed`/`paused`：调用 `/ai/wiki/auto-maintenance/queue?status=failed|paused` 或 CLI `auto-queue` 查看脱敏 `last_error`。`human_conflict`/`human_edited` 需人工核对 Docmost 页面并按既有审阅/修订/回滚流程处理；`source_removed` 确认源页是否移除/归档；`awaiting_manual_review` 核对规范页决定文件分类。
- 预算耗尽：健康 `llm.budget_exhausted=true` 且 `deferred>0`；任务保持待办，下轮或调整 `LLM_WIKI_MAX_CALLS`/`LLM_WIKI_MAX_TOKENS` 后重启。配置为 `<=0` 时仅执行确定性维护（lint/dream/organizer）。
- 自动发布被跳过：查看最近 `cycle_report.auto_publish.skipped`/`reasons`（`validation_failed`/`human_edited`/`human_conflict`/`publish_failed`/`auto_publish_disabled`）；校验失败保留草稿供人工审阅；`publish_failed` 时检查 rollback 与 `wiki_revisions` 失败记录；冲突页不覆盖人工内容。
- 主题未发现/重复：确认 `LLM_WIKI_AUTO_TOPIC_DISCOVERY=true`、`wiki_topics` 指纹与别名；扫描输入未变化会零调用；查看 `report.topics` 的 `discovered/updated/deduped/invalid` 计数。
- 建议无法 apply：确认管理员权限、`approved: true`/`--approve`、建议仍为 open 且目标未变化；目标变化会返回 409/非 0，需重新运行 organizer 生成新建议；`index_consistency` 遇人工保护页会返回 `skipped` 而非改写。
- 评论相关：`LLM_WIKI_COMMENTS_ENABLED` 仅为后续预留，第 5 期不产生任何评论写入/同步/LLM 调用；健康与报告固定 `comments_soft_edge="not_implemented"`。

## 15. 测试、验收与未执行项

- 单测全部使用假 LLM、内存 store、固定时间与测试 writer，无真实外部调用：
  - `ai-service/tests/test_wiki_auto_maintenance.py` 覆盖默认关闭/单开关不生效、schema 幂等与失败隔离、源账本/防抖/分类/删除/重加去重、章节补齐（含 A→B→A、提示词变化、人工保护）、主题发现（entity/concept/comparison、别名/反向对比/归档去重、非法候选、失败状态、自动发布）、organizer 四类建议与人工批准 apply（含 stale、人工保护跳过、幂等）、预算 call/token 耗尽与零预算、重试/stale/乐观租约/并发领取、调度器立即轮/扫描间隔/异常隔离/干净取消/lifespan、自动发布关闭/校验失败/漂移冲突/回滚重试不重复 LLM 或发布、健康/API/CLI/脱敏/评论 no-op、默认关闭无新表访问。
  - 全量回归命令：`cd ai-service && .venv/bin/python -m pytest -q` 与 `cd mcp-service && .venv/bin/python -m pytest -q`。
- 验收记录：`artifacts/acceptance/llm-wiki-auto-maintenance.json`（脱敏，无密钥/凭据/正文），包含测试命令与结果摘要、场景覆盖、默认关闭/预算/幂等/脱敏检查、真实环境未执行项与原因、范围检查摘要。
- 当前环境未执行的真实环境场景（记录为 `not_executed`，不伪造结果）：使用真实 LLM 的自动维护周期（项目测试/验收规定单测使用假 LLM 且本地未授权开启真实预算）、真实 Docmost 私有空间自动发布/回滚演练（缺少专用发布账号与私测空间配置）、真实课程语料章节补齐/主题发现（本地仅有有限 smoke 页且无授权课程语料）。
