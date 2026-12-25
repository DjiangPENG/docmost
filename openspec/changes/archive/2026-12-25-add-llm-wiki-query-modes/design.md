# Design: add-llm-wiki-query-modes

## Context

前两期已交付只读链接图与 `llm-wiki` 核心/发布闭环：`wiki_*` 表保存草稿、审阅与发布状态，已发布 Wiki 页面写入 Docmost 专用 `Wiki 知识库` 子树。当前 `ai-service` 只有源文档 BM25 索引，`/ai/chat` 初始检索与 `search_docs` 工具直接调用 `DocumentIndex.search`，提示词只有单一「检索到的文档片段」分区。第 3 期在不改变默认配置与源 BM25 架构的前提下，增加查询模式路由、独立 Wiki BM25 索引、权限与草稿隔离、来源分区和健康暴露。

## Goals / Non-Goals

**Goals**

- 实现 `off`、`prefer`、`wiki_only`、`fallback` 四种查询模式，默认 `off`，仅在 `LLM_WIKI_ENABLED=true` 时生效。
- 独立索引已发布 Wiki 页面，复用现有 chunker、tokenizer、`Retriever`、`DocumentIndex` 与 120 秒增量刷新，不引入向量库。
- 权限过滤同时作用于 Wiki 索引与源检索；草稿/未发布页面永不进入搜索、答案、来源或工具结果。
- `prefer` 先给 Wiki 整理内容，再附排除 Wiki 子树的源文档片段；`fallback` 命中 Wiki 时用 Wiki，否则回退源检索；`wiki_only` 只查 Wiki 并标明实验用途。
- `/ai/chat` 初始检索和 `search_docs` 使用同一模式与同一权限上下文；保持 SSE 事件和现有来源结构兼容。
- `/ai/healthz` 新增顶层 `wiki_query` 健康分节；更新部署文档与示例，移除“预留查询模式”的过时描述。

**Non-Goals**

- 不修改 Docmost 服务端镜像、MCP 12 个工具契约、插件说明、数据库表结构或发布链。
- 不写源页面或已发布 Wiki 页面；不新增生成、审阅、发布、自动维护、自动主题发现或 organizer/评论能力。
- 不复用 plus6 远端代码/数据；不引入向量数据库或重写现有 BM25。
- 不改变 `off` 模式的检索排序、提示词文本、来源键集合与 SSE 契约。

## Decisions

### 1. 模式解析与兼容边界

- 在 `ai-service/app/wiki/query.py` 定义 `QUERY_MODES = ("off", "prefer", "wiki_only", "fallback")`、`normalize_query_mode(raw)`（`strip().lower()` 后合法才接受，其余返回 `off`）与 `effective_query_mode(settings)`（`llm_wiki_enabled` 为假时返回 `off`，否则返回规范化模式）。
- **兼容边界（明确决策）**：`LLM_WIKI_ENABLED=true` 且 `LLM_WIKI_QUERY_MODE=off` 仍作为 `off` 处理——不查询 Wiki 索引、不刷新 Wiki 索引，源索引保持既有全量构建（不排除 `Wiki 知识库` 子树），提示词/来源/SSE 与变更前一致。只有有效模式属于 `prefer`/`fallback`/`wiki_only` 时，才启用源索引排除与 Wiki 查询。
- `LLM_WIKI_QUERY_MODE` 不新增环境变量；`config.py` 继续读取原始值，由查询层统一规范化，健康状态同时展示 `configured_mode`（规范化值）与 `effective_mode`（受总开关约束）。
- `wiki_only` 是实验对照模式：健康 `experimental=true`，部署文档与提示词标明其仅用于实验对比。

### 2. 独立 Wiki 索引

