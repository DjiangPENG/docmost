# Proposal: add-llm-wiki-query-modes

## Why

第 1 期已交付只读链接图、`/ai/healthz` 与只读审计，第 2 期已交付 `wiki_*` 草稿存储、确定性校验、人工审阅与专用账号发布闭环。目前 `/ai/chat`、`search_docs` 仍只检索 Docmost 源文档索引，已发布的 Wiki 页面没有独立的 BM25 索引，也无法按 `wiki+search` / `wiki-only` / fallback 方式参与问答。需要在不改变默认行为的前提下，为已发布 Wiki 内容提供可选查询模式，并确保草稿隔离、权限过滤与引用来源可区分。

## What Changes

- 实现 `LLM_WIKI_QUERY_MODE=off/prefer/wiki_only/fallback`：默认 `off`；仅在 `LLM_WIKI_ENABLED=true` 时生效；非法值安全回退 `off`。明确 `LLM_WIKI_ENABLED=true` 且模式为 `off` 时仍保持既有源索引与问答行为不变（不查询 Wiki 索引、源索引不额外过滤）。
- 新增独立 Wiki BM25 索引：只索引 `status=published` 的 Wiki 页面，不索引草稿/已批准/未发布页面，不混入源文档索引；复用现有 chunker、tokenizer、`Retriever`、`DocumentIndex` 与 120 秒增量刷新，不引入向量库。
- `prefer`：先返回 Wiki 整理内容，再附排除 `Wiki 知识库` 子树后的源文档片段（两侧按配额合并，不是二选一）；`fallback`：Wiki 命中时使用 Wiki，未命中时回退到排除 Wiki 子树的源检索；`wiki_only`：只查询 Wiki 并标明实验对照用途；`off`：保持现有检索与问答完全不变。
- `/ai/chat` 初始检索与上下文构造、Agent `search_docs` 工具与来源输出统一走同一查询模式；权限过滤同时作用于 Wiki 索引与源检索；上下文与答案清晰区分 Wiki 整理内容与原始文档片段，来源类型/Wiki 页面类型/页面标识可区分且可追溯；保持 SSE 事件与现有会话契约兼容。
- `/ai/healthz` 新增顶层 `wiki_query` 分节（查询模式、实验标识、源索引排除状态与 Wiki 索引状态），不改动既有 `wiki`（规范页审计）与 `llm_wiki`（Phase 2 健康）字段；更新 `deploy/.env.example`、`deploy/docker-compose.yml` 说明与 `deploy/README.md`、`deploy/OPS.md`，去掉“预留查询模式”描述。
- 不修改 Docmost 服务端镜像、MCP 12 个工具契约、现有表结构或发布链；本阶段不新增生成/发布/自动维护能力，不写原始源页或已发布 Wiki 页面。

## Capabilities

### New Capabilities

- `llm-wiki/query`: 查询模式配置语义、独立 Wiki BM25 索引、四模式路由、源索引排除 Wiki 子树、权限与草稿隔离、上下文来源分区、健康暴露与文档配置。

### Modified Capabilities

- `ai-assistant/retrieval`: 增加查询模式感知的检索与 `search_docs` 工具一致性要求，以及 `prefer`/`fallback` 下源检索排除 Wiki 子树的行为。

## Impact

- 代码：`ai-service/app/wiki/query.py`（新增）、`ai-service/app/rag/{index,retriever,models,source}.py`、`ai-service/app/agent/prompt.py`、`ai-service/app/main.py`、`ai-service/app/config.py`。
- 测试：新增 `ai-service/tests/test_wiki_query.py`，更新现有聊天/提示词/健康测试并确保全量回归通过。
- 配置/文档：`deploy/.env.example`、`deploy/docker-compose.yml`、`deploy/README.md`、`deploy/OPS.md`。
- 数据：无数据库结构变更；仅读取 `wiki_pages` 已发布记录与现有索引；所有 `LLM_WIKI_*` 默认保持关闭，默认配置下零行为变化。
