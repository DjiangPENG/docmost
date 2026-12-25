# Design: add-llm-wiki-auto-maintenance

## 1. 背景与约束

第 1–4 期已经落地：只读链接图与审计、`wiki_*` 六表草稿/发布/回滚、四种查询模式与独立 Wiki BM25 索引、离线评估与 fixture。现有 `Settings` 已预留全部第 5 期开关（均默认关闭），`deploy/.env.example` 与 `deploy/docker-compose.yml` 已透传，但尚无自动维护执行逻辑。

本设计只覆盖第 5 期，遵守以下边界：

- 不修改 Docmost 服务端镜像、MCP 12 工具契约/插件说明、默认查询模式、`/ai/chat`/SSE/会话契约与第 4 期评估默认行为。
- 不写原始源页、不绕过发布门写已发布 Wiki 页面；自动维护只读提取规范源页，写入范围限定为 `wiki_*` 草稿/状态，以及条件满足时经既有发布器写入 `Wiki 知识库` 子树。
- 不引入向量库、不重写 BM25、不复用远端 plus6 的代码/数据/实现。
- 不引入新必填环境变量；完整复用 `config.py` 现有 `llm_wiki_*` 字段与安全默认值。
- 所有单元测试使用假 LLM、内存 store、固定时间与固定快照；健康、日志、周期报告、验收记录均脱敏。
- 所有自动开关默认关闭；自动维护关闭时不启动调度任务、不确保/写入新表、不产生 LLM 调用或页面写入。

## 2. 总体架构

新增模块 `ai-service/app/wiki/auto_maintenance.py`，内部拆分为可独立测试的组件（同一模块或同包内小文件均可，避免过度抽象）：

1. **`AutoMaintenanceConfig` 视图**：从 `Settings` 读取现有配置并计算生效状态 `effective = llm_wiki_enabled and llm_wiki_auto_maintenance`，不新增配置项。
2. **`WikiAutoMaintenanceService`**：周期编排器。职责：获取周期锁、恢复 stale 任务、只读快照与变更检测、入队、按预算领取并处理任务、章节补齐、主题发现、organizer 建议、自动发布保护、生成 `cycle_report`、持久化 `wiki_cycles`。
3. **`WikiAutoMaintenanceScheduler`**：asyncio 调度循环。仅在 `effective=true` 时由 `main.py` lifespan 启动；启动后立即执行一轮（`trigger=startup`），之后按 `llm_wiki_scan_interval` 等待并执行（`trigger=schedule`）；通过可注入的 clock/sleep/stop 事件实现确定性测试与干净取消。
4. **`WikiAutoMaintenanceManager`**：仅当总开关开启时初始化 store/service/scheduler，供 `/ai/healthz`、管理路由与 CLI 共用；关闭时 health 返回静态 disabled 视图，不触达新表。
5. **持久化层扩展**：`schema.py` 追加四表 DDL；`store.py` 内存与 PostgreSQL 实现同构方法（账本 upsert、任务原子领取、状态更新、stale 回收、周期/主题/建议读写、周期互斥锁）。现有六表不修改 DDL/语义。
6. **服务复用**：章节补齐与主题草稿生成复用 `WikiService`/`generator.py` 的提示词构建、JSON schema、解析、`finalize_generated_draft`、`validate_draft`、`GenerationBudget`；自动发布复用 `audit_draft`、审批哈希绑定与 `WikiPublisher.publish`；organizer 索引 apply 复用既有确定性索引构建/发布/回滚路径。

数据流：

```text
lifespan (effective=true)
  -> ensure new tables (idempotent)
  -> create scheduler -> immediate cycle -> wait scan_interval -> cycle ...
                                   |
cycle_run (cycle lock)
  1. stale recovery
  2. read-only canonical source snapshot vs wiki_source_pages watermark
  3. ledger changes -> wiki_pending_changes (dedupe/debounce)
  4. enqueue jobs:
       chapter backfill (flag)
       topic discovery scan + candidate drafts (flag)
       pending source changes -> summaries
       deterministic organizer suggestions (flag)
       lint/dream deterministic audits (interval due)
  5. claim <= max_jobs sequentially under shared GenerationBudget
  6. persist LLM result/draft before publish; auto publish only if gated
  7. persist wiki_cycles + cycle_report; release lock
```

## 3. 持久化表设计（新增四表）

所有表由 `ensure_schema` 以 `CREATE TABLE IF NOT EXISTS` / `CREATE INDEX IF NOT EXISTS` 幂等创建。仅当自动维护实际初始化（`effective=true` 的启动或管理员显式 schema/CLI 命令）时创建；关闭状态不改动数据库。字段采用与现有 `wiki_*` 表一致的类型习惯（`TEXT`/`BIGINT`/`TIMESTAMPTZ`/`JSONB`/`BOOLEAN`/`INTEGER`），时间统一 UTC；内存 store 使用同名字段 dataclass 与等效行为。

### 3.1 `wiki_pending_changes`

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `id` | BIGSERIAL PK | 内部 ID |
| `workspace_id` / `space_id` | TEXT NOT NULL DEFAULT '' | 作用域 |
| `source_page_id` | TEXT NOT NULL | 源页 ID |
| `change_type` | TEXT NOT NULL | `added` / `content_changed` / `category_changed` / `removed` |
| `source_title` | TEXT NOT NULL DEFAULT '' | 元数据标题，仅用于定位，不作为正文 |
| `source_category` | TEXT NOT NULL DEFAULT '' | 变化后/删除前分类 |
| `content_hash` | TEXT NOT NULL DEFAULT '' | 当前或删除前内容指纹 |
| `fingerprint` | TEXT NOT NULL DEFAULT '' | 来源输入指纹（供任务复用） |
| `dedupe_key` | TEXT NOT NULL | 稳定幂等键 |
| `status` | TEXT NOT NULL DEFAULT 'pending' | `pending/applying/done/failed/paused` |
| `pause_reason` | TEXT NOT NULL DEFAULT '' | 暂停原因 |
| `attempts` | INTEGER NOT NULL DEFAULT 0 | 尝试次数 |
| `available_at` | TIMESTAMPTZ NOT NULL | 防抖后可领取时间 |
| `claimed_at` / `claimed_by` / `updated_at` / `created_at` | TIMESTAMPTZ | 租约与审计时间 |
| `last_error` | TEXT NOT NULL DEFAULT '' | 脱敏截断错误（<=300 字符） |