- 新增 `WikiIndex`（`wiki/query.py`），内部持有一个独立的 `DocumentIndex`，不与 `app.state.index` 混用页面或块。
- 数据源：通过注入的 `fetch_published: Callable[[], list[WikiPage]]` 读取 `wiki_store.list_pages(status="published")`；只接收 `status == "published"` 的页面，草稿、已批准未发布、已归档和未知状态全部过滤掉。
- 页面转换：
  - `PageDoc.id` 使用 `docmost_page_id`（缺失时回退 `wiki page.id`），保证普通用户权限过滤与 Docmost 页面 ID 对齐；另存 `wiki_page_id`（`wiki page.id`）与 `page_type`。
  - `title` 使用 Wiki 页面标题。
  - `content` 使用确定性文本构造器：摘要、分区小标题与条目（保留 `side` 前缀）、引用及来源标题/编号、相关页面标题；不重复输出顶层 `# title`，避免 chunker 产生重复标题路径；`index` 类型页面输出标题与分区摘要的确定性文本。
  - `url` 使用 `/s/{llm_wiki_space}/p/{docmost_slug_id or docmost_page_id or slug}`，保证可跳转；缺失时仍保留可识别路径。
  - `updated_at` 使用 `published_at`，缺失回退 `updated_at`。
- 检索结果后处理：根据 `page_id` 映射回 `WikiPage` 元数据，构造 `SearchHit(source="wiki", page_type=..., wiki_page_id=...)`；分块、分词、BM25 打分、每页上限、去重完全复用现有实现。
- 刷新：复用 `DocumentIndex` 的 120 秒 TTL / 增量刷新；`refresh(fetch_published, force)` 异常隔离并记录脱敏错误，不阻塞源索引和服务。刷新仅在 `effective_mode != "off"` 时执行（默认关闭或 `enabled=true + off` 都不读取 Wiki 页面）。
- 不新增表，不调用写入 API，不写 Docmost。

### 3. 查询路由

新增 `WikiQueryService`（`wiki/query.py`），持有 `settings`、源 `DocumentIndex` 与可选 `WikiIndex`，提供：

```python
search(query, *, top_k=8, allowed_page_ids=None, related_provider=None) -> list[SearchHit]
```

- `mode` 由 `effective_query_mode(settings)` 在构造时确定；同一请求内所有入口读取同一服务实例，避免模式漂移。
- `off`：直接调用现有 `source_index.search(query, top_k=top_k, allowed_page_ids=..., related_provider=...)`，不触碰 Wiki 索引，保持既有调用与返回完全一致。
- `prefer`：
  - `wiki_limit = max(1, top_k // 2)`（默认 top_k=8 时为 4），先检索 Wiki 至多 `wiki_limit` 条。
  - 再检索源索引至多 `top_k` 条（源索引已在构建时排除 `Wiki 知识库` 子树），取前 `top_k - len(wiki_hits)` 条补齐。
  - 合并顺序始终为 Wiki 命中在前、源片段在后；若 Wiki 不足或为空，源侧补足剩余名额；若源侧为空，仍返回 Wiki 命中。不是二选一。
- `wiki_only`：只检索 Wiki 至多 `top_k` 条，不调用源检索；无命中走既有空结果/不足回复路径。
- `fallback`：先检索 Wiki 至多 `top_k` 条；非空则直接返回；为空（无命中或索引不可用）则回退到排除 Wiki 子树的源检索至多 `top_k` 条。
- 权限：调用方传入当前请求的 `allowed_page_ids`（管理员为 `None`，普通用户为 `permissions.py` 返回的 Docmost 页面 ID 集合），同时传给 Wiki 索引与源索引的 `search`；草稿从未进入 Wiki 索引，因此不可能通过任何模式返回。
- `related_provider` 同时应用于 Wiki 与源命中；Wiki 页面 `page_id` 对齐 Docmost 页面 ID，使链接图/相关页面增强不会越权返回不可见页面。
- Wiki 索引检索异常：在 `WikiQueryService` 内捕获并记录到索引健康状态，按该模式降级（`prefer` 仅返回源片段，`fallback` 回退源检索，`wiki_only` 返回空）；`off` 不涉及。
- 源索引排除实现：扩展 `rag/source.py` 的 `fetch_pages_from_db(database_url, exclude_wiki=None)`，只读 SELECT 额外读取 `parent_page_id`，在 Python 复用与 `wiki/sources.exclude_wiki_subtree` 一致的“目标空间内精确标题根页面 + 递归后代”过滤；`exclude_wiki` 为 `None` 时结果与现有 SQL 完全一致。`off` 路径继续以单参数 `fetch_pages_from_db(url)` 调用，兼容现有 monkeypatch 测试。`links.py` 的链接图刷新不在本期变更范围内。
- 刷新接线：`refresh_index(force)` 分别刷新源索引、链接图和（有效模式非 `off` 时）Wiki 索引，各自异常隔离并记录；`/ai/index/refresh` 保留原响应字段并追加 `wiki_query` 索引状态；Wiki 发布/回滚成功后触发 Wiki 索引强制刷新且失败不影响发布结果；lifespan 在 Wiki 存储可用后执行同等刷新。

