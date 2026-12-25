# 第 2 期启动提示词（新建子会话时复制使用）

```text
你在 /home/deploy/projects/docmost 工作，负责 LLM Wiki 集成第 2 期「Wiki 核心闭环」，OpenSpec 变更名为 add-llm-wiki-core。不要处理其他阶段，也不要修改原始课程页。

开始前先完整阅读：
1. docs/llm-wiki/roadmap.md（重点：第 4、5、6、7、8、9、10 节与第 2 期范围）
2. openspec/changes/archive/2026-12-25-add-readonly-link-graph/ 下的 proposal、design、specs、tasks，以及主 specs：openspec/specs/document-links/spec.md、openspec/specs/ai-assistant/retrieval/spec.md、openspec/specs/mcp-service/spec.md
3. 现有实现：ai-service/app/main.py、links.py、rag/*、sessions.py、wiki/*、config.py，deploy/docker-compose.yml、deploy/.env.example、deploy/OPS.md、deploy/README.md
4. 现有测试：ai-service/tests/*、mcp-service/tests/*

第 2 期目标（详见 roadmap 第 2 期）：
- 在 Docmost PostgreSQL 中新增 wiki_ 前缀表（沿用 ai-service 启动时幂等 ensure_schema 风格）：源页指纹/分类、wiki 页草稿与发布状态、items、citations、links、revisions。
- 实现六类页面规则（source_summary、entity、concept、comparison、synthesis、index）与确定性校验器：逐字引用校验、来源数量、密钥扫描、冲突显式标注、comparison 固定维度与引用占比、mention 链接可解析、index 目录只由确定性构建器从已发布页生成。
- 生成管线：读取只读源页与 canonical-decisions.json → 通过现有 LLM 配置生成结构化草稿（items/citations/links/meta）→ 草稿入库并记录提示词版本；试调用设置次数/token 预算；单测全部使用假 LLM。
- 审阅与发布：管理员 CLI/接口支持导出草稿、执行审计、人工批准、发布、回滚；发布使用专用账号 DOCMOST_WIKI_EMAIL/DOCMOST_WIKI_PASSWORD 登录 Docmost，以 format=json 写 ProseMirror（页面互链写 mention 节点，entityType=page 且含 entityId、slugId、label、creatorId），写前保存完整快照，写后回读校验；检测 human_edited/human_conflict 并拒绝覆盖；发布失败可回滚。
- 草稿只存 wiki_* 数据库表，不写 Docmost、不进任何检索索引、不能被搜索；源页与 Wiki 之外的页面保持只读。所有 LLM_WIKI_* 开关默认关闭（LLM_WIKI_ENABLED、自动维护、自动发布、organizer、评论软边等），配置与离线快照写入 deploy/.env.example 与文档。
- 在 /ai/healthz 增加 llm_wiki 状态分节（不泄露正文/密钥，不影响现有字段与 /health、/ai/health 行为）。
- 前置验证：如测试环境可用，先在私有测试空间做一次 mention 写入实验，确认约 60 秒后进入原生反链；Pilot A/B 选择「评测与可观测性」「RAG 与 Agent 工具链」两个主题，走生成 → 审计 → 人工审阅 → 修订 → 私有空间验收 → 明确批准后发布；若缺少课程语料，明确报告并先准备私有测试空间样例，不要伪造发布结果。

硬约束：
- 不修改 Docmost 服务端镜像、不修改现有 MCP 写工具契约；不引入向量数据库或重写现有 BM25 检索；不复用远端 plus6 实例的实现或数据。
- 不把密钥、密码、真实 .env 内容写入仓库、镜像、提示词或测试；deploy/.env 保持 600 权限与 gitignore。
- 不自动覆盖人工编辑过的页面；默认关闭所有自动能力；不写原始源页。
- 先只做 OpenSpec 规划：创建 add-llm-wiki-core 变更的 proposal.md、specs/**、design.md、tasks.md（含可测试的验收步骤与退出条件），运行 openspec validate "add-llm-wiki-core" --strict 通过；更新 docs/llm-wiki/roadmap.md 变更索引（第 2 期状态为规划中）。规划完成后停下，向我汇报范围、关键设计决策、风险与待确认项，等我确认后再开始实施。
- 实现阶段按 tasks.md 逐项勾选，保持测试全绿，完成后给出测试命令结果与验收记录；不要自动归档变更，除非我明确要求。
```
