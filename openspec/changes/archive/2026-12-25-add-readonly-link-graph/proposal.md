# Proposal

## Why

当前团队的 Docmost 页面之间几乎没有互链，Docmost 原生反链也很少；AI 助教检索与 MCP 客户端都看不到页面之间的引用关系。在引入任何 LLM 写入之前，需要先把“只读底座”建起来：只读审计页面现状、抽取页面链接图、在检索结果中附带相关页面，并给 MCP 增加只读的链接查询工具。这是 `docs/llm-wiki/roadmap.md` 的第 1 期，也是后续 LLM Wiki 生成、发布与自动维护的前置条件；本变更不修改任何 Docmost 文档。

## What Changes

- 新增只读审计能力：读取页面与空间数据，输出页面数量、字数、空页/重复页、链接现状等审计报告；通过 `canonical-decisions.json` 记录规范页/归档页/待清理页分类，审计过程不写库、不修改 Docmost。
- 在 ai-service 中构建只读链接图：解析页面 ProseMirror 内容，抽取层级（`hierarchy`）、页面 mention（`mention`）、内部页面链接（`link_internal`）与普通链接（`link_plain`）四类边，统计 `pages`、`edges`、`by_kind`、`dangling`、`zero_incoming`。
- 新增 `/ai/healthz` 健康接口，在保留现有 `/health` 与 `/ai/health` 的同时暴露索引与链接图统计；索引或链接图构建失败不阻塞服务且在健康响应中可见。
- 检索结果附带相关页面：搜索命中返回相关页面（入链/出链，按当前用户 Docmost 权限过滤、去重并限量），AI 助教上下文与 `search_docs` 工具结果包含“相关页面”。
- mcp-service 新增只读工具 `get_page_links(page_id)`：返回指定页面的入链与出链页面信息，沿用现有三层令牌与 Docmost 权限校验；MCP 工具清单由 11 个变为 12 个；同步更新 Claude Code 插件 Skill 与 README。
- 不包含：任何 LLM 生成或自动写入、Wiki 表结构、知识地图/入口页内容操作（属于目标实例上的运营动作）、前端界面改动。

## Capabilities

### New Capabilities

- `document-links`: 只读页面链接图能力，包括四类链接边抽取、链接统计与健康暴露、按权限过滤的相关页面查询，以及只读页面审计与规范页分类基线。

### Modified Capabilities

- `ai-assistant/retrieval`: 检索命中与上下文新增按权限过滤的相关页面信息；现有切块、排序、权限与增量更新语义保持不变。
- `mcp-service`: MCP 工具清单从 11 个扩展为 12 个，新增只读 `get_page_links`，插件技能说明同步更新；现有工具契约与令牌模型不变。

## Impact

- `ai-service`：新增链接图与只读审计模块（如 `app/links.py`、`app/wiki/`）、健康接口 `/ai/healthz`、`SearchHit`/检索上下文扩展与相应测试；不新增数据库表。
- `mcp-service`：新增 Docmost 反链查询客户端方法与 `get_page_links` 工具、工具测试；`plugins/docmost-ai/skills/docmost-ai/SKILL.md` 与 README 更新为 12 个工具。
- 部署与运维：`/ai/healthz` 复用既有 `/ai/` 网关路由，无需修改 Nginx；更新 `deploy/README.md`、`deploy/OPS.md` 说明审计输出与规范页决定文件；备份、发布脚本无需改动。
- 兼容性：不修改 Docmost 服务端镜像与数据库结构，不改变现有 MCP 工具契约与默认行为，不触发任何写入。
