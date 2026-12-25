# Delta Spec: llm-wiki/auto-maintenance

## Purpose

定义 LLM Wiki 第 5 期自动维护：默认关闭且可观测的后台调度、幂等持久化与变更账本状态机、周期预算与幂等恢复、章节摘要补齐、主题发现、organizer 仅建议与人工批准受控 apply、受保护自动发布与回滚、评论软边占位，以及管理员 API/CLI 与脱敏边界，确保只读源页不被写入且人工编辑不被覆盖。

## ADDED Requirements

### Requirement: 自动维护默认关闭与调度启用边界
System SHALL 默认关闭自动维护。仅当 `LLM_WIKI_ENABLED=true` 且 `LLM_WIKI_AUTO_MAINTENANCE=true` 时，ai-service 才启动自动维护调度并允许产生维护草稿或受保护发布；启用后 MUST 立即执行一轮，之后按 `LLM_WIKI_SCAN_INTERVAL`（默认 900 秒）扫描，并按 `LLM_WIKI_LINT_INTERVAL` / `LLM_WIKI_DREAM_INTERVAL`（默认 86400 秒）轮转 lint/dream。无变更周期 MUST 不调用 LLM；单轮或单任务失败 MUST 隔离、可重试并在健康状态暴露，不得阻塞问答；lifespan 退出时 MUST 取消后台任务。默认关闭 MUST NOT 启动调度任务或改变现有启动路径。

#### Scenario: 默认关闭不启动且无写入
- **WHEN** ai-service 使用默认配置启动，或仅有 `LLM_WIKI_ENABLED` 为 true 而 `LLM_WIKI_AUTO_MAINTENANCE` 为 false
- **THEN** 不启动自动维护后台任务，不产生 `wiki_pending_changes`/`wiki_jobs`/`wiki_cycles`/`wiki_topics` 写入、不调用 LLM、不修改 Docmost 页面，健康分节报告 disabled

#### Scenario: 双开关开启后立即一轮并周期扫描
- **WHEN** `LLM_WIKI_ENABLED=true` 且 `LLM_WIKI_AUTO_MAINTENANCE=true` 的应用启动
- **THEN** 在服务就绪后立即执行一次扫描周期，下一次周期按配置的 `LLM_WIKI_SCAN_INTERVAL` 调度，且任一周期异常不会终止 ai-service 或阻塞 `/ai/health` 与问答请求

#### Scenario: 无变更周期零 LLM 调用
- **WHEN** 调度器运行一个周期且规范源页、队列与待处理主题均无变化
- **THEN** 该周期记录 `llm_calls=0`、`tokens=0`，不调用 LLM，并持久化结构化 `cycle_report`

#### Scenario: lint/dream 按间隔轮转
- **WHEN** 距离上次 lint 或 dream 的持久化时间达到对应 `LLM_WIKI_LINT_INTERVAL` 或 `LLM_WIKI_DREAM_INTERVAL`
- **THEN** 该周期在预算范围内执行对应 lint/dream 工作；未达到间隔时跳过且不产生对应 LLM 调用

#### Scenario: lifespan 退出取消后台任务
- **WHEN** 自动维护已启用且应用 lifespan 进入关闭阶段
- **THEN** 调度器收到取消信号并被等待退出，不遗留未关闭的后台任务或未释放的存储连接

### Requirement: 自动维护持久化表与只读源边界
System SHALL 在 Docmost PostgreSQL 中以 `wiki_` 前缀幂等创建 `wiki_pending_changes`、`wiki_jobs`、`wiki_cycles`、`wiki_topics`，保留既有六张 `wiki_*` 表与数据；内存与 PostgreSQL store MUST 提供一致语义。自动维护 MUST 只读提取规范源页（排除 `Wiki 知识库` 子树与归档/排除页），MUST NOT 写入原始源页；草稿隔离在 `wiki_*` 表，未满足自动发布条件时 MUST NOT 写入已发布 Wiki 页面或检索索引。建表失败 MUST 隔离并记录脱敏错误，不阻断服务启动。

#### Scenario: 幂等建表与旧数据保留
- **WHEN** 对已存在六张旧表及旧数据的 PostgreSQL 执行自动维护 schema 初始化两次
- **THEN** 四张新表存在且结构与索引一致，旧表数据与约束保持不变，重复执行不报错

