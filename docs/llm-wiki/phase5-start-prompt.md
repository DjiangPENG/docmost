# 第 5 期启动提示词（新建子会话时复制使用）

```text
你在 /home/deploy/projects/docmost 工作，负责 LLM Wiki 集成第 5 期「自动维护」，OpenSpec 变更名为 add-llm-wiki-auto-maintenance。只处理第 5 期，不要处理其他阶段，也不要修改原始课程页、已发布 Wiki 页面内容或既有默认问答/查询/评估行为。

开始前先完整阅读：
1. docs/llm-wiki/roadmap.md（重点：第 3、4、5、6、7、8、9、10 节，尤其第 4 节决策 3/5/7/8、第 6 节自动维护新增表、第 7 节配置、第 8 节第 5 期范围与退出条件、第 10 节语料与风险）
2. 已归档前四期：openspec/changes/archive/2026-12-25-add-readonly-link-graph/、openspec/changes/archive/2026-12-25-add-llm-wiki-core/、openspec/changes/archive/2026-12-25-add-llm-wiki-query-modes/、openspec/changes/archive/2026-12-25-add-llm-wiki-evaluation/ 下的 proposal、design、specs、tasks；主 specs：openspec/specs/llm-wiki/core/spec.md、openspec/specs/llm-wiki/publishing/spec.md、openspec/specs/llm-wiki/query/spec.md、openspec/specs/llm-wiki/evaluation/spec.md，以及 openspec/specs/ai-assistant/retrieval/spec.md、openspec/specs/ai-assistant/chat/spec.md、openspec/specs/document-links/spec.md、openspec/specs/mcp-service/spec.md
3. 现有实现：ai-service/app/main.py（lifespan 后台任务、/ai/healthz、Wiki 管理接口）、wiki/{service,store,publisher,generator,query,rules,render,schema,sources,cli}.py、wiki/evaluation/*、config.py、rag/*、agent/*、permissions.py、links.py、observability.py，以及 deploy/.env.example、deploy/docker-compose.yml、deploy/README.md、deploy/OPS.md、docs/llm-wiki/evaluation.md
4. 现有测试：ai-service/tests/*（重点 test_wiki_phase2.py、test_wiki_publish.py、test_wiki_query.py、test_wiki_evaluation*.py、test_chat_endpoints.py、test_agent_*.py）与 mcp-service/tests/*；验收记录示例：artifacts/acceptance/llm-wiki-evaluation.json 等

第 5 期目标（详见 roadmap「第 5 期：自动维护」及原文档阶段 9；如原开发文档可访问，仅可核对行为口径，不复用远端 plus6 的实现、代码或数据）：
- 调度器与启用边界：自动维护默认关闭；仅当 LLM_WIKI_ENABLED 与 LLM_WIKI_AUTO_MAINTENANCE 同时开启时运行（规划阶段确认并写明总开关兼容边界），启用后立即执行一轮，之后每 LLM_WIKI_SCAN_INTERVAL（默认 900 秒）扫描；夜间 lint/dream 按 LLM_WIKI_LINT_INTERVAL / LLM_WIKI_DREAM_INTERVAL（默认 86400 秒）轮转。无变更周期不得调用 LLM（调用次数必须为 0）；后台任务失败必须隔离、可重试并暴露健康状态，不得阻塞问答服务；lifespan 退出时正确取消任务。默认关闭时不得启动实际维护写入或改变现有启动路径。
- 变更账本与水位线：检测源页新增/改写/删除（与规范页决定、链接图、现有 wiki_source_pages 水位线衔接），入队并持久化到 wiki_pending_changes；状态覆盖 pending/applying/failed，支持最大重试次数、超时回收（stale seconds）、暂停类型（如 human_conflict 或等待人工）、队列上限与防抖；每轮产出结构化 cycle_report 并保留可追踪的 cycle 记录（wiki_cycles、wiki_jobs 等）。规划阶段明确水位线推进、去重/幂等、并发/锁、事务边界与失败重试不重复调用 LLM、不重复发布的方案。
- 自动补齐「第 N 章」来源摘要：在 LLM_WIKI_AUTO_BACKFILL_CHAPTERS 开启时为缺失的“第 N 章”来源页自动创建/更新来源摘要草稿，遵守六类页面规则、逐字引用校验与来源数量限制；按输入指纹/来源水位线去重，已处理或未变更项不重复调用 LLM。
- 自动主题发现：在 LLM_WIKI_AUTO_TOPIC_DISCOVERY 开启时发现 entity/concept/comparison 主题并生成草稿；按标题/别名/反向对比（A vs B 与 B vs A）去重；输入指纹须包含提示词 hash 与相关源页内容指纹；同一输入成功后不得重复调用 LLM；发现主题与现有页面、规范/归档分类及队列状态保持一致，并记录到 wiki_topics（或设计约定的表）。
- organizer 只输出建议：在 LLM_WIKI_ORGANIZER_ENABLED 开启时输出合并、冲突、重定向、索引一致性等建议；organizer MUST NOT 自动应用任何建议；受控 apply 必须经过人工批准，并走现有审计、发布门与回滚机制，默认关闭。
- 自动发布保护不变：自动维护产生的草稿仅在全部校验（页面规则、逐字引用、密钥扫描、来源数量、链接可解析等）通过且 LLM_WIKI_AUTO_PUBLISH=true 时才可自动发布；必须保留写前快照、human_conflict 跳过、人工编辑页不可覆盖（human_edited/human_conflict 保护）、可回滚与周期调用/token 预算上限。自动发布关闭时只保留草稿等待人工审阅批准；人工编辑页或冲突页必须跳过并记录原因，不能自动改写。
- 观测与运维：/ai/healthz 增加自动维护状态与最近 cycle_report（启用状态、当前/最近周期、队列与失败计数、暂停/超时/重试、LLM 调用与预算、是否发生自动发布、脱敏错误），保持现有 /health、/ai/health、llm_wiki、wiki_query、wiki 审计与评估字段兼容；CLI/管理接口如需新增操作，应遵循现有管理员权限并支持显式人工批准；所有错误与日志脱敏。
- 评论软边：LLM_WIKI_COMMENTS_ENABLED 保持默认关闭，不改默认行为；是否在本阶段实现软边实验由规划阶段明确并说明，默认不启用。
- 配置/文档/测试：所有新增或使用开关默认关闭/安全零值；更新 deploy/.env.example、deploy/docker-compose.yml、deploy/README.md、deploy/OPS.md 与 docs/llm-wiki/ 对应运行手册（调度机制、状态机、人工批准流程、排障与关闭方式）；单测全部使用假 LLM、内存 store 与固定快照/时间，覆盖启用后立即一轮、900 秒扫描、夜间 lint/dream 轮转、无变更零 LLM 调用、重试/超时/队列上限/暂停类型、章节补齐、主题去重与指纹不重复调用、organizer 仅建议且 apply 需人工批准、自动发布仅在校验全通过时发生、human_conflict/人工编辑页跳过与回滚、周期预算耗尽、cycle_report 在 /ai/healthz 可见、默认关闭无写入、无密钥/正文泄漏。

硬约束：
- 不修改 Docmost 服务端镜像，不改现有 MCP 12 个工具契约与插件说明；不引入向量数据库或重写现有 BM25；不复用远端 plus6 实例的实现、代码或数据。
- 不写原始源页或绕过发布门写已发布 Wiki 页面；自动维护只在显式开启时产生草稿或（条件满足时）发布，默认关闭；organizer 建议不得自动应用；评论软边保持默认关闭；不得改变默认查询模式、/ai/chat/SSE/会话契约或第 4 期评估工具的默认行为。
- 不把密钥、密码、真实 .env 内容、真实 API key 写入仓库、镜像、提示词、日志、测试、产物或验收文件；deploy/.env 保持 600 权限与 gitignore；所有单测使用假 LLM，不触发真实 LLM；周期预算按调用次数与 token 上限执行并记录使用。
- 先只做 OpenSpec 规划：使用 OpenSpec 工作流创建 add-llm-wiki-auto-maintenance 变更的 proposal.md、specs/**、design.md、tasks.md（含可测试的调度器/状态机/队列/预算、自动补齐/主题发现/organizer、自动发布保护、健康观测、默认关闭与验收步骤及退出条件），运行 openspec validate "add-llm-wiki-auto-maintenance" --strict 通过；更新 docs/llm-wiki/roadmap.md 变更索引（第 5 期状态为规划中，并加入本提示词路径）。规划完成后停下，向我汇报范围、关键设计决策、风险与待确认项，等我确认后再开始实施。
- 实现阶段按 tasks.md 逐项勾选，保持 ai-service 与 mcp-service 测试全绿（命令：cd ai-service && .venv/bin/python -m pytest -q 与 cd mcp-service && .venv/bin/python -m pytest -q），完成后给出测试命令与结果；生成脱敏验收记录 artifacts/acceptance/llm-wiki-auto-maintenance.json，记录真实环境未执行项与原因；不要自动归档变更，除非我明确要求。
```
