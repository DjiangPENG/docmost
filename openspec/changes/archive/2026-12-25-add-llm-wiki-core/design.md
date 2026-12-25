# Design

## Context

第 1 期已交付只读链接图、`/ai/healthz`、`app/wiki/canonical.py` 与 `app/wiki/audit.py`。ai-service 是 FastAPI 单服务，通过 `DATABASE_URL` 访问 Docmost PostgreSQL，通过 `LLM_BASE_URL` 调用 OpenAI 兼容模型；现有写入经 editing-proxy 使用管理员身份，不能用于 Wiki 发布。第 2 期需要在不改 Docmost 镜像、不改既有表与 MCP 工具契约的前提下，建立草稿数据库、确定性审计与独立的发布/回滚闭环。规格见 `specs/llm-wiki/core/spec.md` 与 `specs/llm-wiki/publishing/spec.md`。

## Goals / Non-Goals

- 目标：Wiki store、规范化源页、六类页面规则与确定性校验、结构化草稿生成与预算、管理员审阅/批准/发布/回滚、专用账号 JSON 发布与 mention 渲染、index 构建、健康与配置文档、假 LLM/假 Docmost 可重复测试。
- 非目标：第 3 期查询模式与 wiki 独立索引、第 4 期评估题集、第 5 期自动维护调度/自动发布、前端审阅 UI、向量检索；不改动现有源页或 MCP 写工具。

## Decisions

### 1. 模块划分与依赖注入

在 `ai-service/app/wiki/` 新增以下模块，保持纯函数校验与 I/O 分离：

- `schema.py`：`WIKI_SCHEMA_SQL` 与表名常量，供 `store.py` 与测试复用。
- `store.py`：`WikiStore` 协议、`MemoryWikiStore`（测试/无数据库降级）与 `PostgresWikiStore`（psycopg3，`ensure_schema()` 幂等建表，所有多表写入使用单事务）。
- `sources.py`：`SourcePage`、ProseMirror 文本/小节抽取 `extract_sections()`、`fetch_source_pages_from_db()`（只读 SELECT）、分类匹配函数。
- `rules.py`：页面类型常量、规则/密钥模式、`validate_draft()` 与 `scan_secrets()` 纯函数；`audit_draft()` 将校验结果持久化到 `wiki_citations`。
- `render.py`：`draft_to_markdown()`（导出）、`render_prosemirror()`（Docmost JSON）、`prose_signature()`（回读规范化签名）、`build_index_content()`（确定性 index）。
- `generator.py`：提示词构造、LLM JSON 解析、`GenerationBudget`、草稿规范化和 `WikiService` 的生成/修订入口。
- `publisher.py`：`DocmostWikiWriter` 协议与 `HttpDocmostWikiWriter`（专用账号 HTTP 客户端）、`WikiPublisher`（依赖排序、快照、回读、自动回滚、人工冲突、手动回滚、index 重建）。
- `service.py`：`WikiService` 编排 store、源页、校验、生成、批准与发布；提供 `health()`。
- `cli.py`：`python -m app.wiki.cli` 管理命令；所有命令通过 `Settings.from_env()` 与 `PostgresWikiStore` 构建服务。

`create_app()` 增加可选注入参数 `wiki_store`、`wiki_service`、`wiki_writer`、`wiki_source_provider`、`wiki_canonical_path`，默认从设置构建；测试可注入 `MemoryWikiStore`、假 writer 与假源页/LLM。`app.state.wiki_service` 暴露给路由与健康检查。

### 2. 数据模型（`wiki_` 前缀，只新增表）

`ensure_schema()` 只执行 `CREATE TABLE IF NOT EXISTS`，不修改既有表、不清空数据：