#### Scenario: 建表失败隔离
- **WHEN** 自动维护表初始化因数据库错误失败
- **THEN** 服务仍可启动且既有 `/health`、`/ai/health` 与问答可用，健康分节暴露脱敏后的初始化错误并禁用自动维护调度

#### Scenario: 源页只读与草稿隔离
- **WHEN** 自动维护周期完成章节补齐或主题发现并生成草稿
- **THEN** 原始源页内容与结构未被修改，草稿仅存在于 `wiki_*`，在 `LLM_WIKI_AUTO_PUBLISH=false` 时不出现在已发布 Wiki 页面或默认检索结果中

### Requirement: 变更账本、水位线与去重队列
System SHALL 在每轮扫描中只读获取规范源页快照，并与 `wiki_source_pages` 中既有 `content_hash`、`processed_hash`、`synced_at`、分类及页面存在状态比较，检测新增、内容改写、分类变化、删除/归档；变化 MUST 以稳定幂等键写入 `wiki_pending_changes`，对同一来源、同一内容指纹与同一变化类型 MUST 不重复入队。源页删除或转为非规范 MUST 不自动删除既有 Wiki 页面或改写其内容，而 MUST 记录为待人工审阅/暂停状态。入队任务在 `LLM_WIKI_DEBOUNCE_SECONDS` 防抖期内 MUST 不被领取，且单周期最多领取 `LLM_WIKI_MAX_JOBS` 个任务。

#### Scenario: 新增改写删除被准确记录
- **WHEN** 规范源页分别发生新增、内容改写、分类变化和删除/归档
- **THEN** 对应变化以正确变化类型与来源/内容指纹写入 `wiki_pending_changes`，重复扫描同一快照不产生重复记录，删除项不触发已发布 Wiki 页面自动删除或改写

#### Scenario: 水位线推进避免重复处理
- **WHEN** 一个包含内容指纹与处理结果的章节摘要草稿已成功生成且来源内容未变化
- **THEN** 水位线与已处理指纹被持久化，后续周期不再为该来源或同一指纹入队可执行任务或调用 LLM

#### Scenario: 防抖与队列上限
- **WHEN** 任务创建时间距离当前时间小于 `LLM_WIKI_DEBOUNCE_SECONDS`，或待领取任务超过 `LLM_WIKI_MAX_JOBS`
- **THEN** 防抖期内任务保持不可领取；单周期最多领取 `LLM_WIKI_MAX_JOBS` 个任务，其余保持待处理并记入 `cycle_report` 的被延迟计数

### Requirement: 任务状态机、重试、超时回收与暂停
System SHALL 以 `pending`、`applying`、`done`、`failed`、`paused` 管理变更/任务状态；`failed` 任务最多重试 `LLM_WIKI_MAX_ATTEMPTS` 次，超过后保持失败并可观测；`applying` 超过 `LLM_WIKI_JOB_STALE_SECONDS` 未更新 MUST 被回收为可重试或失败并记录超时。人工编辑页或人工冲突页 MUST 暂停并记录原因 `human_edited`/`human_conflict`；来源删除/归档 MUST 记录 `source_removed`；需人工审阅的结果 MUST 记录 `awaiting_manual_review`。状态迁移 MUST 原子领取并提供周期内互斥，避免同一任务被重复执行。

#### Scenario: 失败重试与最大次数
- **WHEN** 任务首次执行发生可重试错误且尝试次数小于 `LLM_WIKI_MAX_ATTEMPTS`
- **THEN** 任务回到可重试状态并记录尝试次数与脱敏错误；达到最大次数后标记失败、不再自动重试并在健康与周期报告计数

#### Scenario: 超时回收
- **WHEN** 任务处于 `applying` 状态超过 `LLM_WIKI_JOB_STALE_SECONDS`
- **THEN** 下一周期将其回收并记录 timeout/stale 计数，允许在尝试次数未耗尽时重试，且不并行重复执行同一任务

#### Scenario: 人工编辑或冲突页暂停
- **WHEN** 自动维护目标关联到 `human_edited` 或 `human_conflict` 的 Wiki 页面
- **THEN** 任务不调用写回或自动发布，状态置为暂停并记录 `human_edited` 或 `human_conflict` 原因，周期报告包含跳过计数与脱敏原因摘要

