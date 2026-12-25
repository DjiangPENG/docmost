# 第 3 期启动提示词（新建子会话时复制使用）

```text
你在 /home/deploy/projects/docmost 工作，负责 LLM Wiki 集成第 3 期「查询模式」，OpenSpec 变更名为 add-llm-wiki-query-modes。只处理第 3 期，不要处理其他阶段，也不要修改原始课程页或已发布 Wiki 页面内容。

开始前先完整阅读：
1. docs/llm-wiki/roadmap.md（重点：第 1、2、3、4、5、6、7、8、9、10 节，尤其第 4 节决策 3/6、第 7 节配置与第 3 期范围）
2. 已归档前两期：openspec/changes/archive/2026-12-25-add-readonly-link-graph/ 与 openspec/changes/archive/2026-12-25-add-llm-wiki-core/ 下的 proposal、design、specs、tasks；主 specs：openspec/specs/llm-wiki/core/spec.md、openspec/specs/llm-wiki/publishing/spec.md、openspec/specs/ai-assistant/retrieval/spec.md、openspec/specs/document-links/spec.md
3. 现有实现：ai-service/app/main.py（/ai/chat、search_docs 工具、/ai/healthz）、rag/{index,retriever,source,models,chunker,tokenizer}.py、agent/{prompt,graph,tools}.py、wiki/{service,store,render,schema}.py、config.py、permissions.py、links.py，以及 deploy/.env.example、deploy/docker-compose.yml、deploy/README.md、deploy/OPS.md
4. 现有测试：ai-service/tests/*（重点 test_retriever.py、test_index.py、test_chat_endpoints.py、test_agent_*.py、test_wiki*.py）与 mcp-service/tests/*

第 3 期目标（详见 roadmap「第 3 期：查询模式」及原文档 2.6）：
- 实现 LLM_WIKI_QUERY_MODE=off/prefer/wiki_only/fallback：off 只走现有检索与问答，默认配置下行为完全不变；prefer（wiki+search）先给 Wiki 整理内容，再附排除 Wiki 子树后的原文片段，不是二选一；wiki_only 只查 Wiki，明确标注为实验对照用途；fallback 在 Wiki 命中时用 Wiki，未命中时回退到源检索。查询模式只在 Wiki 总开关开启时生效，总开关关闭时等价于 off。规划阶段明确 `LLM_WIKI_ENABLED=true` 且模式为 `off` 时源索引是否排除 Wiki 子树的兼容边界，默认配置必须与现有行为完全一致。
- 建立独立 Wiki BM25 索引：仅索引已发布 Wiki 页面（不索引草稿/已归档/未发布、不混入源文档索引），复用现有 chunker/tokenizer/Retriever/DocumentIndex 与增量刷新，不引入向量库；prefer 与 fallback 回退时的源检索排除 Wiki 知识库子树。
- 权限过滤同时作用于 Wiki 索引与源检索；草稿与未发布页面不能被搜索、不能出现在答案/来源/工具结果中；上下文与答案中 Wiki 整理内容与原始文档片段必须清晰分区，引用与来源类型可区分且可追溯。
- 覆盖 /ai/chat 的初始检索与上下文构造、agent 的 search_docs 工具及必要的健康/配置接线，避免同一请求内不同入口模式不一致；保持 /ai/chat SSE 事件与现有前端、会话契约兼容。
- /ai/healthz 增加 Wiki 查询统计（如查询模式、Wiki 索引页数/块数/就绪状态/错误，注意不要与已有的 wiki 规范审计键和 llm_wiki 既有字段冲突），不泄露草稿正文、引用原文、密钥或密码；off 和 LLM_WIKI_QUERY_MODE 默认保持 off。
- 更新 deploy/.env.example、deploy/docker-compose.yml、deploy/README.md、deploy/OPS.md：去掉“预留查询模式”的描述，写明四种模式语义、默认 off、wiki_only 实验用途与排障；仓库不得出现真实密钥或 .env 内容。

硬约束：
- 不修改 Docmost 服务端镜像，不改现有 MCP 12 个工具契约与插件说明；不引入向量数据库或重写现有 BM25；不复用远端 plus6 实例的实现或数据。
- 不写原始源页或已发布 Wiki 页面；本阶段不做自动维护、自动发布、自动主题发现、organizer、评论软边，也不新增生成/发布能力。
- 不把密钥、密码、真实 .env 内容写入仓库、镜像、提示词、日志、测试或验收文件；deploy/.env 保持 600 权限与 gitignore；所有 LLM 测试使用假实现，不触发真实 LLM。
- 先只做 OpenSpec 规划：使用 OpenSpec 工作流创建 add-llm-wiki-query-modes 变更的 proposal.md、specs/**、design.md、tasks.md（含可测试的四种模式、权限、源索引排除 Wiki 子树、健康字段与兼容性验收步骤及退出条件），运行 openspec validate "add-llm-wiki-query-modes" --strict 通过；更新 docs/llm-wiki/roadmap.md 变更索引（第 3 期状态为规划中）。规划完成后停下，向我汇报范围、关键设计决策、风险与待确认项，等我确认后再开始实施。
- 实现阶段按 tasks.md 逐项勾选，保持 ai-service 与 mcp-service 测试全绿，完成后给出测试命令与结果；不要自动归档变更，除非我明确要求。
```
