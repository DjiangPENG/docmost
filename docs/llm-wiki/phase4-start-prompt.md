# 第 4 期启动提示词（新建子会话时复制使用）

```text
你在 /home/deploy/projects/docmost 工作，负责 LLM Wiki 集成第 4 期「评估体系」，OpenSpec 变更名为 add-llm-wiki-evaluation。只处理第 4 期，不要处理其他阶段，也不要修改原始课程页、已发布 Wiki 页面内容或既有默认问答行为。

开始前先完整阅读：
1. docs/llm-wiki/roadmap.md（重点：第 1、2、3、4、5、6、7、8、9、10 节，尤其第 4 节决策 6/8、第 7 节配置、第 8 节第 4 期范围与退出条件、第 10 节语料与风险）
2. 已归档前三期：openspec/changes/archive/2026-12-25-add-readonly-link-graph/、openspec/changes/archive/2026-12-25-add-llm-wiki-core/、openspec/changes/archive/2026-12-25-add-llm-wiki-query-modes/ 下的 proposal、design、specs、tasks；主 specs：openspec/specs/llm-wiki/core/spec.md、openspec/specs/llm-wiki/publishing/spec.md、openspec/specs/llm-wiki/query/spec.md、openspec/specs/ai-assistant/retrieval/spec.md、openspec/specs/ai-assistant/chat/spec.md、openspec/specs/document-links/spec.md
3. 现有实现：ai-service/app/main.py（/ai/chat、search_docs 工具、/ai/healthz）、rag/{index,retriever,source,models,chunker,tokenizer}.py、agent/{prompt,graph,tools}.py、wiki/{query,service,generator,publisher,schema,render,rules,store,cli}.py、config.py、permissions.py、links.py、observability.py，以及 deploy/.env.example、deploy/docker-compose.yml、deploy/README.md、deploy/OPS.md
4. 现有测试：ai-service/tests/*（重点 test_wiki_query.py、test_wiki_phase2.py、test_wiki_publish.py、test_chat_endpoints.py、test_agent_sse_llm_prompt.py、test_retriever.py、test_index.py）与 mcp-service/tests/*；验收记录示例：artifacts/acceptance/llm-wiki-query-modes.json

第 4 期目标（详见 roadmap「第 4 期：评估体系」及原文档阶段 6–7）：
- 冻结盲评题集：80 题（65 跨文档 + 15 单文档），包含题集版本号、协议号、题目 ID、类别、问题、gold 答案或要点、gold 文档/页面引用、标注与裁决记录；生成、标注、裁决流程必须文档化并可复核。另准备旧题回归集：25 简单题 + 18 改写题（与盲评题集分开标识、可单独报告）。
- 题集与工具的真实/测试边界：有授权课程语料的真实环境才能产出真实冻结题集与真实运行结果；当前本地如只有 smoke 页或无已发布 Wiki/规范语料，必须用明确标记为 fixture 的样例题集、假 LLM、内存 store 验证工具正确性与可复现性，并把真实题集/真实模型运行记录为 not_executed/skipped，不得把 fixture 指标当作真实评估结论，不得伪造结果。
- 实现评估工具与流程：便宜基线 + 三组端到端对照（search-only、wiki+search、wiki-only）+ 旧题回归；wiki+search 对应 Phase 3 的 prefer，wiki-only 对应 wiki_only，search-only 对应仅源检索的基线。规划阶段必须明确 search-only 如何与已发布 Wiki 子树隔离或以语料/索引快照隔离，避免把 Wiki 页面当作源文档混入基线，同时不得改变默认 off 行为。
- 指标与统计：正确率、引用支持率、gold 覆盖、McNemar 显著性；规划阶段明确每项指标的定义、分母、评分 rubric、无结果/引用缺失/多答案处理方式；用配对实验记录各对照臂的 contingency table、p 值与样本数，明确显著性阈值与检验实现。AI 评审结果必须标记 provisional，并与人工/owner 裁决字段区分，不能冒充最终人工结论。
- 运行产物与可复现性：题集、协议、运行配置/提示词版本/查询模式/模型与 judge 信息/索引与语料快照/轮次/预算/时间/代码版本等 manifest，以及各题结果、统计表与报告，落到 artifacts/（建议 artifacts/evaluation/<run-id>/，具体结构在规划阶段确定）；同一题集与协议必须可复现重跑，报告包含轮次与语料范围说明，产物不含密钥、密码、真实 .env 内容或敏感文档正文。
- 默认安全与预算：评估工具默认不触发真实 LLM；单元测试全部使用假 LLM、固定 fixture 与内存 store；真实 LLM 评估仅显式 opt-in 且受调用次数/token 预算限制，记录模型、轮次与预算使用情况；缺少课程语料、已发布 Wiki 或凭据时不执行真实评估并如实记录。
- 规划阶段明确：评估入口（优先 ai-service 离线 CLI/模块，避免改变 /ai/chat 默认行为、SSE 会话契约与现有查询模式语义）、便宜基线的具体实现、search-only 隔离方案、McNemar 具体检验与阈值、AI 评审 rubric/提示词版本、数据文件格式与存放位置、真实运行开关与预算，以及配置/部署文档的更新范围；如新增配置一律默认关闭，并按 roadmap 更新 deploy/.env.example、deploy/README.md、deploy/OPS.md。

硬约束：
- 不修改 Docmost 服务端镜像，不改现有 MCP 12 个工具契约与插件说明；不引入向量数据库或重写现有 BM25；不复用远端 plus6 实例的实现、代码或数据（如原开发文档可访问，仅可核对评估口径）。
- 不写原始源页或已发布 Wiki 页面；本阶段不做自动维护、自动发布、自动主题发现、organizer、评论软边，也不新增改变默认检索/问答行为的生成或发布能力。
- 不把密钥、密码、真实 .env 内容、真实 API key 写入仓库、镜像、提示词、日志、测试、题集、评估产物或验收文件；deploy/.env 保持 600 权限与 gitignore；所有单测使用假实现，不触发真实 LLM。
- 先只做 OpenSpec 规划：使用 OpenSpec 工作流创建 add-llm-wiki-evaluation 变更的 proposal.md、specs/**、design.md、tasks.md（含可测试的题集冻结与版本/协议、便宜基线 + 三组对照 + 旧题回归、四项指标与 McNemar、provisional 标记、可复现重跑、预算/安全与验收步骤及退出条件），运行 openspec validate "add-llm-wiki-evaluation" --strict 通过；更新 docs/llm-wiki/roadmap.md 变更索引（第 4 期状态为规划中，并加入本提示词路径）。规划完成后停下，向我汇报范围、关键设计决策、风险与待确认项，等我确认后再开始实施。
- 实现阶段按 tasks.md 逐项勾选，保持 ai-service 与 mcp-service 测试全绿（命令沿用 cd ai-service && .venv/bin/python -m pytest -q 与 cd mcp-service && .venv/bin/python -m pytest -q），完成后给出测试命令与结果；不要自动归档变更，除非我明确要求。
```