#### Scenario: 原子领取与并发互斥
- **WHEN** 调度周期与管理员手动触发在同一时刻竞争同一待处理任务
- **THEN** 仅一个执行者原子领取并执行该任务，另一个观察到已被领取或忙碌状态，不产生重复 LLM 调用或重复草稿/发布

### Requirement: 周期预算、失败恢复与幂等不重复发布
System SHALL 为每个自动维护周期创建共享预算，上限由 `LLM_WIKI_MAX_CALLS` 与 `LLM_WIKI_MAX_TOKENS` 控制；预算耗尽时 MUST 停止发起新的 LLM 调用、保留未完成任务并记录实际调用次数、token 与耗尽状态。每个周期 MUST 持久化一条 `wiki_cycles` 记录及结构化 `cycle_report`（周期 ID/时间/触发方式/启用开关/领取与完成/失败/暂停/延迟计数/LLM 调用与预算/自动发布与回滚统计/脱敏错误）。任务 MUST 在调用 LLM 成功后先持久化解析后的生成结果与草稿/指纹，再执行后续写入或发布；重试 MUST 复用已持久化结果，不重复成功 LLM 调用、不重复发布同一页面版本。

#### Scenario: 周期预算耗尽
- **WHEN** 连续任务累计 LLM 调用次数或 token 达到 `LLM_WIKI_MAX_CALLS` 或 `LLM_WIKI_MAX_TOKENS`
- **THEN** 后续任务不发起 LLM 调用并保持可继续状态，周期报告标记预算耗尽、记录已用与上限，且不产生超出预算的调用

#### Scenario: 失败重试不重复调用或重复发布
- **WHEN** LLM 调用与草稿解析已成功、但后续审阅或发布步骤失败，随后任务重试
- **THEN** 重试复用已持久化的草稿与输入指纹，不再次调用 LLM；已成功发布的页面版本不会因重试而重复创建或重复写入

#### Scenario: cycle_report 结构化持久化
- **WHEN** 一个自动维护周期结束（包括无变更与部分失败）
- **THEN** `wiki_cycles` 新增可追踪记录且包含结构化 `cycle_report`，错误文本经 `sanitize_error_text` 脱敏截断，不包含密钥、草稿正文或引用原文

### Requirement: 自动补齐“第 N 章”来源摘要
当 `LLM_WIKI_AUTO_BACKFILL_CHAPTERS=true` 时，System SHALL 仅为规范来源中标题匹配“第 N 章”（N 为阿拉伯数字或中文数字，允许标题前后空格）且缺失或过期 `source_summary` 的页面创建或更新来源摘要草稿；生成 MUST 遵守既有六类页面规则、逐字引用校验、来源数量限制与变更账本/预算。输入指纹 MUST 包含提示词版本/hash 与来源内容指纹；已处理且未变更的来源 MUST 不重复调用 LLM。目标页面为 `human_edited` 或 `human_conflict` 时 MUST 跳过并暂停；非章节页 MUST NOT 被章节补齐处理。

#### Scenario: 缺失章节生成摘要草稿
- **WHEN** 启用章节补齐且存在未处理、内容有效且标题匹配“第 N 章”的规范来源页
- **THEN** 队列生成该来源的 `source_summary` 草稿并通过既有引用与页面规则校验；`LLM_WIKI_AUTO_PUBLISH=false` 时仅保存草稿等待人工审阅

#### Scenario: 已处理或未变更章节不重复调用
- **WHEN** 章节来源页已有处理记录且内容指纹与提示词 hash 均未变化
- **THEN** 后续周期跳过该来源，LLM 调用次数为 0，不产生重复草稿

#### Scenario: 非章节页与人工保护页跳过
- **WHEN** 规范来源页标题不匹配“第 N 章”，或目标 Wiki 页面为人工编辑/人工冲突状态
- **THEN** 章节补齐不处理非章节页或暂停人工保护页并记录原因，不写入 Docmost 或覆盖人工内容

