# Tasks

## 1. 链接图核心（ai-service）

- [x] 1.1 新增 `ai-service/app/links.py` 的只读页面查询与 ProseMirror 解析器：解析 `hierarchy`、`mention`、`link_internal`、`link_plain` 四类边，支持 `entityId`/`slugId` 解析、去重、跳过自引用与非页面 mention、按页面隔离解析异常；验证：新增 `ai-service/tests/test_links.py` 覆盖四类边、用户 mention、自引用、损坏内容与悬空目标。
- [x] 1.2 实现 `LinkGraph` 构建与统计，输出 `pages`、`edges`、`by_kind`、`dangling`、`zero_incoming`；验证：单测覆盖悬空目标去重、零入链页面、`sum(by_kind) == edges` 且解析失败不使整张图失败。
- [x] 1.3 实现相关页面查询：返回入链/出链页面（含 `page_id`、`title`、`url`、`relation`、`kind`），按当前用户 `allowed_page_ids` 过滤（`None` 不过滤）、稳定排序、去重并默认每页最多 5 个；验证：单测覆盖有权限/无权限页面、无链接页面、跨工作区与数量上限。
- [x] 1.4 将 `LinkGraph` 接入 `create_app` 的 app state 与 `refresh_index`：启动预热、120 秒缓存、`POST /ai/index/refresh` 强制重建、链接图失败时保留旧图并记录错误且不影响索引；验证：测试刷新成功/失败与强制刷新行为，现有索引刷新测试仍通过。

## 2. 健康接口与只读审计（ai-service）

- [x] 2.1 新增 `GET /ai/healthz` 聚合响应（`ok`、`built`、`chunks`、`index`、`links`、`wiki`、`langfuse`），服务存活始终返回 200，索引/链接图失败在对应分节暴露 `error`；保留 `/health` 与 `/ai/health` 原有字段；验证：测试成功、索引失败、链接图失败三种响应，并断言旧接口响应不变。
- [x] 2.2 新增 `ai-service/app/wiki/canonical.py` 与默认 `app/wiki/data/canonical-decisions.json` 结构（`space`、`confirmed_at`、`canonical`、`archived`、`pending_cleanup`），缺失或无效文件返回错误标记而不是抛错，并在 `/ai/healthz` 的 `wiki` 分节暴露 `loaded`、`confirmed_at`、`counts`、`error`；验证：单测覆盖存在、缺失、格式无效三种情况。
- [x] 2.3 新增只读审计入口 `python -m app.wiki.audit`（`app/wiki/audit.py`）：只执行 SELECT，输出页面数、总字数、空页、重复候选（标题归一化相同或正文哈希相同）、链接图统计与规范页分类状态，不打印页面正文；验证：使用假页面数据测试报告字段与分类统计，并断言审计过程中没有写 SQL、页面内容与 `updated_at` 不变。

## 3. 检索与提示词集成（ai-service）

- [x] 3.1 扩展 `SearchHit` 与检索流程：命中附带 `related` 列表（权限过滤、去重、限量），`to_source()` 在无相关页面时保持原有键集合；本地检索与平台原生搜索命中都适用；验证：单测覆盖带相关页面的命中、无相关页面时结果兼容、相关页面权限过滤与 `search_docs` 工具输出。
- [x] 3.2 更新 `ai-service/app/agent/prompt.py` 的上下文构造：命中片段后追加一行「相关页面：标题 (链接)」，无相关页面时不追加；验证：测试 `build_context_block` 与问答消息构造带/不带相关页面的输出，现有提示词测试通过。

## 4. MCP `get_page_links` 与插件更新（mcp-service / plugins）

- [x] 4.1 在 `mcp-service/app/docmost.py` 新增 `get_page_links(page_id, session_token)`：读取页面信息与正文 JSON、调用 `/api/pages/backlinks` 获取入链/出链、补充层级父子页并按上限解析链接类型，无法分类时返回 `unknown`，映射 404/403 错误；验证：新增/更新测试用 mock HTTP 覆盖正常、页面不存在、无权限、类型分类与降级。
- [x] 4.2 在 `mcp-service/app/tools_impl.py` 新增 `get_page_links` 方法并通过 `_call_read` 调用，在 `server.py` 注册只读工具，工具清单由 11 个变为 12 个（读 6 个）；验证：MCP 服务测试断言工具列表包含 12 个工具、只读令牌可调用、写工具权限规则不变。
- [x] 4.3 更新 `plugins/docmost-ai/skills/docmost-ai/SKILL.md`、`plugins/docmost-ai/README.md` 与 `mcp-service/README.md`：说明工具数 12 与 `get_page_links` 的参数、只读属性、返回结构；验证：文档与插件测试中的工具清单数量/名称一致。

## 5. 部署文档与集成验收

- [x] 5.1 更新 `deploy/OPS.md` 与 `deploy/README.md`：记录 `/ai/healthz` 字段、只读审计命令、规范页决定文件位置与只读挂载方式；验证：按文档中的命令可执行且说明与实际接口/路径一致。
- [x] 5.2 运行 `ai-service` 与 `mcp-service` 全量 pytest（含新增测试），确认现有问答、检索、索引、MCP 权限与工具测试全部通过；验证：记录测试命令与通过结果，无新增失败。
- [x] 5.3 在测试环境部署后验收：`/ai/healthz` 返回链接图与 `wiki` 统计、MCP 工具列表为 12 个、一次检索命中附带相关页面，并对比部署前后页面内容/更新时间确认未写入；验证：给出 curl/测试命令输出或验收记录。

## Workflow follow-up

- 完成实现与验收后归档本变更。
- 按 `docs/llm-wiki/roadmap.md` 进入第 2 期「Wiki 核心闭环」的 OpenSpec 变更规划。
