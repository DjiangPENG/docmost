# Tasks: add-llm-wiki-query-modes

## 1. 配置语义与查询路由模块

- [x] 1.1 在 `ai-service/app/wiki/query.py` 实现 `QUERY_MODES`、`normalize_query_mode`、`effective_query_mode`，明确默认 `off`、非法值回退、`LLM_WIKI_ENABLED=false` 强制 `off`，并保留 `LLM_WIKI_ENABLED=true + LLM_WIKI_QUERY_MODE=off` 的既有行为边界。
- [x] 1.2 实现 `WikiIndex`：仅从 `wiki_store.list_pages(status="published")` 读取并过滤已发布页面；将 `WikiPage` 转换为 `PageDoc`（`docmost_page_id` 优先作为页面 ID、标题、摘要/条目/引用/相关页确定性正文、可跳转 URL、`published_at`）；复用 `DocumentIndex`、chunker、tokenizer 与 120 秒增量刷新，记录 `pages`/`chunks`/`ready`/`error` 并脱敏错误。
- [x] 1.3 实现 `WikiQueryService`：`off` 原样委派源索引；`prefer` 先 Wiki 后源且按 `max(1, top_k // 2)` 配额补足；`wiki_only` 只查 Wiki；`fallback` Wiki 命中则返回、未命中回退源；两侧均传 `allowed_page_ids` 与 `related_provider`；Wiki 错误按模式安全降级。
- [x] 1.4 为 `SearchHit` 增加可选 `page_type`/`wiki_page_id`，实现 `to_source()`：Wiki 命中增加 `source="wiki"`、`page_type`、`wiki_page_id`；源命中保持既有键集合与 `related` 行为。
- [x] 1.5 实现 `/ai/chat` 与 `search_docs` 共用同一 `WikiQueryService.search` 与同一生效模式、权限集合及 `related_provider`，并确保 SSE 事件、会话与工具循环契约不变。

## 2. 源索引排除与索引生命周期

- [x] 2.1 扩展 `ai-service/app/rag/source.py` 的 `fetch_pages_from_db(database_url, exclude_wiki=None)`：只读查询增加父页面信息，按目标空间精确标题根页面及后代过滤；`exclude_wiki=None` 时结果不变，`off` 路径继续单参数调用。
- [x] 2.2 在 `create_app`/lifespan 中注入 `WikiIndex` 与 `WikiQueryService`，并让 `refresh_index(force)` 分别隔离刷新源索引、链接图与有效非 `off` 模式的 Wiki 索引；默认/off 不读取 Wiki 索引。
- [x] 2.3 更新 `/ai/index/refresh` 响应追加 `wiki_query` 状态且保留既有字段；Wiki 发布与回滚成功后触发 Wiki 索引强制刷新，刷新失败不影响发布/回滚结果。

## 3. 提示词、上下文与来源分区

- [x] 3.1 更新 `agent/prompt.py`：`off` 保持现有 `SYSTEM_PROMPT`、`build_context_block`、`build_messages`、`compose_answer` 输出完全不变；非 `off` 时按「Wiki 整理内容（优先参考）」与「原始文档片段」分区并使用可区分编号/Wiki 元数据，追加简短系统提示说明；`wiki_only` 标注实验对照用途。
- [x] 3.2 将请求内确定的模式传入 `/ai/chat` 初始上下文、`compose_answer` 与 `search_docs` 结果路径，验证 Wiki/源来源可追溯且不改变无结果/不足回复行为。

## 4. 健康与部署文档

- [x] 4.1 在 `/ai/healthz` 新增顶层 `wiki_query`（`configured_mode`、`effective_mode`、`experimental`、`source_excludes_wiki`、`index.{ready,pages,chunks,error}`），保持 `wiki`、`llm_wiki`、`index`、`links` 与 `/health`、`/ai/health` 契约不变，错误脱敏且不泄露草稿/引用/密钥。
- [x] 4.2 更新 `deploy/.env.example` 与 `deploy/docker-compose.yml` 的四模式注释、默认 `off`、`wiki_only` 实验说明与 `LLM_WIKI_ENABLED` 生效条件，确认无真实密钥或 `.env` 内容。
- [x] 4.3 更新 `deploy/README.md` 与 `deploy/OPS.md`：移除“预留查询模式”旧描述，补充四模式语义、`prefer`/`fallback` 源索引排除 Wiki 子树、`wiki_only` 实验用途、模式切换/刷新步骤、`/ai/healthz.wiki_query` 排障与回退 `off` 方法。

## 5. 测试、验收与退出条件

- [x] 5.1 新增 `ai-service/tests/test_wiki_query.py` 单元测试：模式规范化/总开关/边界；Wiki 索引仅 published 与草稿隔离、刷新与错误脱敏；四模式路由（prefer 两侧顺序与配额、wiki_only 无源、fallback 命中/回退、off 不变）；两侧权限过滤；`to_source` 结构与提示词双分区及 off 旧格式。
- [x] 5.2 增强应用级测试：使用内存 Wiki store 与假 LLM 覆盖 `/ai/chat` 初始检索与 `search_docs` 同源同序、Wiki 提示词/来源、SSE 兼容、发布/回滚刷新触发、`/ai/index/refresh` 状态、`/ai/healthz.wiki_query` 字段与脱敏，以及源 `fetch_pages_from_db` 排除 `Wiki 知识库` 子树且 SQL 只读/`off` 单参数兼容。
- [x] 5.3 增加部署文档断言测试：示例配置默认 `off`，文档包含四模式与 `wiki_only` 实验说明且无“预留查询模式”，不包含密钥。
- [x] 5.4 运行 `cd ai-service && pytest -q` 与 `cd mcp-service && pytest -q`（含现有全部 Phase 1/2 测试）并保持全绿；检查 `git diff` 不含 `deploy/.env`、真实密钥、Docmost 服务端镜像或 MCP 工具契约改动。
- [x] 5.5 生成不含敏感信息的验收记录（测试命令/结果、四模式覆盖、权限与草稿隔离、源子树排除、健康字段、默认 off 兼容性）；确认所有 `LLM_WIKI_*` 默认关闭、`wiki_only` 标记实验用途后，等待用户确认再进入归档。