### Requirement: 自动主题发现与指纹去重
当 `LLM_WIKI_AUTO_TOPIC_DISCOVERY=true` 时，System SHALL 从规范源页发现 `entity`、`concept`、`comparison` 主题，按既有规则生成对应草稿并记录到 `wiki_topics`。主题 MUST 按规范化标题、别名与对比规范键（`A vs B` 与 `B vs A` 归一为同一键）去重，并与现有 `wiki_pages`、`wiki_topics`、归档/排除分类和待处理队列去重。输入指纹 MUST 包含提示词版本/hash、相关源页内容指纹、主题类型与规范化键；同一输入成功处理后 MUST NOT 重复调用 LLM。非规范/归档/排除源页 MUST NOT 参与主题发现，生成仍受周期预算与校验门限制。

#### Scenario: 发现主题并生成草稿
- **WHEN** 开启主题发现且规范源页中存在新的实体、概念或对比主题
- **THEN** 主题记录写入 `wiki_topics`，对应类型草稿经既有规则校验后保存并在 `LLM_WIKI_AUTO_PUBLISH=false` 时等待人工审阅

#### Scenario: 标题别名与反向对比去重
- **WHEN** 候选主题与已有主题/页面标题或别名相同，或候选对比为已有 `A vs B` 的反向 `B vs A`
- **THEN** 该候选被判为重复，不创建重复主题或草稿，不调用 LLM，并在周期报告记录去重计数

#### Scenario: 相同输入指纹不重复调用
- **WHEN** 相同提示词 hash 与相关源页内容指纹组合的主题发现已成功完成
- **THEN** 后续周期直接复用已记录结果或跳过，不再次调用 LLM；仅当提示词版本/hash 或至少一个相关源内容指纹变化时才重新处理

#### Scenario: 非规范来源不参与发现
- **WHEN** 源页属于 `Wiki 知识库` 子树、归档或非规范分类
- **THEN** 该源页不进入主题发现输入，不产生 `wiki_topics` 记录或 LLM 调用

### Requirement: organizer 仅输出建议且受控 apply 需人工批准
当 `LLM_WIKI_ORGANIZER_ENABLED=true` 时，System SHALL 在预算与计划范围内输出合并（merge）、冲突（conflict）、重定向（redirect）与索引一致性（index consistency）建议，以稳定指纹去重并持久化/记录到周期报告。organizer MUST NOT 自动应用任何建议、自动修改草稿、自动发布或自动重写 Wiki 页面。受控 apply MUST 仅由管理员显式批准后触发（CLI `--approve` 或管理接口显式 `approved=true` 并记录操作者），并 MUST 复用既有审计、发布门、写前快照、回读校验与回滚机制；索引一致性 apply 仅可走确定性索引重建/发布路径，合并或重定向仅可生成/修订草稿，冲突建议不得自动改写内容。

#### Scenario: organizer 只生成建议不自动应用
- **WHEN** 启用 organizer 完成一个自动维护周期并产生 merge/conflict/redirect/index consistency 建议
- **THEN** 建议被持久化并可查询，草稿、Wiki 页面与 Docmost 内容均未被 organizer 自动修改或发布

#### Scenario: apply 需要管理员显式批准
- **WHEN** 管理员请求应用某条 organizer 建议但未提供显式批准标记或缺少管理员权限
- **THEN** 请求被拒绝（未登录 401、非管理员 403、未批准 400/409），不产生任何写入；提供显式批准后按建议类型执行受控草稿修订或索引重建并记录操作者

#### Scenario: 受控 apply 复用发布保护与回滚
- **WHEN** 管理员批准应用索引一致性或重定向建议，且执行过程中写入校验失败或检测到人工冲突
- **THEN** 执行走既有发布门/快照/回读/回滚流程，人工冲突被跳过并记录原因，失败不会覆盖人工编辑页且可回滚到写前状态

### Requirement: 自动发布保护与人工编辑冲突跳过
System SHALL 仅在 `LLM_WIKI_AUTO_PUBLISH=true` 且自动维护产生的草稿全部校验通过（六类页面规则、逐字引用、密钥扫描、来源数量、链接可解析、必需对比/摘要约束等）且目标页面不存在 `human_edited`/`human_conflict` 保护时，才允许通过既有发布流程自动发布。自动发布 MUST 保留审批哈希绑定、写前快照、回读签名校验、失败自动回滚与周期预算记录，并以可区分操作者标识记录发布来源；`LLM_WIKI_AUTO_PUBLISH=false` 时 MUST 仅保留草稿等待人工审阅批准。任何校验失败、人工编辑或冲突 MUST 跳过自动发布、记录原因，不覆盖人工内容或已发布 Wiki 页面。