约束与索引：

- `dedupe_key = sha256("pending|" + workspace_id + "|" + space_id + "|" + source_page_id + "|" + change_type + "|" + content_hash + "|" + source_category)`。
- 部分唯一索引：`UNIQUE (dedupe_key) WHERE status IN ('pending','applying','failed','paused')`，保证活动事件不重复；`done` 保留历史，使内容 A→B→A 回流时可以因 `processed_hash` 不匹配而重新处理。
- 查询索引：`(status, available_at)`、`(source_page_id, created_at)`、`(workspace_id, space_id, status)`。

### 3.2 `wiki_jobs`

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `id` | BIGSERIAL PK | 内部 ID |
| `job_key` | TEXT NOT NULL | 稳定任务键（类型+目标+输入指纹） |
| `job_type` | TEXT NOT NULL | `source_summary` / `chapter_summary` / `topic_discovery_scan` / `topic_draft` / `organizer` / `lint` / `dream` / `organizer_apply` |
| `status` | TEXT NOT NULL DEFAULT 'pending' | `pending/applying/done/failed/paused` |
| `pause_reason` | TEXT NOT NULL DEFAULT '' | 见 6.2 |
| `cycle_id` | TEXT NOT NULL DEFAULT '' | 最近一次处理的周期 |
| `pending_change_id` | BIGINT NULL | 关联账本行（可空） |
| `source_page_id` | TEXT NULL | 单源任务来源 ID；多源/扫描任务为空 |
| `input_fingerprint` | TEXT NOT NULL DEFAULT '' | 输入指纹 |
| `prompt_version` / `prompt_hash` | TEXT NOT NULL DEFAULT '' | 提示词版本与静态提示词哈希 |
| `attempts` | INTEGER NOT NULL DEFAULT 0 | 已尝试次数 |
| `available_at` | TIMESTAMPTZ NOT NULL | 防抖/延后时间 |
| `claimed_at` / `claimed_by` | TIMESTAMPTZ / TEXT | 租约信息 |
| `result_json` | JSONB NOT NULL DEFAULT '{}' | 仅内部恢复用：解析结果/草稿 slug/发布 revision/建议摘要；不进健康/日志 |
| `last_error` | TEXT NOT NULL DEFAULT '' | 脱敏截断错误 |
| `created_at` / `updated_at` / `finished_at` | TIMESTAMPTZ | 时间戳 |

约束与索引：

- `job_key = sha256(job_type + "|" + target_key + "|" + input_fingerprint)`。
- 活动部分唯一索引：`UNIQUE (job_key) WHERE status IN ('pending','applying','failed','paused')`；`done` 任务允许保留，用于“同一输入成功后不再调用 LLM”的幂等判断。
- 查询索引：`(status, available_at)`、`(job_type, status, updated_at)`、`(input_fingerprint)`、`(pending_change_id)`。
- `result_json` 绝不复制到健康/日志/验收；成功生成草稿并写入 `wiki_*` 后只保留 `draft_slug`、`draft_hash`、`published_revision`、`published_docmost_id` 等恢复指针，不保留长正文。若在 LLM 返回后、草稿落库前崩溃，允许在 `result_json` 暂存结构化生成 payload，草稿事务提交后立即替换为指针。

### 3.3 `wiki_cycles`

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `id` | BIGSERIAL PK | 内部 ID |
| `cycle_id` | TEXT NOT NULL UNIQUE | UUID/时间戳可追踪 ID |
| `trigger` | TEXT NOT NULL | `startup` / `schedule` / `manual` / `cli` |
| `actor` | TEXT NOT NULL DEFAULT '' | 手动触发/CLI 操作者；自动为空或 `auto-maintenance` |
| `status` | TEXT NOT NULL DEFAULT 'running' | `running/succeeded/partial/failed/cancelled` |
| `started_at` / `finished_at` | TIMESTAMPTZ | 时间 |
| `llm_calls` / `llm_tokens` | INTEGER NOT NULL DEFAULT 0 | 实际使用 |
| `budget_max_calls` / `budget_max_tokens` | INTEGER NOT NULL DEFAULT 0 | 预算上限快照 |
| `budget_exhausted` | BOOLEAN NOT NULL DEFAULT FALSE | 是否耗尽 |
| `report` | JSONB NOT NULL DEFAULT '{}' | 结构化 `cycle_report`（脱敏） |
| `error` | TEXT NOT NULL DEFAULT '' | 周期级脱敏错误 |

索引：`(started_at DESC)`、`(status, started_at)`。周期锁通过 store 的 `acquire_cycle_lock` 实现（见 8.1），不依赖额外表。

### 3.4 `wiki_topics`

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `id` | BIGSERIAL PK | 内部 ID |
| `topic_key` | TEXT NOT NULL UNIQUE | 类型+规范化键，含对比规范键 |
| `topic_type` | TEXT NOT NULL | `entity` / `concept` / `comparison` |
| `title` | TEXT NOT NULL | 展示标题 |
| `normalized_title` | TEXT NOT NULL | 规范化标题 |
| `aliases` | JSONB NOT NULL DEFAULT '[]' | 规范化别名列表（去重排序） |
| `status` | TEXT NOT NULL DEFAULT 'discovered' | `discovered/draft/published/archived/failed` |
| `input_fingerprint` | TEXT NOT NULL DEFAULT '' | 最近一次处理指纹 |
| `prompt_version` / `prompt_hash` | TEXT NOT NULL DEFAULT '' | 提示词信息 |
| `source_fingerprints` | JSONB NOT NULL DEFAULT '[]' | 相关源页 `page_id`/`content_hash` 列表（仅元数据） |
| `wiki_page_slug` | TEXT NOT NULL DEFAULT '' | 关联草稿/页面 slug |
| `last_error` | TEXT NOT NULL DEFAULT '' | 脱敏错误 |
| `created_at` / `updated_at` | TIMESTAMPTZ | 时间 |

