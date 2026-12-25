# Design

## Context

见 `proposal.md - Why`。当前实现受以下约束：

- `ai-service/app/rag/source.py` 从 Docmost 的 `pages` 表读取 `text_content` / `content` 并转成纯文本 `PageDoc`，`DocumentIndex` 在内存中维护 BM25 检索；`SearchHit` 与 `app/agent/prompt.py` 的上下文只包含命中片段本身。
- 页面正文在数据库 `pages.content` 中是 ProseMirror JSON：页面 mention 为 `type: "mention"`、`attrs.entityType: "page"`、`attrs.entityId`（页面 UUID）、`attrs.slugId`、`attrs.label`；内部页面链接为 text 节点的 `link` mark（`href` 含 `/p/<slugId>` 或 `/s/<space>/p/<slugId>`）；页面层级由 `pages.parent_page_id` 表达。
- Docmost 自带 `backlinks` 表与 `/api/pages/backlinks`（`incoming` / `outgoing`）只覆盖 mention 与内部链接，且由队列异步更新；它不包含层级关系、普通链接、悬空与零入链统计。
- `mcp-service` 只能通过 Docmost HTTP API 访问平台，不连接数据库；读工具沿用 `_call_read` 与三层令牌模型；现有 11 个工具契约不能改变。
- 本变更严格只读：不新增数据库表、不写 Docmost、不新增服务或网关路由。

## Goals / Non-Goals

**Goals:**

- 在 ai-service 内构建只读链接图，覆盖 `hierarchy`、`mention`、`link_internal`、`link_plain` 四类边及悬空/零入链统计。
- 提供新的 `/ai/healthz` 聚合健康视图，不破坏现有 `/health` 与 `/ai/health`。
- 检索结果与 AI 上下文附带权限过滤、限量去重的相关页面。
- mcp-service 新增只读 `get_page_links`，并更新插件 Skill/README。
- 提供不写库的只读审计与规范页分类基线。

**Non-Goals:**

- 不解析或存储 Wiki 草稿、页面类型规则、引用校验（属于第 2 期）。
- 不改变现有检索排序算法、切块规则与问答行为。
- 不修改 Docmost 服务端、前端或数据库结构。
- 不生成任何内容，不调用 LLM。
- 不实现 `知识地图` / 入口页等文档内容治理（运营动作）。

## Decisions

### 决策 1：链接图在 ai-service 中从 ProseMirror 内容独立构建

新增 `ai-service/app/links.py`，提供纯函数与 `LinkGraph`：

- 输入为只读查询得到的页面行（`id`、`title`、`slug_id`、`parent_page_id`、`space_id`、`space_slug`、`workspace_id`、`content` JSON、`deleted_at is null`）。
- `hierarchy`：`parent_page_id` 指向的父页 → 子页；父页或子页缺失/已删除时计入悬空。
- `mention`：遍历文档节点，`type == "mention"` 且 `attrs.entityType == "page"` 生成一条边；目标优先取 `entityId`，否则按 `slugId` 解析；忽略用户 mention、header 等非页面 mention；自引用不计边。
- `link_internal`：text 节点的 `link` mark `href` 匹配 `/p/<slugId>` 或 `/s/<space>/p/<slugId>` 时抽取 slugId 并解析目标页；无法解析的目标保留原始 slug 并计入 `dangling`。
- `link_plain`：其余 `http(s)` 外部链接记为普通链接，目标为空，不计入 `dangling`。
- 边按 `(source, kind, target 或 target_slug, raw)` 去重；统计 `pages`（非删除页面数）、`edges`（四类边总数）、`by_kind`、`dangling`（指向页面但无法解析的悬挂边去重后的目标数）、`zero_incoming`（没有任何入链的页面数）。解析异常按页面隔离，不使整张图失败。
- 替代方案：直接读 `backlinks` 表或调 Docmost API。`backlinks` 缺少层级/普通链接且异步滞后；MCP 无数据库访问。选在 ai-service 解析内容，便于后续 Wiki 阶段复用同一图。

### 决策 2：链接图与索引共用刷新节奏但故障隔离

- 在 `create_app` 的 app state 中增加 `link_graph`（含空图与错误状态）。
- 在现有 `refresh_index` 流程中，分别用 `try/except` 刷新文档索引和链接图；链接图失败时保留上一版图并记录 `last_error`，索引与问答照常工作。
- 缓存 TTL 与索引一致（默认 120 秒），`POST /ai/index/refresh` 强制刷新两者；启动时预热。
- 相关页面查询 `related(page_id, allowed_page_ids, limit)` 在读取时用 `allowed_page_ids_for_user` 结果过滤（管理员 `None` 表示不限制），按入链/出链与 `hierarchy`、`mention`、`link_internal` 顺序稳定排序并去重，默认每个命中最多 5 个相关页。

### 决策 3：新增 `/ai/healthz`，保留旧健康接口

- `/ai/healthz` 返回聚合视图：`ok`、`built`、`chunks`、`index`（`ready`/`pages`/`chunks`/`error`）、`links`（`pages`/`edges`/`by_kind`/`dangling`/`zero_incoming`/`error`/`updated_at`）、`wiki`（规范页决定文件 `loaded`/`confirmed_at`/`counts`/`error`）与 `langfuse` 健康。
- 服务存活时始终返回 HTTP 200；索引或链接图失败只在对应分节暴露错误，不抛 5xx。
- 现有 `/health` 与 `/ai/health` 的字段与行为保持不变，避免影响既有调用方与测试。
- `/ai/healthz` 位于既有 `/ai/` 网关前缀下，无需修改 Nginx。

### 决策 4：相关页面作为检索命中的附加字段

