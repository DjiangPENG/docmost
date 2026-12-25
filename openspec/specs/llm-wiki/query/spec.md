# llm-wiki/query Specification

## Purpose

定义 LLM Wiki 查询模式与独立 Wiki 检索索引：在保持默认关闭与既有检索兼容的前提下，让已发布 Wiki 整理内容按配置参与问答检索，并确保草稿隔离、权限过滤、来源可区分与健康状态可见。

## Requirements

### Requirement: 查询模式配置与生效边界
系统 SHALL 支持 `LLM_WIKI_QUERY_MODE` 取值为 `off`、`prefer`、`wiki_only`、`fallback`，默认 `off`；仅当 `LLM_WIKI_ENABLED=true` 且模式非 `off` 时查询模式生效，非法配置值 MUST 安全回退为 `off`。`LLM_WIKI_ENABLED=true` 且模式为 `off` 时，源索引构建、检索结果与问答行为 MUST 与既有系统一致。

#### Scenario: 默认配置保持兼容
- **WHEN** 使用默认配置（`LLM_WIKI_ENABLED=false`、`LLM_WIKI_QUERY_MODE=off`）发起检索或问答
- **THEN** 系统只使用现有源文档索引且源索引不排除 Wiki 子树，检索结果、提示词与 SSE 事件与变更前一致

#### Scenario: 总开关关闭或非法模式回退
- **WHEN** `LLM_WIKI_ENABLED=false` 时模式配置为 `prefer`，或模式配置为未知值
- **THEN** 生效模式为 `off`，系统不查询 Wiki 索引并按现有源检索行为执行

#### Scenario: 启用 Wiki 但查询关闭的兼容边界
- **WHEN** `LLM_WIKI_ENABLED=true` 且 `LLM_WIKI_QUERY_MODE=off`
- **THEN** 系统不查询 Wiki 索引且源索引保持既有全量构建方式，不引入查询行为变化

#### Scenario: wiki_only 标明实验用途
- **WHEN** 生效模式为 `wiki_only`
- **THEN** 健康状态标记 `experimental=true`，文档与提示词明确说明 `wiki_only` 仅用于实验对照

### Requirement: 独立 Wiki BM25 索引与草稿隔离
系统 SHALL 建立独立于源文档索引的 Wiki BM25 索引，复用现有切块、分词、检索与 120 秒增量刷新机制；索引 MUST 只包含 `status=published` 的 Wiki 页面，草稿、已批准未发布、已归档及未发布页面 MUST NOT 进入任何检索索引或被搜索返回；索引刷新失败 MUST NOT 阻塞服务且错误在健康状态暴露。

#### Scenario: 仅索引已发布 Wiki 页面
- **WHEN** Wiki store 中同时存在草稿、已批准、已发布与已归档页面并构建 Wiki 索引
- **THEN** 只有已发布页面产生 Wiki 命中，草稿或未发布页面的标题、正文、引用均不可被检索

#### Scenario: Wiki 索引与源索引相互隔离
- **WHEN** 查询模式生效并刷新索引
- **THEN** 已发布 Wiki 页面只进入 Wiki 索引，源索引在非 `off` 模式下排除 `Wiki 知识库` 子树；草稿不写入 Docmost、不进入链接图与任何索引

#### Scenario: Wiki 索引失败不影响服务
- **WHEN** Wiki 索引拉取已发布页面或构建索引时发生错误
- **THEN** 服务与源检索仍可用，`/ai/healthz.wiki_query.index` 暴露就绪状态与脱敏错误，不泄露页面正文或密钥

### Requirement: 四种查询模式路由
系统 SHALL 按生效模式执行检索：`off` 只检索源索引；`prefer` 先返回 Wiki 整理内容再返回排除 Wiki 子树的源文档片段；`wiki_only` 只返回 Wiki 命中；`fallback` 在 Wiki 有命中时返回 Wiki 命中，Wiki 无命中时回退到排除 Wiki 子树的源检索。`prefer` MUST NOT 在 Wiki 或源侧一侧有结果时丢弃另一侧结果，且在容量受限时按固定配额保证两侧优先保留。

#### Scenario: prefer 同时返回两侧内容
- **WHEN** 生效模式为 `prefer` 且同一查询在 Wiki 索引与源索引均有命中
- **THEN** 返回结果先列出 Wiki 整理内容，再列出源文档片段，且源检索已排除 Wiki 子树

#### Scenario: prefer 配额与空侧回退
- **WHEN** `prefer` 模式下 Wiki 命中数量不足或源侧无命中
- **THEN** 结果数量不超过检索上限，有结果的一侧补足剩余名额，Wiki 结果始终排在源结果之前