索引：`(topic_type, normalized_title)`、`(normalized_title)`、`(status)`。别名去重使用独立查询或由 store 在 `wiki_topics` 别名集合上归一化匹配（内存同等实现）。

## 4. 源页快照、水位线与变更检测

### 4.1 只读快照

每轮通过现有 `wiki_source_provider`/`fetch_source_pages_from_db` 只读获取当前源页，应用与既有 Wiki 一致的过滤：仅目标空间，`exclude_wiki_subtree` 排除 `Wiki 知识库` 根及后代；使用现有 `classify_page` 得到分类。快照项只保留 `page_id`、`title`、`space_id`、`content_hash`（沿用现有 `content_fingerprint`）、`category` 与必要元数据，不修改源页，不把正文写入账本或报告。

### 4.2 与 `wiki_source_pages` 水位线衔接

现有 `wiki_source_pages` 字段 `content_hash`、`processed_hash`、`synced_at`、`category`、`title` 继续作为水位线；不新增列。每轮比较规则（按 `(workspace_id, space_id, source_page_id)`）：

1. **快照中存在、台账无记录** → 事件 `added`。
2. **快照中存在、台账有记录**：
   - 当前 `content_hash != 台账 content_hash` → `content_changed`；
   - 否则若 `category` 变化 → `category_changed`；
   - 若上一条账本事件为 `removed`（重新出现）→ 生成 `added`（使用当前 hash），即使 hash 与台账旧值相同；
   - 否则无事件。
3. **快照中不存在、台账存在记录**：
   - 若该来源最近一条账本事件不是 `removed` → 生成 `removed`（hash 用台账最后 `content_hash`）；
   - 否则无事件（避免每轮重复记录删除）。
4. **分类变化到非规范/归档/排除**：记 `category_changed`；不自动处理生成摘要，账本任务进入 `paused`，原因 `awaiting_manual_review` 或 `source_removed`（按分类语义）；不删除、不改写已发布 Wiki 页面。
5. **分类从非规范恢复规范**：按 `category_changed` 入队，若内容未变可按现有指纹判断仅审阅/草稿更新。

快照比较与账本写入在同一个 store 事务 `apply_source_snapshot(...)` 中完成：upsert/更新 `wiki_source_pages` 的元数据与 `synced_at`（保留 `processed_hash`/`processed_at`）、写入新账本事件、按配置计算 `available_at = now + llm_wiki_debounce_seconds`。任一步失败整体回滚，下一轮可重试，不丢事件。删除来源不物理删除 `wiki_source_pages` 行，保留 tombstone 水位线。

### 4.3 水位线推进

- 源页台账水位线在 `apply_source_snapshot` 成功提交时推进（`synced_at`/`content_hash`/`category`）。
- “处理完成”水位线沿用 `mark_sources_processed(page_ids, now)`：只有当章节/摘要草稿事务成功提交（草稿写入 `wiki_pages/...`）后，才把对应来源的 `processed_hash` 推进到已处理内容的 `content_hash`。
- 提示词版本或静态提示词 hash 变化时，即使 `processed_hash == content_hash`，输入指纹变化也会产生新任务（见 5.1/7/8）；旧草稿仅在通过保护门时被修订，不重复创建。
- 删除/归档事件不推进为“内容已处理”，也不触发删除动作；对应任务暂停并等待人工决定。

## 5. 去重、输入指纹与任务状态机

### 5.1 输入指纹

统一使用规范化 JSON 的 SHA-256（键排序、UTF-8、无多余空白）：

- **静态提示词 hash** `prompt_hash`：对生成模式使用的静态提示词（系统提示、规则摘要、JSON schema、模式模板、`prompt_version`）求哈希，**不含**源页正文。与 `prompt_version` 一起写入任务/主题。
- **章节摘要指纹**：`sha256({prompt_version, prompt_hash, task:"chapter_summary", source_page_id, source_content_hash})`。
- **主题发现扫描指纹**：`sha256({prompt_version, prompt_hash, task:"topic_discovery_scan", sources:[{page_id, content_hash} 按 page_id 排序]})`，覆盖全部规范来源集合与内容。
- **主题候选草稿指纹**：`sha256({prompt_version, prompt_hash, task:"topic_draft", topic_type, topic_key, sources:[{page_id, content_hash} 按 page_id 排序]})`，相关源页集合来自候选解析结果且只含规范来源。
- **组织建议指纹**：`sha256({suggestion_type, target_keys 排序, evidence_input_hashes 排序})`，用于建议去重。
- 主题标题/别名的规范化键：NFKC + `casefold` + 去首尾空白/标点 + 合并连续空白；对比主题按分隔符 ` vs `、` vs. `、` versus `（大小写不敏感）或中文 `对比`（前后允许空白）拆成两侧，分别规范化后按字典序排序，`comparison:<min>|<max>` 作为 `topic_key`；因此 `A vs B` 与 `B vs A` 得到同一键。

### 5.2 幂等与去重

- 活动账本/任务通过上述部分唯一索引在数据库层防重；store upsert 使用 `ON CONFLICT ... DO UPDATE` 或事务内查重（内存 store 用锁），保证并发/重复周期不生成重复活动记录。
- 任务成功（`done`）后，若同一 `job_key`（含 `input_fingerprint`）再次出现且输入未变，直接复用/跳过，**零 LLM 调用**；只有提示词版本/hash 或相关源内容指纹变化才会产生新指纹。
- 主题记录以 `topic_key` 唯一，同时对照现有 `wiki_pages`（规范化标题/slug）、`wiki_topics`（标题、别名、`topic_key`）与活动任务去重；归档页面/主题也参与去重（保持归档一致性，不自动复活），重复候选只计入报告 `deduped` 与原因，不入库新主题、不调用 LLM。
- 草稿 slug 对自动维护确定性派生（如 `source-summary-<page_id>-<fingerprint 前 12 位>` / `topic-<topic_key 哈希前 12 位>`），配合“草稿事务内同时更新 job/ledger”防止重试产生重复草稿。

### 5.3 状态机

任务/账本共用状态：`pending`、`applying`、`done`、`failed`、`paused`。

