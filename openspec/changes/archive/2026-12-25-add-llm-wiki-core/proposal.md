# Proposal

## Why

第 1 期只读底座已交付审计、链接图、相关页面与 MCP `get_page_links`，但尚未建立任何 Wiki 能力。按 `docs/llm-wiki/roadmap.md` 第 2 期建设「Wiki 核心闭环」：在不修改原始课程页、不引入向量库、不修改 Docmost 服务端镜像与 MCP 写工具契约的前提下，把「源页 → 受约束的 LLM 草稿 → 机器审计 → 人工审阅批准 → 专用账号发布为 Docmost 页面（mention 写入原生反链）→ 快照与回滚」做成可审计、可回滚、默认关闭的完整闭环，为第 3 期查询模式和后续自动维护提供数据与发布基础。

## What Changes

- 在 Docmost PostgreSQL 新增 `wiki_` 前缀表（`wiki_source_pages`、`wiki_pages`、`wiki_items`、`wiki_citations`、`wiki_links`、`wiki_revisions`），由 ai-service 启动时幂等建表；记录源页指纹/分类/处理水位、草稿与发布状态、结构化条目与逐字引用、链接解析状态以及发布前快照与回滚记录。
- 实现六类页面规则（`source_summary`、`entity`、`concept`、`comparison`、`synthesis`、`index`）与确定性校验器：逐字引用、来源数量、密钥扫描、冲突显式标注、对比页固定维度与引用占比、mention 链接可解析，以及只由确定性构建器生成的 `index` 根目录。
- 新增草稿生成管线：只读读取规范源页与 `canonical-decisions.json`，复用现有 `LLM_BASE_URL`/`LLM_API_KEY`/`LLM_MODEL` 生成含 `items`、`citations`、`links`、`meta` 的结构化草稿，按来源页或主题入库并记录提示词版本；支持修订与结构化导入；试调用受调用次数/token 预算限制，单测全部使用假 LLM。
- 新增审阅与发布闭环：管理员 CLI 与 `/ai/wiki/...` 管理员接口支持导出草稿、执行审计、修订/导入、人工批准、发布、回滚与人工编辑检测；批准绑定内容哈希。
- 发布使用专用账号 `DOCMOST_WIKI_EMAIL`/`DOCMOST_WIKI_PASSWORD` 登录 Docmost，以 `format=json` 写入 ProseMirror；页面互链写为 page mention 节点（`entityType=page` 且含 `entityId`、`slugId`、`label`、`creatorId`）；写前保存完整快照，写后回读校验，失败自动回滚；检测 `human_edited`/`human_conflict` 并拒绝覆盖人工编辑。
- 保证草稿只存 `wiki_*` 表，不写 Docmost、不进现有检索索引/链接图、不可被搜索；源页与 Wiki 子树之外的页面保持只读。
- 在 `/ai/healthz` 增加 `llm_wiki` 状态分节（不泄露正文/密钥，不影响现有字段及 `/health`、`/ai/health`）；所有 `LLM_WIKI_*` 开关默认关闭，新增配置与规范页离线快照说明写入 `deploy/.env.example`、`deploy/docker-compose.yml`、`deploy/README.md`、`deploy/OPS.md`。
- 前置验证与 Pilot A/B：在私有测试空间做 mention 写入实验确认约 60 秒后进入原生反链；选择「评测与可观测性」「RAG 与 Agent 工具链」两主题走生成 → 审计 → 人工审阅 → 修订 → 私有空间验收 → 明确批准后发布；缺少课程语料时明确报告并在私有测试空间准备样例，不伪造发布结果。

## Capabilities

### New Capabilities

- `llm-wiki/core`: Wiki 数据存储与幂等建表、源页指纹与规范页分类、六类页面规则与确定性校验器（引用/密钥/冲突/对比/链接/目录）、结构化草稿生成与预算、草稿隔离、配置默认关闭与 `/ai/healthz` 状态暴露。
- `llm-wiki/publishing`: 管理员 CLI/接口导出、审计、修订与人工批准，专用账号 Docmost `format=json` 发布与 mention 节点渲染，发布前快照、回读校验、失败回滚与手动回滚，人工编辑检测与拒绝覆盖，私有测试空间 mention 前置验证与 Pilot A/B 验收流程。

### Modified Capabilities

- 无。现有 `document-links`、`ai-assistant/retrieval`、`mcp-service`、`observability` 的既有要求与契约保持兼容；`/ai/healthz` 仅为新增字段，不改变旧字段与 `/health`、`/ai/health` 行为。

## Impact

- `ai-service`：扩展 `app/wiki/`（store、来源清单、规则/校验器、生成器、审阅与发布服务、专用 Docmost 客户端、索引目录构建器、CLI 与管理接口）、`app/config.py`、`app/main.py` 的健康分节与管理员路由及相应 pytest；启动时幂等创建 `wiki_*` 表；不新增独立服务。
- `deploy`：`docker-compose.yml` 为 ai-service 传递新增的 `LLM_WIKI_*` 与 `DOCMOST_WIKI_*` 环境变量；`.env.example`、`README.md`、`OPS.md` 记录默认关闭配置、专用账号、规范页决定文件/离线快照挂载、CLI 与排障；`deploy/.env` 保持 600 权限与 gitignore，不写入仓库。
- 测试与验收：新增 ai-service 单元/接口/发布回滚测试（全部假 LLM 与假 Docmost）；Pilot A/B 仅在私有测试空间运行并输出验收记录；不改动源页、不改 Docmost 镜像与数据库既有表结构、不改 MCP 工具契约与 Nginx 路由。
- 非目标：不实现第 3 期查询模式与 wiki 独立检索索引、不实现第 4 期评估题集/报告、不实现第 5 期自动维护调度器与自动发布、不新增前端审阅 UI、不引入向量数据库、不复用远端 plus6 实现或数据。