### 4. 上下文、来源与提示词

- `SearchHit` 增加可选字段 `page_type: str = ""`、`wiki_page_id: str = ""`；Wiki 命中固定 `source="wiki"`，源本地/原生命中维持 `"local"`/`"native"`。
- `SearchHit.to_source()`：
  - Wiki 命中返回 `{page_id, title, section_path, url, source: "wiki", page_type, wiki_page_id}`，可附带 `related`（非空时）。
  - 源命中返回既有键集合 `{page_id, title, section_path, url}`（非空 `related` 保持现状），不增加新键，`off` 模式 100% 兼容前端与现有测试。
- `build_context_block(hits, page_context, query_mode="off")`：
  - `off`：保持现有 `检索到的文档片段:`、`[1]`、相关页面行等格式完全不变。
  - 非 `off`：按来源分区——Wiki 命中在 `Wiki 整理内容（优先参考）:` 下用 `[W1]` 等编号；源命中在 `原始文档片段:` 下用 `[D1]` 等编号；各自保留相关页面行。仅有其中一类时只输出对应分区。
- 系统提示词：`off` 保持原 `SYSTEM_PROMPT` 不变；非 `off` 追加短指令，要求优先参考 Wiki 整理内容、明确区分 Wiki 与原始文档引用来源、源片段引用保持原文依据；`wiki_only` 额外注明这是实验对照模式且当前只有 Wiki 结果。`build_messages`/`compose_answer` 透传 `query_mode`，不改变 SSE 协议与 500 字截断/空结果语义。
- `/ai/chat`：在 worker 开始前确定一次 `query_mode`，初始检索与 `search_docs` 处理器都调用同一个 `WikiQueryService.search`，并复用同一 `allowed_page_ids`、`related_provider`、`top_k` 语义；`compose_answer`/`build_messages` 使用同一模式。`page_context` 无命中分支、工具循环和 SSE 事件保持不变。

### 5. 健康与配置文档

- `/ai/healthz` 新增顶层键 `wiki_query`：

```json
{
  "configured_mode": "off|prefer|wiki_only|fallback",
  "effective_mode": "off|prefer|wiki_only|fallback",
  "experimental": false,
  "source_excludes_wiki": false,
  "index": {"ready": false, "pages": 0, "chunks": 0, "error": ""}
}
```

- 既有顶层 `wiki`（Phase 1 规范页审计）、`llm_wiki`（Phase 2 健康，字段集合保持不变）、`index`、`links`、`llm`、`langfuse` 以及 `/health`、`/ai/health` 契约不变。
- `index.ready` 表示 Wiki 索引最近一次刷新/使用是否可用；有效模式为 `off` 时不做 Wiki 刷新，保持 `ready=false, pages=0, chunks=0, error=""`；错误文本使用现有脱敏机制（含配置中的密钥/密码）并截断，不包含草稿正文、引用原文、令牌或密码。
- 部署配置：
  - `deploy/.env.example`：更新 `LLM_WIKI_QUERY_MODE` 注释，列出四模式、默认 `off`、`wiki_only` 为实验对照、仅 `LLM_WIKI_ENABLED=true` 生效；不出现真实值。
  - `deploy/docker-compose.yml`：保留 `${LLM_WIKI_QUERY_MODE:-off}` 透传，必要时补充同口径说明。
  - `deploy/README.md`：替换“预留查询模式，第 2 期保持 off”为四模式语义、`prefer`/`fallback` 源索引排除 Wiki 子树、`wiki_only` 实验用途与默认值说明。
  - `deploy/OPS.md`：补充切换模式步骤（改 `.env` → 重建/重启 `ai-service` → 触发或等待索引刷新）、`/ai/healthz.wiki_query` 字段说明、常见排障（Wiki 索引 `ready=false`、源索引未排除 Wiki 子树、权限过滤、发布后刷新）及 `off` 回退方式；不写真实密钥或 `.env` 内容。