```text
pending --claim--> applying --success--> done
pending --debounce/cap--> pending（保持不变，报告 deferred）
applying --retryable error & attempts < max--> failed --next cycle eligible--> pending
failed --attempts >= max--> failed（保留，等待人工/下一版本）
applying --stale timeout--> failed（timeouts+1；attempts<max 时下轮可重试）
any active --human_edited/human_conflict/source_removed/awaiting_manual_review--> paused
paused --admin/manual or input changed--> pending（仅允许非人工冲突类自动重试，人工类需人工处理）
```

- `claim_jobs(limit, now, owner)` 在单事务中原子领取：筛选 `status IN ('pending','failed')`、`available_at <= now`、`attempts < max_attempts` 且 `failed` 仅当上次失败可重试；PostgreSQL 使用 `SELECT ... FOR UPDATE SKIP LOCKED` 或 `UPDATE ... WHERE id IN (...) RETURNING *`；更新 `status='applying'`、`attempts=attempts+1`、`claimed_at=now`、`claimed_by=owner`、`updated_at=now` 后提交。内存 store 在同一把锁内完成。领取后立即提交事务，LLM/写入在事务外进行。
- **stale 回收**：周期开始先查询 `status='applying' AND updated_at < now - llm_wiki_job_stale_seconds` 的任务，按 `attempts < max_attempts` 回到 `pending`（`available_at=now`，`pause_reason=''`，`last_error` 记脱敏超时）或达到上限则置 `failed`；写入周期报告 `timeouts/stale_recovered`，并清理对应账本状态。租约归属 `claimed_by` 不影响回收（单机/多实例统一按租约超时）。
- **重试**：仅可重试错误（网络/限流/LLM JSON 解析失败/可恢复存储错误）自动重试；校验失败、人工保护、来源删除进入 `paused` 或 `failed`（不无限循环）。达到 `llm_wiki_max_attempts` 后不再自动领取，保留错误供管理与健康查看。
- **暂停原因**：`human_conflict`、`human_edited`、`source_removed`、`awaiting_manual_review`。暂停任务计入队列 `paused` 与 `paused_reasons`；人工处理后可经 CLI/管理动作显式重置（仅针对非冲突类或人工确认后）。

## 6. 调度器与周期编排

### 6.1 lifespan 与调度循环

- `create_app` 在 lifespan 启动阶段：先确保现有 schema（既有行为），再计算 `effective`。仅当 `effective=true` 且 schema 初始化成功时才 `ensure_auto_maintenance_schema()` 并启动 `WikiAutoMaintenanceScheduler`；否则不创建后台任务、不写新表。
- 调度循环伪代码（`stop_event`、可注入 `clock`、`sleep_fn`）：

```text
running = True
if stop_event not set:
    await service.run_cycle(trigger="startup", actor="auto-maintenance")
while not stop_event:
    wait = max(0, scan_interval - elapsed_since(last_cycle))
    await stoppable_wait(stop_event, wait)
    if stop_event: break
    await service.run_cycle(trigger="schedule", actor="auto-maintenance")
on CancelledError: set running=False; re-raise
finally: running=False
```

- 测试通过注入假 clock/立即返回的 wait/手动 run_once 验证“启用后立即一轮”和“900 秒扫描”与取消；实际实现使用 `asyncio.wait_for(stop_event.wait(), timeout=...)` 或等效可取消等待，确保 lifespan 退出时 `task.cancel(); await task` 干净结束。
- 周期异常在循环内捕获，写 `wiki_cycles.status='failed'`（若可）与 `last_error`（脱敏），不中断循环、不阻塞服务；初始化失败时调度器不启动，健康显示错误。连续失败保留可重试语义，周期本身无状态机重试，只按下一计划周期继续。
- `scan_interval <= 0` 或 `max_calls/max_tokens <= 0` 按安全策略处理：间隔回退默认 900；预算 <=0 表示该周期不允许 LLM 调用（但不阻止确定性维护），配置诊断写入健康，不能用于无限调用。
- **lint/dream 轮转**：`last_lint_at` / `last_dream_at` 从 `wiki_jobs` 中最近 `done` 的 `lint`/`dream` 任务查询；若尚无记录，取最早 `wiki_cycles.started_at`（首次启用周期）作为起算点。`now - last >= interval` 时在周期内创建一个确定性任务并执行，记录 `done` / 报告 `lint`/`dream`；未到间隔不创建、不调用 LLM。lint/dream 在本阶段定义为**确定性本地审计**（链接/引用/索引/来源一致性/过期草稿/冲突标记检查），默认不调用 LLM，因此无变更周期即使 lint/dream 到期也保持 `llm_calls=0`；如产生组织建议则按 organizer 规则只读输出。
- 周期内步骤与失败隔离：每一步独立捕获异常并写入 `report.errors`（含 `code`/`job_id`/`message` 脱敏），单个任务错误不终止其他任务；预算耗尽立即停止后续 LLM 任务。

### 6.2 周期报告 `cycle_report`

结构化 JSON（所有字段均进入 `wiki_cycles.report`，同时取最新作为健康 `latest_cycle_report`）：

```json
{
  "cycle_id": "...",
  "trigger": "startup|schedule|manual|cli",
  "status": "succeeded|partial|failed|cancelled",
  "started_at": "...",
  "finished_at": "...",
  "flags": {
    "llm_wiki_enabled": true,
    "auto_maintenance": true,
    "auto_publish": false,
    "backfill_chapters": true,
    "topic_discovery": true,
    "organizer_enabled": false,
    "comments_enabled": false
  },
  "source_changes": {"added": 0, "content_changed": 0, "category_changed": 0, "removed": 0},
  "jobs": {"claimed": 0, "done": 0, "failed": 0, "paused": 0, "deferred": 0, "retried": 0, "stale_recovered": 0},
  "pause_reasons": {"human_conflict": 0, "human_edited": 0, "source_removed": 0, "awaiting_manual_review": 0},
  "llm": {"calls": 0, "tokens": 0, "budget_max_calls": 10, "budget_max_tokens": 60000, "exhausted": false},
  "drafts": {"created": 0, "reused": 0, "awaiting_review": 0},
  "topics": {"discovered": 0, "deduped": 0, "drafts_created": 0},
  "organizer": {"suggestions": 0, "by_type": {"merge": 0, "conflict": 0, "redirect": 0, "index_consistency": 0}, "applied": 0},
  "auto_publish": {"enabled": false, "published": 0, "skipped": 0, "rolled_back": 0, "reasons": {"validation_failed": 0, "human_edited": 0, "human_conflict": 0, "auto_publish_disabled": 0}},
  "lint": {"findings": 0},
  "dream": {"findings": 0},
  "comments_soft_edge": "not_implemented",
  "errors": [{"code": "...", "job_id": 0, "message": "sanitized <=300 chars"}]
}
```