- `wiki_source_pages(page_id text PK, workspace_id, space_id, space_slug, title, slug_id, content_hash, source_updated_at double precision, category, processed_hash, processed_at double precision, synced_at double precision, created_at double precision)`；`category` 取值 `canonical/archived/pending_cleanup/uncategorized`；`processed_hash != content_hash` 表示有未处理变更。
- `wiki_pages(id text PK, page_type text, slug text, title text, status text, summary text, source_page_ids jsonb, meta jsonb, prompt_version text, revision integer, human_edited boolean, human_conflict boolean, docmost_page_id text, docmost_slug_id text, docmost_space_id text, approved_content_hash text, approved_at double precision, approved_by text, published_content_hash text, published_at double precision, created_at double precision, updated_at double precision)`。`status` 为 `draft/approved/published`；`revision` 每次草稿变更递增；snapshot 字段与内容签名只保存哈希，不保存正文到 revisions 之外。`slug` 在 wiki 内唯一（部分索引或应用层检查）。
- `wiki_items(wiki_page_id text REFERENCES wiki_pages(id) ON DELETE CASCADE, item_id text, position integer, section text, text text, side text, conflict_group text, PRIMARY KEY(wiki_page_id, item_id))`。
- `wiki_citations(id text PK, wiki_page_id text REFERENCES wiki_pages(id) ON DELETE CASCADE, item_id text, position integer, source_page_id text, section text, quote text, verified boolean, error text)`；审计后写 `verified/error`。
- `wiki_links(id text PK, wiki_page_id text REFERENCES wiki_pages(id) ON DELETE CASCADE, position integer, kind text, target_page_id text, target_slug text, label text, resolved boolean, error text)`。
- `wiki_revisions(id text PK, wiki_page_id text REFERENCES wiki_pages(id) ON DELETE CASCADE, event text, content_revision integer, target_revision integer, status text, before_snapshot jsonb, draft_snapshot jsonb, after_snapshot jsonb, docmost_page_id text, error text, created_by text, created_at double precision)`。`before_snapshot`/`after_snapshot` 保存 Docmost 页面 `{id,title,slugId,spaceId,content}` 或 `{"exists": false}`；`draft_snapshot` 保存完整结构化草稿，用于回滚恢复草稿状态。

存储采用“结构化行 + JSONB 快照”；MemoryWikiStore 提供与 PostgresWikiStore 同语义的方法用于单元测试。草稿正文不进 `pages`、RAG 索引、链接图或 MCP 查询，因为这些路径只读取既有表与索引。

### 3. 草稿 JSON 合约与确定性校验

LLM/导入使用同一结构化合约：`{title, slug, page_type, summary, items:[{id, section, text, side?, conflict_group?}], citations:[{item_id, source_page_id, section, quote}], links:[{kind:"wiki"|"source", target_slug?, target_page_id?, label?}], meta:{}}`。`index` 只能由构建器生成，生成/导入请求一律拒绝；未知类型同样拒绝。

规则与阻断项（所有规则均返回 `{ok, errors}`，任一不通过即 `can_publish=false`）：

- `page_type`：六类白名单；`source_summary` 必须且只能对应 1 个规范源页；`entity/concept/comparison/synthesis` 需要至少 2 个不同规范源页（来源数来自引用中属于当前规范集合的 `source_page_id`）；只有 1 个来源时草稿可保存，审计 `source_count` 不通过。
- `source_summary_structure`：使用 `source_summary` 时存在名为 `Key Takeaways` 的小节且它是正文最后一个小节；`Contradictions / Updates` 若存在/需要则位于 `Key Takeaways` 之前。
- `conflicts`：任意条目带非空 `conflict_group` 时，草稿必须包含 `Contradictions / Updates` 小节，且每个冲突组至少有两条引用分别来自至少两个不同规范来源。
- `comparison_dimensions`：固定维度列表 `定义与定位、核心机制、适用场景、优点、局限与风险、选型建议`；所有条目 `section` 必须在列表内；至少 4 个已用维度；每个已用维度 `side` 含 `left` 与 `right`；左侧与右侧条目总数分别 ≥2。
- `citation_ratio`：引用占比 = 至少有一条已校验引用的条目文本长度之和 / 全部条目文本长度之和；必须位于 `[0.10, 0.60]`（按浮点比较并容忍 1e-9）。
- `citations`：每条条目至少一条引用；引用来源必须在当前规范集合（规范决定文件加载成功且列表非空，源页存在且分类为 `canonical`）；小节名必须存在于源页抽取章节中；`quote` 去首尾空白并把连续空白折叠为单空格后，必须逐字是声明小节规范化文本的子串，且至少 8 个字符；结果 `{verified, error}` 写入 `wiki_citations`。失败原因只说明哪一项不满足，不回显整段源文。
- `secrets`：扫描标题、摘要、条目、引用、meta 序列化文本与链接标签，模式覆盖常见 API key（`sk-`、`AKIA`、`ghp_`、`xox?-`）、私钥头、`Bearer <token>` 与 `password/secret/token = value` 赋值；命中只记录位置与 `[REDACTED]`，不保存/打印命中的原文。
- `links`：`kind=wiki` 的 `target_slug` 必须对应已批准/已发布页面或同发布批次的页面（草稿审计只认已批准/已发布）；`kind=source` 的 `target_page_id` 必须在当前规范集合；无法解析标记 `resolved=false` 并记入 `error`。