### 6. 测试策略

全部使用假 LLM 与内存 `MemoryWikiStore`/伪造 fetch 函数，不触发真实 LLM 或远端服务。

- 模式：默认值、合法四值、大小写/空白规范化、未知值回退、`enabled=false` 强制 `off`、`enabled=true + off` 兼容边界。
- Wiki 索引：仅 published 入索引（draft/approved/archived 不可搜）、草稿标题/正文/引用不出现、复用现有 BM25 命中与分块、TTL/强制刷新、刷新/检索异常隔离与脱敏、健康统计。
- 路由：`off` 委派完全一致；`prefer` 两侧合并且 Wiki 在前、配额与单侧为空补足；`wiki_only` 无源结果且实验标识；`fallback` 命中用 Wiki、未命中回退源；权限过滤同时作用于两侧；草稿不可见。
- 集成：`create_app` 下 `/ai/chat` 初始上下文与 `search_docs` 结果同源同序；提示词双分区与 `off` 旧格式快照；`to_source` 键集合；SSE 事件与既有测试保持；源 `fetch_pages_from_db` 排除子树且 SQL 只读、`off` 单参数调用兼容；`/ai/index/refresh`、发布/回滚触发刷新、`/ai/healthz.wiki_query` 字段与既有字段不变。
- 文档：断言部署文档不再包含“预留查询模式”，包含四模式与 `wiki_only` 实验说明，且示例配置默认 `off`。
- 回归：运行 `ai-service` 与 `mcp-service` 全量 pytest，记录结果到验收记录（不包含任何密钥）。

## Risks / Trade-offs

- **BM25 语义召回有限**：Wiki 与源检索都依赖关键词/双字分词，`prefer` 可能召回较少；保持现有检索器，不引入向量库是本期约束，`wiki_only` 因此标为实验。
- **权限与发布页一致性**：普通用户权限过滤依赖 Wiki 页面 `docmost_page_id`；已发布但缺少 Docmost 页面映射的 Wiki 页对非管理员不可见，这是安全优先的预期行为。
- **刷新延迟与模式切换**：Wiki 索引 120 秒 TTL，发布/回滚后会强制刷新；若运行中修改环境变量，需要重启 `ai-service` 并等待/触发刷新。已在运维文档说明。
- **`prefer` 配额**：Wiki 命中占用最多一半名额，源片段可能少于无 Wiki 时；确保两侧存在时均保留代表性结果，配额为设计决策，可在确认阶段调整。
- **源索引排除依赖配置标题**：根标题使用 `LLM_WIKI_ROOT_TITLE` 与目标空间匹配，若实际根页标题不一致则排除不到；文档要求与发布配置保持一致，健康暴露 `source_excludes_wiki`。
- **提示词长度增加**：双分区与说明会占用上下文，但 `top_k` 仍受默认上限约束，不新增无限拼接。
- **测试兼容**：现有测试对 `off` 提示词、来源键集合、`/health`、`/ai/health`、`llm_wiki` 字段做了精确断言；实现必须严格保持这些路径不变。

## Migration / Rollback

- 无数据库迁移与破坏性配置变更；默认 `LLM_WIKI_ENABLED=false`、`LLM_WIKI_QUERY_MODE=off` 时直接部署即保持原行为。
- 启用顺序：先完成发布闭环并确认已发布 Wiki 页面 → 设置 `LLM_WIKI_ENABLED=true` → 选择 `fallback` 或 `prefer` → 重启 `ai-service` 并检查 `/ai/healthz.wiki_query` → 需要实验对照时再使用 `wiki_only`。
- 回滚：将 `LLM_WIKI_QUERY_MODE` 改回 `off` 并重启即可恢复既有源检索与提示词；如 Wiki 索引异常可先回退 `off`，源检索保持可用。
- 无自动归档与自动发布行为；本变更在实现完成并经用户确认后才进入归档流程。