报告不得包含草稿正文、源页正文、引用原文、密钥、连接串凭据或自由生成文本；错误只存脱敏消息与计数。

## 7. 生成能力与预算

### 7.1 共享周期预算

- 每次 `run_cycle` 创建一个 `GenerationBudget(max_calls=settings.llm_wiki_max_calls, max_tokens=settings.llm_wiki_max_tokens)`，在该周期所有 LLM 调用（章节补齐 + 主题发现扫描 + 主题草稿）间共享。
- 调用前检查 `before_call()`；响应后 `record_response(usage)` 计 tokens（沿用现有 usage 提取/保守估算；假 LLM 返回固定 usage）。预算不足时不调用 LLM，将任务保留为 `pending`（或已解析任务留待下一周期），在报告中标记 `llm.exhausted=true` 与 `deferred` 计数。
- 成功调用的 usage、结果摘要写入任务/周期；周期结束后即使部分失败也持久化已用调用/token。预算按 `llm_wiki_max_calls`/`llm_wiki_max_tokens` 硬上限执行，无内存无界重试。
- `GenerationBudget` 复用 `generator.py` 现有实现；若需记录每次调用模式/任务类型，在 auto_maintenance 层包装计数，不改默认聊天/查询预算行为。

### 7.2 章节自动补齐

- 开关：`llm_wiki_auto_backfill_chapters`。候选来自只读规范源快照中标题匹配 `^第\s*(?:\d+|[零〇一二三四五六七八九十百两]+)\s*章`（去首尾空白后，允许后接空格/标点/标题文字）的来源页；不匹配的非章节页忽略。
- 目标：查找该来源已有的 `source_summary` 草稿/页面（通过来源关联/确定性 slug）。缺失或来源内容/提示词指纹与最近成功处理不同则视为需创建/更新；已有相同输入指纹的 `done` 任务或 `processed_hash == content_hash` 且指纹未变则跳过，**零 LLM**。
- 若目标 Wiki 页面 `human_edited=true` 或 `human_conflict=true`，在调用 LLM 前暂停并记录原因，不生成覆盖性草稿。
- 生成流程复用 `build_generation_messages(mode="source_summary", ...)`、`parse_llm_json`、`finalize_generated_draft` 与 `validate_draft`；仅保留通过/可审阅草稿，校验错误写入任务/报告（不自动发布）。
- 成功事务：原子写入/更新草稿 `wiki_pages/wiki_items/wiki_citations/wiki_links` + 更新任务 `result_json`（draft slug/hash）+ 标记来源 `processed_hash` + 账本 `done`；更新草稿使用现有 `revise_draft` 语义保留 revision 历史；失败重试若已有同指纹草稿则复用（`drafts.reused`）不再调用 LLM。

### 7.3 自动主题发现

- 开关：`llm_wiki_auto_topic_discovery`。仅在规范来源快照（排除归档/排除）集合的全量指纹 `topic_discovery_scan` 未成功处理时发起发现调用；同一全量指纹成功后跳过，**零 LLM**。
- 发现调用使用版本化提示词要求输出 `entity`/`concept`/`comparison` 候选（标题、类型、别名、相关源页 ID）；解析严格校验 JSON 且过滤非规范来源 ID、未知类型、空标题；候选列表与相关源页指纹暂存在 scan 任务 `result_json`，再转为 `topic_draft` 任务。
- 去重：`topic_key`（规范化标题；对比用 A/B 排序规范键）、标题、别名与现有 `wiki_pages`（所有状态，含归档/草稿/已发布）及 `wiki_topics` 比对；重复候选只记录 `topics.deduped` 与原因，不创建行、不调用 LLM。命中已有同 `topic_key` 且输入指纹变化、非人工保护、非归档的自动主题时，更新现有主题指纹并复用/修订其草稿，不新建重复主题。
- 草稿生成复用 `WikiService.generate_topic`/generator：`entity`/`concept`/`comparison` 类型按既有六类规则、来源数量、对比维度、逐字引用与比例校验；来源集合仅取相关规范源页。
- 事务与幂等：接受主题时 `wiki_topics` 先写入 `discovered`/`draft` 状态（`topic_key` 唯一）；草稿落库事务同时更新 `wiki_topics.status='draft'`、`wiki_page_slug`、`input_fingerprint` 与任务的 `result_json`。同一输入指纹成功后，后续周期按 `wiki_topics.input_fingerprint` 与 `done` 任务双重跳过；提示词 hash/源内容指纹变化才触发新调用或草稿修订。
- 归档/非规范来源永不进入发现输入；已有归档主题不因重新发现而复活（计入 deduped/archived 跳过）。

### 7.4 organizer 建议与受控 apply

- 开关：`llm_wiki_organizer_enabled`；默认关闭。organizer 为确定性规则分析（基于已发布/草稿页面元数据、链接、引用、来源水位线、索引状态），不调用 LLM、不修改内容；生成四类建议：
  - `merge`：同主题/重复标题/别名冲突的候选页面合并建议；
  - `conflict`：来源/页面人工冲突、互相矛盾引用或过期摘要冲突；
  - `redirect`：重复/过期 slug 或主题应指向规范页面的重定向建议；
  - `index_consistency`：已发布页面集合与索引页/索引内容不一致。