- `SearchHit` 增加 `related: list[dict]`（字段为 `page_id`、`title`、`url`、`relation`、`kind`）；`to_source()` 在非空时输出 `related`，为空时保持原有键集合以兼容现有调用方。
- `DocumentIndex.search` 接收可选的相关页面提供器，为本地与原生搜索命中的页面统一附加相关页面；`build_context_block` 在每个命中片段后追加一行「相关页面：标题 (链接)」，无相关页面时不追加。
- `search_docs` 工具直接返回 `hit.to_source()`，因此自动携带相关页面；不改工具参数与名称。
- 替代方案：让模型单独调用 `get_page_links` 工具获取链接。把相关页面直接并入检索上下文可减少工具轮次，且与「检索层读懂页面链接」的要求一致。

### 决策 5：MCP `get_page_links` 基于 Docmost API 实现

- `mcp-service/app/docmost.py` 新增 `get_page_links(page_id, session_token)`：
  - 调用 `/api/pages/info`（`format: "json"`）读取页面并验证访问权限，得到标题、`spaceId`、`parentPageId`、`slugId` 与正文 JSON。
  - 调用 `/api/pages/backlinks` 分别取 `incoming` 与 `outgoing`（每方向默认上限 50），解析返回页面条目。
  - 出链类型从当前页正文 JSON 解析（`mention` / `link_internal` / `link_plain`）；入链类型对返回的来源页按上限逐个读取正文 JSON 做尽力分类，失败或未匹配时标为 `unknown`；层级关系由 `parentPageId` 与 `sidebar-pages` 中的子页补充，标为 `hierarchy`。
  - 返回 `{"page_id", "title", "incoming": [...], "outgoing": [...]}`，条目含 `page_id`、`title`、`slug_id`、`url`、`kind`。
- `McpTools` 增加 `get_page_links` 方法，通过 `_call_read` 调用，沿用现有只读令牌/个人令牌与 Docmost 权限校验；`server.py` 注册同名只读工具；`READ_TOOL_NAMES` 增加该名称，工具总数 11 → 12。
- 替代方案：由 mcp-service 调 ai-service 的链接图接口。需要新增跨服务地址、鉴权与故障处理，且 ai-service 目前不对外暴露内部 API；MCP 走 Docmost API 与现有 5 个读工具保持一致。
- 插件 `SKILL.md`、插件 README 与 `mcp-service/README.md` 更新为 12 个工具并说明 `get_page_links` 的参数、只读属性与返回结构。

### 决策 6：只读审计与规范页决定文件

- 新增 `ai-service/app/wiki/` 包：`canonical.py` 加载 `app/wiki/data/canonical-decisions.json`（结构 `{space, confirmed_at, canonical, archived, pending_cleanup}`，缺失或格式无效时返回错误标记而非抛错）；`audit.py` 提供命令行入口 `python -m app.wiki.audit`，只执行 `SELECT`，输出 JSON/文本报告：页面数、总字数、空页、重复候选（标题归一化相同或正文哈希相同）、链接图统计与规范页分类状态。
- 规范页决定文件缺失时审计仍正常输出，并标记 `missing`/`invalid`；`/ai/healthz` 的 `wiki` 分节展示 `loaded`、`confirmed_at`、`counts` 与 `error`。
- 审计不写日志正文、不打印页面内容；测试断言 `pages` 的 `updated_at`/内容不变且没有写查询。
- 规范页决定文件随镜像打包，运维可通过 compose 只读挂载覆盖，无需重建镜像。

### 决策 7：测试与验收

- 假数据使用 ProseMirror JSON 构造四类链接、自引用、非页面 mention、悬空链接与零入链场景；权限过滤用 `allowed_page_ids` 集合与 `None` 两种输入测试。
- MCP 测试用假 `DocmostClient` 或 httpx mock 覆盖页面不存在、权限拒绝（403）、只读令牌调用与正常入链/出链返回；工具清单测试更新为 12 个读 6 个。
- 审计测试在临时/假数据库连接上验证只读查询与报告字段；`/ai/healthz` 测试覆盖成功、索引失败、链接图失败与决定文件缺失。

## Risks / Trade-offs

- [ProseMirror 结构变体导致漏抽] → 解析器对未知节点容错并保留原始 href/slug 兜底，使用真实导出内容补充测试样例。
- [每次刷新多一次全表内容读取] → 当前规模（数百页）可接受；与索引刷新同节奏、120 秒缓存；后续可合并为一次快照读取。
- [MCP 逐页读取来源页做类型分类的延迟] → 入链分类限制上限并设置超时，失败降级为 `unknown`，不影响入链/出链列表返回。
- [相关页面增加上下文长度] → 每个命中最多 5 个相关页、每页仅标题与链接一行，保持简短。
- [决定文件随镜像更新需重新构建] → 支持 compose 只读挂载覆盖路径；缺失时审计与健康接口降级不失败。
- [只读约束被绕过] → 本变更所有模块不含写 SQL/写 API 调用；测试验证审计与链接图刷新后页面内容与更新时间不变。

## Migration Plan

1. 构建并发布新的 ai-service 与 mcp-service 镜像；无数据库迁移、无新增必需环境变量、无 Nginx 变更。
2. 部署后验证 `/ai/healthz` 返回 `links` 与 `wiki` 分节、MCP 工具列表为 12 个、普通检索回答行为不变。
3. 在目标实例补充 `canonical-decisions.json`（可挂载）并按需执行只读审计。
4. 回滚：重新发布上一标签镜像即可；本变更不产生持久化数据，无需数据回滚。新增 MCP 工具为向后兼容的增量能力。