#### Scenario: 自动发布关闭仅保留草稿
- **WHEN** 自动维护成功生成草稿且 `LLM_WIKI_AUTO_PUBLISH=false`
- **THEN** 草稿保存在 `wiki_*` 待人工审阅，不触发发布、不创建写前快照或修改 Docmost 页面，周期报告记录待审阅数量

#### Scenario: 自动发布仅在校验全通过时发生
- **WHEN** `LLM_WIKI_AUTO_PUBLISH=true` 且草稿通过全部页面/引用/密钥/来源/链接校验、预算充足且无人为保护
- **THEN** 自动维护经既有发布流程发布该页面并记录写前快照、回读校验结果、发布操作者与周期统计；任一项校验失败时 MUST 不发布并记录失败原因

#### Scenario: 人工编辑或冲突页跳过
- **WHEN** 自动发布候选目标存在 `human_edited` 或 `human_conflict` 标记，或发布前检测到 Docmost 页与预期版本不一致
- **THEN** 自动发布被跳过并记录 `human_edited`/`human_conflict` 原因，已有人工页面内容不被覆盖，冲突状态可在健康/周期报告中观察

#### Scenario: 自动发布失败自动回滚且重试不重复发布
- **WHEN** 自动发布写入后回读校验失败或部分写入失败
- **THEN** 系统按既有发布保护回滚到写前快照并记录失败；后续重试复用已持久化草稿且不重复发布已成功版本

### Requirement: 评论软边默认关闭且本阶段不实现写入
`LLM_WIKI_COMMENTS_ENABLED` MUST 保持默认 false；第 5 期 MUST NOT 实现评论软边写入、评论同步或评论相关 LLM 调用。即使该开关被设为 true，自动维护也 MUST 记录为未实现/未启用（`comments_soft_edge=not_implemented`）且不产生评论写入或额外 LLM 调用，既有评论与默认行为不受影响。

#### Scenario: 默认关闭无评论行为
- **WHEN** 使用默认配置运行服务与自动维护周期
- **THEN** `LLM_WIKI_COMMENTS_ENABLED` 为 false，健康与周期报告标明评论软边未启用，不存在评论写入或评论相关调用

#### Scenario: 置位仍不写入并显式标记
- **WHEN** 配置将 `LLM_WIKI_COMMENTS_ENABLED` 设为 true 后运行自动维护周期
- **THEN** 周期报告与健康分节标明 `comments_soft_edge=not_implemented`，不写入任何评论、不调用评论相关 LLM，基础维护行为与默认配置一致

### Requirement: 健康观测与向后兼容
System SHALL 在 `/ai/healthz` 新增顶层 `wiki_auto_maintenance` 分节，至少包含：启用状态与生效条件、调度器运行/最近周期时间、当前或最近 `cycle_report`、队列计数（pending/applying/failed/paused/done）、暂停原因计数、重试/超时计数、LLM 调用次数/token 与预算上限/是否耗尽、自动发布次数与跳过/回滚计数、评论软边状态、脱敏后的最近错误。既有 `/health`、`/ai/health`、`ai/healthz` 的 `ok`、`built`、`chunks`、`index`、`links`、`wiki`、`llm_wiki`、`wiki_query`、`langfuse` 字段及键集合 MUST 保持兼容，不得因自动维护故障而改变既有接口可用性；健康与日志 MUST 不包含密钥、连接串凭据、草稿正文或引用原文。

#### Scenario: 健康暴露自动维护状态与最近周期
- **WHEN** 自动维护完成一个周期后请求 `/ai/healthz`
- **THEN** 响应包含 `wiki_auto_maintenance` 分节，字段包含启用状态、最近 cycle_report、队列/失败/暂停/重试/超时计数、LLM 调用与预算、自动发布统计、评论状态及脱敏错误

#### Scenario: 既有健康与问答接口兼容
- **WHEN** 自动维护关闭、启用或发生周期错误时分别请求 `/health`、`/ai/health` 与 `/ai/healthz`
- **THEN** 既有接口返回字段与键集合保持兼容，问答与查询路径不因自动维护错误而失败