- 建议结构：`suggestion_id`（类型+目标+证据指纹哈希）、`type`、`target_keys`/`wiki_page_slugs`、`source_fingerprints`、`evidence`（仅摘要/ID/哈希，不含正文）、`fingerprint`、`status`、`created_at`、`applied_at`/`actor`（应用后）。通过稳定指纹去重；保存在 `wiki_jobs`（`job_type='organizer'`, `status='done'`, `result_json.suggestions`）并投影到 `wiki_cycles.report.organizer`。同一指纹不重复生成，周期可读取最近未处理建议。
- **MUST NOT 自动应用**：organizer 周期只写建议记录与报告，不写草稿、不调用发布、不改索引、不改 Docmost。
- 受控 apply（管理员接口/CLI）：
  1. 必须通过管理员认证 + 显式批准（API `approved=true`；CLI `--approve`），记录 actor；建议不存在/已应用/指纹过期（当前状态与生成时证据不符）返回 409 或错误，不写入。
  2. `index_consistency`：通过既有确定性索引重建与发布器执行（写前快照、回读校验、失败回滚；遇 `human_conflict`/`human_edited` 跳过并记录）；只更新索引页，不批量改写内容页。
  3. `merge` / `redirect`：只可生成/修订草稿（走既有 `import/revise_draft` 规则与 `audit_draft` 校验），不自动发布；随后由人工按既有审批/发布流程处理。应用记录写入 organizer job `result_json`/新 apply 记录与周期/审计日志，保留幂等（重复 apply 返回已应用，不重复写）。
  4. `conflict`：不允许自动改写内容；apply 只记录已确认/忽略与操作者，供人工在审阅流程处理。
  5. 关闭/禁用时：organizer 关闭不产生新建议；已有建议仍可查询；apply 仅在 `LLM_WIKI_ENABLED=true` 且管理员显式批准时允许，若自动维护关闭不影响显式人工 apply（但仍不得绕过发布门）。

## 8. 自动发布保护

### 8.1 写路径与发布门

自动维护只有一种写 Docmost 路径：生成的草稿通过既有 `WikiPublisher.publish`，不存在旁路。前置条件全部满足才允许自动发布：

1. `llm_wiki_auto_publish=true` 且 `llm_wiki_enabled=true`（自动维护有效）；否则一律不发布，仅保留草稿并在报告/健康计入 `awaiting_review`。
2. 草稿由本周期自动维护任务产生且拥有持久化 `draft_slug` + `draft_hash`；任务/主题输入指纹与当前内容一致。
3. 草稿重新执行既有完整校验：`validate_draft` 全通过（六类页面类型、标题/摘要/章节/要点/矛盾/对比维度等规则）、逐字引用校验、密钥扫描、来源数量限制、mention/链接可解析、内容非空；任何失败 → 跳过自动发布，记录 `validation_failed`，保留草稿供人工处理。
4. 目标页面不存在 `human_edited=true`/`human_conflict=true`，且发布前重新读取 Docmost 页面/快照检查未发生人工漂移；检测到漂移按既有 publisher 冲突处理（设置 `human_conflict`/`human_edited`，跳过并暂停任务，记录原因）。
5. 周期预算允许（发布本身不调用 LLM，但若需要任何额外生成则必须在预算内）；发布计入周期统计。

自动发布实施：

- 先以既有 `audit_draft` 得到审计结果（校验/引用/密钥），再以自动维护操作者标识调用现有 `approve_draft`（审批绑定当前 `draft_hash`，记录 `approved_by="auto-maintenance"` 或可区分 actor）与 `publish([draft_page_id], canonical_sources, actor="auto-maintenance")`；发布前后保持现有写前快照、拓扑顺序、回读签名校验、失败自动回滚到写前快照、revision 记录与人工冲突检测不变。
- 幂等发布：任务完成发布后立即持久化 `published_revision`/`published_docmost_id`/`draft_hash` 并将任务/账本标记 `done`。若崩溃或超时后重试，先检查 `wiki_pages`/revision 与 Docmost 页面状态：若已成功发布且内容 hash 与草稿一致，直接标记 `done` 计为 `reused`，**不再写 Docmost**；若发布失败已回滚（页面未变/已恢复写前快照），允许按重试/预算策略最多尝试一次新发布；若处于部分写入，先由既有回滚恢复，不会重复发布成功版本。
- `auto_publish` 关闭：不调用 `approve_draft`/`publish`，草稿状态保持未批准/待审阅；目标冲突/人工编辑跳过并暂停；人工编辑页不得被自动摘要/主题/apply 覆盖。

## 9. 并发、锁与事务边界

- **周期互斥**：同一 store 上任意时刻最多一个自动维护周期运行。`store.acquire_cycle_lock(owner, now)`：PostgreSQL 使用独立连接上的 `pg_try_advisory_lock(hashtext('llm_wiki_auto_maintenance'))`（释放时 `pg_advisory_unlock`）或等效会话锁；Memory store 使用进程内锁。拿不到锁时：调度周期直接跳过并记录 `skipped_busy`（不写新周期或写一条 skipped 记录均可，设计取不写新周期、仅更新内存健康状态）；管理手动触发返回 409 `cycle_running`。异常/取消时 `finally` 释放锁。
- **任务原子领取**：见 5.3；多实例或手动并发也不会领取同一任务。周期内串行处理任务，避免多 LLM 并发耗尽预算与发布竞争。
- **事务边界**：
  1. 快照检测 + 账本/水位线写入：单事务。
  2. 领取任务：单事务，提交后再调用 LLM。
  3. LLM 成功结果持久化：单事务写 `wiki_jobs.result_json`（暂存结构化生成 payload/候选列表），防止崩溃后重调 LLM；解析/最终化可在同一进程内完成。
  4. 草稿落库（`wiki_pages/wiki_items/wiki_citations/wiki_links`）+ 任务/主题/账本状态与来源 `processed_hash` 更新：单事务；若因既有 store 接口限制需拆两步，则通过确定性草稿 slug + 指纹先查后写保证重试幂等，并在第二步失败时下次任务只修复状态不重新生成。
  5. 发布：沿用 `WikiPublisher` 内部事务/快照逻辑；发布成功后单事务更新任务/账本/周期统计。发布前再次读取页面保护标记与快照，缩小竞态窗口。
  6. 周期收尾：单事务写 `wiki_cycles.status/report`；即使周期异常或取消也尽力写入脱敏失败/取消记录。