`render_prosemirror()` 确定性输出：summary 段落、按条目首次出现顺序分小节输出 heading level 2 与段落；每条引用后输出引用块（引文 + 来源 mention）；`links` 输出到 `相关页面` 小节并渲染 mention；`Key Takeaways`/`Contradictions / Updates`/comparison 维度标题来自条目 section，保证导出与发布一致。`prose_signature()` 只保留节点类型、文本/mention 关键属性（`entityType/entityId/slugId/label`）与 heading level，用于忽略 Docmost 规范化产生的非语义属性差异。

### 4. 源页同步与分类

`sync_sources()` 从注入的 `source_provider`（默认 `fetch_source_pages_from_db`）读取全部未删除、非 base 页面及 ProseMirror 内容；`extract_sections` 按顶级 heading 切分，首个 heading 前文本归入 `概述`，支持 mention label 与文本节点。目标空间根页 `LLM_WIKI_ROOT_TITLE` 及其后代从源页集合排除，避免 Wiki 自身进入源。分类优先级 `canonical > archived > pending_cleanup > uncategorized`，匹配 `canonical-decisions.json` 中的列表值（同时匹配 page id 与 slug id）。同步更新指纹、分类与 `synced_at`，保留 `processed_hash`；规范决定文件缺失/无效时同步与生成均抛明确错误。生成成功后把所引用源页的 `processed_hash` 更新为当前 `content_hash`；源页指纹变化时重新变为待处理。

### 5. 生成、预算与默认关闭

`Settings` 新增所有 `LLM_WIKI_*` 字段（`LLM_WIKI_ENABLED`、查询模式默认 `off`、空间/根标题、自动能力开关全部 false、间隔/重试/任务上限默认按 roadmap、提示词版本默认 `llm-wiki-v1`、`LLM_WIKI_MAX_CALLS` 默认 10、`LLM_WIKI_MAX_TOKENS` 默认 60000）与 `DOCMOST_WIKI_EMAIL`/`DOCMOST_WIKI_PASSWORD`；布尔值兼容 `true/1/yes/on`。`WikiService` 默认关闭时在调用 LLM、写 Docmost 或变更草稿前抛出 `WikiDisabledError`；审计、导出、状态查询可读。`GenerationBudget` 在每次生成前检查调用次数上限（达到即拒绝且不发请求），响应后累计 `usage.total_tokens` 或 prompt+completion（缺失时按内容长度估算），达到上限后后续调用停止。提示词带版本号；LLM 非 JSON、缺必需字段、items/citations 结构不自洽时抛 `DraftGenerationError`，不写 store。生成与修订成功在同一事务中保存页面、条目、引用、链接、修订号与提示词版本，草稿不进入任何 Docmost 接口。

### 6. 审阅、批准与发布

- 管理员操作统一由 `WikiService` 提供，HTTP 路由置于 `/ai/wiki/...`，均依赖 `get_current_user` 且校验 `user.is_admin`；CLI 使用同一服务与 `--database-url`/`--canonical-file` 覆盖。导出 Markdown/JSON 只读；`audit` 只更新引用校验结果；`revise/import` 递增 revision、清空批准并校验结构；`approve` 重新审计，通过后写入批准人、时间与当前草稿哈希（标题+items+citations+links+meta 的规范化 SHA-256）。
- 发布要求所有页面已批准且 `approved_content_hash == 当前草稿哈希`，重新审计时把同批页面 slug 加入可用链接集合；发布前检查专用凭据。批次内按 Wiki 链接依赖拓扑排序，环报错且不写入。
- `HttpDocmostWikiWriter` 使用专用账号 `/api/auth/login` 获取会话（401 自动重登一次），通过 `/api/spaces` 与 `/api/pages/sidebar-pages` 找到目标空间内标题为根标题的顶级页作为 `Wiki 知识库` 根；根不存在时报错并提示先创建与授权。创建子页使用 `/api/pages/create`、更新使用 `/api/pages/update`、读回使用 `/api/pages/info`，请求均带 `format=json`；删除失败新建页使用 `/api/pages/delete`。mention 节点属性含 `entityType:"page"`、`entityId`（Docmost page id）、`slugId`、`label`、`creatorId`（专用账号用户 id）。所有 HTTP 错误转换为脱敏异常，不包含密码/token。
- 发布单页流程：`writer.get_page`（已有页面）→ 人工冲突检查 → 保存 `before_snapshot` → 写入 → `get_page` 读回并按 `prose_signature` 对比预期 → 成功后更新 store（status=published、docmost id/slug/space、published_content_hash、published_at）并写入成功 revision（含 before/after/draft 快照）。任何写入/读回失败：已有页面用 before 快照恢复内容与标题并读回确认，新建页面调用删除，写入失败 revision 并保持/恢复原状态；批次中此前已成功的页面按逆序尝试恢复并回到 approved。
- 人工冲突：已有页面发布或回滚前读回当前内容签名，若 `human_conflict` 已为 true 或当前签名 != `published_content_hash`，更新 store 的 `human_edited=true, human_conflict=true` 并抛 `HumanConflictError`，不写入。
- 回滚：按 `content_revision` 查找该页面最近一条成功的 publish/rollback revision，取其 `after_snapshot` 与 `draft_snapshot`；执行与发布相同的人工冲突检查、写前快照、写入与回读；成功后恢复草稿状态（页面内容、items/citations/links、title、revision 递增）并记录 event=rollback、content_revision=目标修订的 revision。失败时恢复写入前快照并记录失败。
- index：每次成功发布或回滚后调用 `build_index_content()` 读取当前所有 `published`（非 index）页面，按 slug/title 稳定排序生成仅含标题段落与 mention 节点的 ProseMirror JSON，排除 index 自身；写入 `Wiki 知识库` 根页（先读当前内容快照，签名相同则跳过写入），读回校验；失败时尝试恢复根页原内容并报错。