#### Scenario: wiki_only 只返回 Wiki
- **WHEN** 生效模式为 `wiki_only` 且存在源文档命中
- **THEN** 系统只检索并返回 Wiki 索引结果，不返回源文档片段；无 Wiki 命中时返回无结果

#### Scenario: fallback 命中与回退
- **WHEN** 生效模式为 `fallback`
- **THEN** Wiki 有命中时只返回 Wiki 结果；Wiki 无命中时回退到排除 Wiki 子树的源检索并返回源结果

### Requirement: 权限过滤、草稿隔离与来源可追溯
系统 SHALL 将当前用户在 Docmost 中的页面访问权限同时应用于 Wiki 索引与源检索（管理员不限制，普通用户仅返回可访问页面）；Wiki 命中 MUST 携带来源类型、Wiki 页面类型与页面标识/可跳转链接，源检索命中保持既有来源结构兼容；上下文与工具结果 MUST 清晰区分 Wiki 整理内容与原始文档片段，草稿与非已发布内容 MUST NOT 出现在答案、来源或工具结果中。

#### Scenario: 普通用户 Wiki 权限过滤
- **WHEN** 普通用户查询命中其无权访问的已发布 Wiki 页面
- **THEN** 结果不返回该页面及其标题、链接或正文，拥有权限的页面正常返回

#### Scenario: 来源类型可区分
- **WHEN** 回答或 `search_docs` 工具结果包含 Wiki 命中
- **THEN** 该来源包含 `source=wiki`、`page_type` 与 Wiki 页面标识/链接；源文档片段保持原有来源键集合

#### Scenario: 上下文分区与引用可追溯
- **WHEN** 生效模式为非 `off` 且同时存在 Wiki 与源文档命中
- **THEN** 提示词上下文分别用独立小节呈现「Wiki 整理内容」与「原始文档片段」，并指示模型区分引用来源；无 Wiki 命中时保持清晰来源标注且 `off` 模式提示词格式不变

### Requirement: 对话与工具使用一致的查询模式
系统 SHALL 让 `/ai/chat` 的初始检索与 Agent `search_docs` 工具调用共享同一生效查询模式、同一权限过滤与同一检索路由，避免同一请求内不同入口行为不一致；SSE 事件类型、会话恢复与重新生成契约 MUST 保持兼容。

#### Scenario: 初始检索与 search_docs 一致
- **WHEN** 生效模式为 `prefer` 或 `fallback` 时用户发起问答且模型调用 `search_docs`
- **THEN** 初始上下文与 `search_docs` 返回的命中顺序、Wiki/源文档分区与权限过滤规则一致

#### Scenario: SSE 契约保持兼容
- **WHEN** 任一查询模式完成一次问答
- **THEN** SSE 仍只使用既有事件类型与完成/错误终态，不新增或改变前端已依赖的事件字段

### Requirement: 查询健康状态与部署配置文档
系统 SHALL 在 `/ai/healthz` 新增顶层 `wiki_query` 分节，包含配置模式、生效模式、实验标识、源索引排除状态与 Wiki 索引的 `ready`/`pages`/`chunks`/`error`，不修改既有 `wiki`、`llm_wiki`、`index`、`links` 字段及 `/health`、`/ai/health` 契约；健康响应 MUST NOT 泄露草稿正文、引用原文、密钥或密码。部署示例与文档 MUST 说明四种模式语义、默认 `off` 与 `wiki_only` 实验用途。

#### Scenario: 健康接口返回查询状态
- **WHEN** 请求 `/ai/healthz`
- **THEN** 响应包含 `wiki_query.configured_mode`、`wiki_query.effective_mode`、`wiki_query.experimental`、`wiki_query.source_excludes_wiki` 与 `wiki_query.index` 的 `ready`/`pages`/`chunks`/`error`，并保留所有既有分节字段

#### Scenario: 查询错误与敏感信息脱敏
- **WHEN** Wiki 索引刷新失败并包含数据库错误或敏感词
- **THEN** `wiki_query.index.error` 记录脱敏后的错误且不包含草稿正文、引用原文、密钥、密码或令牌

#### Scenario: 部署文档描述查询模式
- **WHEN** 检查 `deploy/.env.example`、`deploy/docker-compose.yml`、`deploy/README.md` 与 `deploy/OPS.md`
- **THEN** 文档说明 `off`/`prefer`/`wiki_only`/`fallback` 语义、默认 `off`、`wiki_only` 实验用途与排障方式，且仓库中无真实密钥