- **失败重试不重复 LLM/发布**：任务处理顺序固定为：检查已有 `draft_slug` → 检查 `result_json` 暂存生成结果 → 需要时调用 LLM 并立即持久化 → 草稿事务 → 校验 → 可选发布（先检查已发布状态）→ 标记 `done`。任一步失败重试从最早缺失步骤恢复；成功发布后的任务只能被标记完成或复用，不会二次发布。
- **外部调用超时**：LLM 调用沿用现有客户端超时；任务租约/`llm_wiki_job_stale_seconds` 覆盖进程崩溃场景。stale 回收后旧持有者若恢复写入，更新前需校验 `claimed_by`/`claimed_at` 版本（乐观检查），不匹配则放弃写入并记日志，防止双写。

## 10. 健康观测与运维界面

### 10.1 `/ai/healthz` 新增 `wiki_auto_maintenance`

顶层新增字段，不改变既有字段及键集合。禁用时不查询新表，返回静态：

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

启用时在上述字段填充真实调度状态、最新 `wiki_cycles.report`（即 `latest_cycle_report`）、按状态/暂停原因聚合的队列计数、最近周期累计的重试/超时/延迟、LLM 调用/token 与预算（取自最新周期或当日聚合，采用“最近周期 + 队列累计”并在文档注明口径）、自动发布计数与回滚/跳过、`comments_soft_edge` 固定 `not_implemented`（即使开关为 true 也不写入）、`last_error` 一律 `sanitize_error_text` <=300 字符。健康查询失败捕获异常返回脱敏错误，不影响其他分节；健康/日志不包含草稿正文、源页正文、引用原文、密钥或连接串凭据。

`/health`、`/ai/health` 保持原有响应；`llm_wiki`、`wiki_query` 既有键集合与测试断言不修改。

### 10.2 管理员 API

沿用 `get_current_user` + `require_wiki_admin`，全部响应经脱敏；未登录 401、非管理员 403：

- `GET /ai/wiki/auto-maintenance/status`：即时状态 + 最新 cycle_report 摘要。
- `GET /ai/wiki/auto-maintenance/cycles?limit=N`：最近周期列表（不含正文）。
- `GET /ai/wiki/auto-maintenance/queue?status=...`：队列/账本/任务聚合与脱敏错误。
- `GET /ai/wiki/auto-maintenance/topics`：主题记录（标题/类型/状态/指纹/关联 slug，不含正文）。
- `GET /ai/wiki/auto-maintenance/organizer/suggestions`：组织建议（仅摘要/目标/指纹/状态）。
- `POST /ai/wiki/auto-maintenance/run`：手动触发一轮（`trigger="manual"`、actor=用户）；自动维护未生效返回 409 `auto_maintenance_disabled` 且零写入/零 LLM；周期在跑返回 409 `cycle_running`。
- `POST /ai/wiki/auto-maintenance/organizer/suggestions/{suggestion_id}/apply`：请求体必须 `{"approved": true}`，缺失/false 400；未批准不写；存在/状态/过期冲突 404/409；执行受控 apply 并返回结果/审计/发布/revision 摘要；操作者记录到报告/审计。

管理接口不提供绕过发布门的任意页面写入、不提供直接修改源页或已发布 Wiki 内容的能力。

### 10.3 CLI

在 `ai-service/app/wiki/cli.py` 增加（命名与现有 CLI 风格一致）：

- `auto-status`：打印脱敏状态/最近 cycle_report 摘要。
- `auto-run [--actor NAME]`：手动触发一轮；未启用时退出码 2 并提示原因，不写库、不调用 LLM。
- `auto-cycles [--limit N]` 与 `auto-queue [--status ...]`：查询周期/队列聚合。
- `auto-topics`：列出主题元数据。
- `auto-organizer-suggestions`：列出组织建议。
- `auto-apply-suggestion --id ID --approve [--actor NAME]`：必须显式 `--approve`，否则退出码 2；未找到/过期返回非 0；尊重同一发布/回滚与脱敏约束。

CLI 管理命令通过环境配置连接 store；不打印密钥或正文；`--approve` 与 API `approved=true` 具有同等人工批准语义。

## 11. 评论软边决策

`llm_wiki_comments_enabled` 默认 false，第 5 期明确**不实现**评论软边实验：

- 不新增评论写入、评论同步、评论生成提示词或评论相关 LLM 调用；不改 Docmost 评论行为。
- 即使环境将开关置 true，周期报告、健康与管理状态固定标记 `comments_soft_edge="not_implemented"`，不产生任何评论副作用；配置文档说明该开关为后续阶段预留。
- 测试覆盖默认关闭与置位 no-op/显式标记。

## 12. 配置与文档

- 复用现有配置（不修改字段默认值）：`llm_wiki_enabled=false`、`llm_wiki_auto_maintenance=false`、`llm_wiki_auto_publish=false`、`llm_wiki_organizer_enabled=false`、`llm_wiki_auto_backfill_chapters=false`、`llm_wiki_auto_topic_discovery=false`、`llm_wiki_comments_enabled=false`、`llm_wiki_scan_interval=900`、`llm_wiki_debounce_seconds=120`、`llm_wiki_lint_interval=86400`、`llm_wiki_dream_interval=86400`、`llm_wiki_job_stale_seconds=1800`、`llm_wiki_max_attempts=3`、`llm_wiki_max_jobs=10`、`llm_wiki_prompt_version="llm-wiki-v1"`、`llm_wiki_max_calls=10`、`llm_wiki_max_tokens=60000`。
- 更新 `deploy/.env.example` 与 `deploy/docker-compose.yml`：确认全部变量存在、默认关闭/安全零值、注释清晰；不写入真实密钥/`.env` 内容。
- 更新 `deploy/README.md`：第 5 期自动维护开关、启用顺序（先评审草稿再考虑自动发布）、默认关闭与评论软边不实现说明、测试/验收入口。
- 更新 `deploy/OPS.md` 与新增 `docs/llm-wiki/auto-maintenance.md` 运行手册：调度机制（立即一轮、扫描/lint/dream 轮转）、状态机与暂停原因、队列/防抖/上限、周期预算与报告、章节补齐/主题发现/organizer、人工批准 apply 流程、自动发布保护与冲突/回滚、健康字段与排障、关闭方式（双开关任一关闭/重启取消任务）、安全与脱敏、常见错误与未执行项说明。