#### Scenario: 健康与日志脱敏
- **WHEN** 周期处理包含敏感文本或注入的连接串/密钥样式的错误
- **THEN** `/ai/healthz`、`wiki_cycles` 报告与日志中的错误均经脱敏截断，不泄露密钥、密码、草稿正文或引用原文

### Requirement: 管理员管理接口与 CLI 边界
System SHALL 提供管理员权限保护的自动维护管理接口与 `python -m app.wiki.cli` 子命令，用于查看自动维护状态/最近周期/队列/主题/建议、手动触发一轮周期，以及显式批准 apply organizer 建议。未认证请求 MUST 返回 401、非管理员 MUST 返回 403；自动维护关闭时手动触发 MUST 被拒绝或明确不安全地 no-op 且不产生写入/LLM 调用；所有管理操作 MUST 记录操作者并遵守同一周期预算、发布门与脱敏规则，不提供绕过发布门直接写 Docmost 的接口。

#### Scenario: 管理员查看与手动触发
- **WHEN** 管理员调用状态/队列接口或执行 CLI 手动触发一轮周期
- **THEN** 返回脱敏状态与周期结果；手动触发复用调度器同一账本、预算、去重与发布保护，并记录触发操作者

#### Scenario: 非管理员与未认证拒绝
- **WHEN** 未登录用户调用管理接口，或已登录非管理员用户调用管理接口/CLI 管理操作
- **THEN** 未登录返回 401、非管理员返回 403，不暴露队列明细或执行任何维护操作

#### Scenario: 关闭状态下手动触发无副作用
- **WHEN** 自动维护未启用（总开关或自动维护开关为 false）时管理员请求手动触发
- **THEN** 请求明确返回未启用错误或安全 no-op，不创建周期/任务、不调用 LLM、不修改 Wiki 页面或源页

### Requirement: 配置与文档安全边界
所有第 5 期开关 MUST 默认关闭或安全零值；`deploy/.env.example` 与 `deploy/docker-compose.yml` MUST 透传配置且不含真实密钥或 `.env` 内容。`deploy/README.md`、`deploy/OPS.md` 与 `docs/llm-wiki/auto-maintenance.md` MUST 说明调度机制、状态机、人工批准/apply 流程、预算、排障、关闭方式与评论软边边界。

#### Scenario: 默认配置与文档安全边界
- **WHEN** 检查 `.env.example`、compose 默认值与自动维护运行手册
- **THEN** 全部自动维护/自动发布/backfill/主题发现/organizer/评论开关默认为 false 或安全零值，文档包含调度、状态机、人工批准、预算、关闭与排障说明，且不存在真实密钥或 `.env` 内容

### Requirement: 测试、验收记录与退出条件
单元测试 MUST 全部使用假 LLM、内存 store 与固定时间/快照，覆盖调度、账本状态机、章节补齐、主题发现、organizer、自动发布保护、健康观测、默认关闭与脱敏场景。实现完成后 MUST 保持 `ai-service` 与 `mcp-service` 全量测试通过，并生成脱敏验收记录 `artifacts/acceptance/llm-wiki-auto-maintenance.json`（真实环境未执行项如实记录原因）。

#### Scenario: 全量测试与验收记录
- **WHEN** 实现完成并运行 ai-service 与 mcp-service 测试命令
- **THEN** 全部测试通过，`artifacts/acceptance/llm-wiki-auto-maintenance.json` 存在且为脱敏结构，记录测试命令/结果、场景覆盖、真实环境未执行项与原因、无密钥/正文泄露与无 Docmost/MCP/默认行为改动摘要

### Requirement: 变更范围与不自动归档
第 5 期 MUST 不修改 Docmost 服务端镜像、MCP 12 工具契约/插件说明、默认查询/问答/SSE/评估行为，不引入向量库或重写 BM25，不复用 plus6 实现或数据；未经用户明确要求 MUST NOT 自动归档 OpenSpec 变更。

#### Scenario: 不自动归档与范围约束
- **WHEN** 第 5 期实现与验收完成
- **THEN** OpenSpec 变更保持未归档状态等待用户确认，未修改 Docmost 服务端镜像、MCP 12 工具契约或插件说明、默认查询/问答/SSE/评估行为，未复用 plus6 实现或数据