### 7. 健康、配置与文档

`/ai/healthz` 新增 `llm_wiki` 分节：`enabled`、`prompt_version`、`schema_ready`、`counts`（source/draft/approved/published/items/citations/links/revisions 计数）、`human_conflict`、`credentials_configured`、`last_error`（脱敏，不含正文/密钥/密码）。既有 `/health`、`/ai/health` 字段与 `/ai/healthz` 其他分节保持不变。启动时在 lifespan 中仅对 `PostgresWikiStore` 调用 `ensure_schema()`，失败捕获并记录，不阻塞应用。

`deploy/docker-compose.yml` 向 ai-service 传递所有 `LLM_WIKI_*` 与 `DOCMOST_WIKI_*` 变量；`.env.example` 增加默认关闭配置与空凭据占位；`deploy/README.md`、`deploy/OPS.md` 记录专用账号创建与最小权限、根页面要求、CLI 命令、规范页决定文件与离线快照只读挂载、回滚与排障。不写入真实密钥或 `.env`。

### 8. 测试与验收

全部单测使用假 LLM 与假 Docmost writer/假 DB 连接；覆盖幂等 schema SQL、分类与指纹、六类页面与每条校验规则边界（含 0.09/0.10/0.60/0.61）、引用逐字与错节、密钥脱敏、预算耗尽、草稿不触达索引/Docmost、导出/修订/批准哈希、发布 v1→v2→回滚 v1、回读失败自动恢复、人工冲突拒绝、index 输入顺序无关、健康分节与默认关闭。真实环境的 mention/反链演练与 Pilot A/B 只在配置了专用账号与语料的测试空间执行；条件不具备时在验收记录中明确标记 `skipped/not_executed`，不伪造结果。

## Risks / Trade-offs

- [Docmost JSON 解析会规范化节点属性导致严格字节比较失败] → 回读与人工检测使用 `prose_signature` 语义签名，保留实际读回内容在 revision 供回滚。
- [回滚需要恢复草稿结构化数据] → revision 同时保存 `draft_snapshot`，Memory/Postgres store 事务恢复页面、条目、引用与链接。
- [Wiki 链接同批次循环依赖] → 发布前拓扑排序，存在环时在任何写入前报错。
- [密钥扫描误报或回显] → 使用保守模式，只在审计中记录位置与脱敏标记，不把命中值写入数据库/日志。
- [源页与 Wiki 根页权限配置缺失] → 发布前检查凭据与根页面，错误信息指引运维配置，不退回管理员账号。
- [真实环境无课程语料] → 单元测试与假 writer 覆盖闭环；验收记录如实区分已执行与跳过项。

## Migration Plan

1. 发布新 ai-service 镜像并启动：启动时幂等创建 `wiki_*` 表，不修改既有表；若建表失败，服务照常启动，`/ai/healthz.llm_wiki.last_error` 可见。
2. 在目标实例创建专用写入账号并只授予 `general` 空间 `Wiki 知识库` 根页编辑权限；创建根页后配置 `DOCMOST_WIKI_EMAIL`/`DOCMOST_WIKI_PASSWORD`。
3. 用 `python -m app.wiki.cli sync-sources` 同步源页与规范页分类；确认决定文件有效并维护 `canonical-decisions.json`。
4. 保持所有 `LLM_WIKI_*` 默认关闭；按需在 `deploy/.env` 显式开启后先做私有测试空间 mention/发布/回滚演练，再进行 Pilot A/B。
5. 回滚：恢复上一镜像即可，`wiki_*` 表为新增表且默认无写入，不影响既有服务；如发布了 Wiki 页面，使用 CLI 回滚或按 revision 快照手工恢复，源页不会受影响。