## 13. 测试策略与验收

新增测试文件（规划）：`ai-service/tests/test_wiki_auto_maintenance.py`（或按调度/账本/生成/发布/健康拆分多个文件），统一使用 `FakeLLM`（可注入响应与 usage、记录调用次数）、内存 `MemoryWikiStore`、固定 clock 与固定源快照；发布测试可复用 `FakeWikiWriter`/现有发布测试替身。覆盖矩阵：

- **调度与生命周期**：默认关闭无调度/无表写入/无 LLM；仅一个开关开启不生效；双开关开启立即一轮 + 扫描间隔（假 clock 验证下次到期时间）；lifespan 退出取消任务（无悬挂 task）；无变更周期 `llm_calls=0`；lint/dream 到间隔触发、未到跳过；周期异常隔离不影响 health/问答。
- **schedule/账本/状态机**：新增/改写/分类变化/删除入队；重复扫描不重复入队；删除不删已发布页；防抖不可领取；`max_jobs` 上限与 deferred；stale 回收与超时计数；最大尝试次数；四类暂停原因；并发领取互斥；内容 A→B→A 与重新出现处理。
- **预算与失败恢复**：预算按 calls/tokens 耗尽停止并保留待办；LLM 成功但后续失败重试不重复调用；发布成功后重试不重复发布；草稿复用；报告脱敏截断。
- **章节补齐**：阿拉伯/中文数字标题匹配、非章节页跳过；缺失生成草稿（自动发布关闭）；已处理/未变更/提示词变化指纹行为（相同零调用、变化重新处理）；人工编辑/冲突页暂停；引用/规则校验失败不发布。
- **主题发现**：entity/concept/comparison 发现与草稿；标题/别名去重；A vs B / B vs A 反向对比去重；同指纹零再调用；提示词/来源指纹变化触发；非规范/归档来源排除；现有页面/归档去重；预算/队列上限。
- **organizer**：四类建议生成、指纹去重、不自动应用/不写页面；CLI/API 未批准/非管理员/未登录拒绝；显式批准后索引一致性走快照/回读/回滚，merge/redirect 仅草稿，冲突不改写，人工冲突跳过；重复 apply 幂等。
- **自动发布**：关闭仅草稿；全校验通过才发布（逐项失败阻断并记录原因）；写前快照/回读失败自动回滚；`human_edited`/`human_conflict`/Docmost 漂移跳过与暂停；操作者标识与审计记录；不重复发布。
- **健康/API/CLI/脱敏**：`wiki_auto_maintenance` 字段与最近 cycle_report；既有 `/health`、`/ai/health`、`llm_wiki`、`wiki_query` 键集合兼容；注入敏感错误后 health/日志/报告/验收无泄漏；管理路由 401/403/400/409；CLI 命令与退出码；评论开关 no-op。
- **配置/文档/范围**：所有新开关默认 false/安全零值；`.env.example`/compose 透传不含真实密钥；README/OPS/runbook 内容；无 Docmost 镜像/MCP 工具/默认查询与评估改动。

验收步骤（实现阶段执行，需用户确认后才开始）：

1. 完成 tasks.md 全部实现与测试任务，逐项勾选。
2. 运行 `cd ai-service && .venv/bin/python -m pytest -q` 与 `cd mcp-service && .venv/bin/python -m pytest -q`，记录通过结果。
3. 生成脱敏 `artifacts/acceptance/llm-wiki-auto-maintenance.json`：测试命令/结果摘要、覆盖矩阵、默认关闭/无写入/无泄漏检查、真实环境（若缺少授权语料、专用发布账号或未启用真实 LLM/预算）未执行项与原因（`not_executed`）、`git diff` 范围检查摘要（无 `deploy/.env`/密钥/Docmost 镜像/MCP 契约/默认行为改动）。
4. 确认变更未归档、无自动发布/写入副作用，等待用户决定是否归档。

## 14. 风险与决策记录

- **风险：调度与并发重入** → 周期锁 + 原子任务领取 + 租约/乐观检查；单机默认，跨实例依赖 PostgreSQL advisory lock。
- **风险：LLM 失败后重复调用或重复发布** → LLM 成功立即持久化结果/草稿指针；发布后立即持久化 revision；重试优先检查已发布状态与已有草稿。
- **风险：自动发布误覆盖人工内容** → 沿用并前置人工编辑/冲突检查 + 发布前 Docmost 快照比对 + 写前快照/回读/自动回滚；默认 `auto_publish=false`。
- **风险：主题/对比重复或提示词变化导致重复调用** → `topic_key` 归一化（含反向对比）、全量/候选双指纹、`done` 任务与主题行双重去重；归档页不复活。
- **风险：无变更周期误调用 LLM** → 变更检测/指纹门先于任务创建；lint/dream/organizer 确定性零 LLM；预算和报告断言 calls=0。
- **风险：删除/归档来源误删 Wiki** → 仅记录事件并暂停等待人工，不自动删除或改写已发布页面。
- **风险：organizer 越权自动应用** → 建议只写 `wiki_jobs/result_json` 与报告；apply 必须管理员 + 显式批准且走既有发布/审计/回滚；merge/redirect 只生成草稿。
- **风险：健康/日志/产物泄漏** → 全链路 `sanitize_error_text`，不输出正文/引用/密钥；健康仅计数/ID/脱敏错误；单测注入敏感串断言无泄漏。
- **风险：评论软边范围蔓延** → 本阶段明确不实现、固定标记 `not_implemented`，文档与测试覆盖。
- **决策待确认**：见规划汇报（评论软边不实现；lint/dream 为确定性零 LLM；删除/归档不自动改 Wiki；organizer merge/redirect apply 仅草稿；自动发布自动审批 actor 走既有发布门）。
