# Tasks

## 1. 配置、Wiki store 与健康分节

- [x] 1.1 扩展 `ai-service/app/config.py` 的 `Settings`：加入全部 `LLM_WIKI_*` 开关/阈值/提示词版本与 `DOCMOST_WIKI_EMAIL`/`DOCMOST_WIKI_PASSWORD`，默认全部关闭并兼容布尔环境变量；同步 `deploy/.env.example` 与 `deploy/docker-compose.yml` 的变量透传；验证：配置单测覆盖默认值、布尔解析与显式开启，示例文件不含真实密钥。
- [x] 1.2 新增 `ai-service/app/wiki/schema.py`（六张 `wiki_*` 表 DDL）与 `ai-service/app/wiki/store.py`（`WikiStore` 协议、`MemoryWikiStore`、`PostgresWikiStore` 幂等建表、源页 upsert、草稿/条目/引用/链接/修订读写与事务替换）；验证：测试断言 DDL 只含 `CREATE TABLE IF NOT EXISTS` 且六表齐全、重复建表不破坏数据、内存 store 覆盖草稿创建/修订/计数/修订记录。
- [x] 1.3 在 `create_app` 注入 wiki store/service，lifespan 中仅对 Postgres store 幂等建表且失败不阻塞；`/ai/healthz` 增加 `llm_wiki` 分节并保留既有字段；验证：测试健康分节字段、默认关闭状态、建表失败写入脱敏 `last_error` 且 `/health`/`/ai/health`/`/ai/healthz` 仍返回 200。

## 2. 源页同步与规范页分类

- [x] 2.1 新增 `ai-service/app/wiki/sources.py`：只读拉取源页、ProseMirror 文本与标题小节抽取、Wiki 子树排除、规范/归档/待清理/未分类匹配、内容指纹；验证：单测覆盖标题小节、无标题回退、mention 文本、只看 `SELECT`、指纹变化与分类优先级。
- [x] 2.2 实现 `WikiService.sync_sources()`：缺失/无效决定文件显式报错，同步源页分类、保留处理水位、生成成功后推进 `processed_hash`；验证：测试同步、变更后待处理、决定文件缺失/无效报错、生成成功后水位推进。

## 3. 页面规则、确定性校验与审计

- [x] 3.1 新增 `ai-service/app/wiki/rules.py` 的页面类型白名单、未知类型/`index` 拒绝、来源数量规则、`source_summary` 末尾 `Key Takeaways` 与冲突条目并列来源校验；验证：单测覆盖六类白名单、`log`/`index` 拒绝、单来源阻断发布、冲突小节与双来源要求。
- [x] 3.2 实现逐字引用校验与 `wiki_citations` 结果持久化：规范来源、声明小节存在性、空白规范化后逐字匹配与最小长度、每条条目至少一条引用；验证：单测覆盖改写/错节/过短/非规范/缺引用失败与通过，并断言验证结果写入 store。
- [x] 3.3 实现对比页固定维度、至少 4 维、左右两侧条目要求与引用占比 `[0.10, 0.60]` 边界校验；验证：单测覆盖 0.09/0.10/0.60/0.61、缺失一侧、非固定维度与非对称条目数。
- [x] 3.4 实现密钥扫描、Wiki/来源链接解析与 index 确定性构建器：命中仅输出位置与脱敏占位；链接解析允许已批准/已发布及同批 slug、悬空阻断；`build_index_content` 顺序无关且排除自身；验证：单测覆盖合成密钥不回显、悬空链接、同批链接、index 签名可复现。

## 4. 结构化草稿生成、预算与草稿隔离

- [x] 4.1 实现 LLM 提示词与 JSON 合约解析（`items`/`citations`/`links`/`meta`、标题、slug、summary）与草稿原子入库、提示词版本记录、源页水位推进；验证：假 LLM 单测覆盖来源摘要与主题生成成功、非 JSON/缺字段/引用结构不自洽失败且 store 无半成品。
- [x] 4.2 实现 `GenerationBudget`（最大调用次数与累计 token/估算 token）与默认关闭拦截（生成、修订、批准、发布在未启用时均在 LLM/Docmost 调用前拒绝）；验证：单测覆盖预算耗尽不再调用 LLM、默认关闭零外部调用。
- [x] 4.3 实现 `WikiService` 导出（Markdown/JSON）、结构化修订/导入与人工批准（审计通过后绑定内容哈希，修订清空批准并递增 revision）；验证：单测覆盖修订哈希失效、非法修订保持原草稿、导出不改状态、批准审计失败拒绝。

## 5. 管理员 CLI 与管理接口

- [x] 5.1 新增 `ai-service/app/wiki/cli.py`（`python -m app.wiki.cli`）提供 `schema`、`sync-sources`、`list-drafts`、`generate`、`export`、`import`、`audit`、`approve`、`publish`、`rollback`、`status` 子命令与 JSON 输出；验证：使用内存 store 或 monkeypatch 依赖的命令测试覆盖生成→审计→批准→导出，错误退出码非零。
- [x] 5.2 在 `ai-service/app/main.py` 增加 `/ai/wiki/...` 管理员接口（同步、生成、导出、修订、审计、批准、发布、回滚），非管理员统一 403；验证：FastAPI TestClient 覆盖管理员成功路径、普通用户 403、未登录 401 与发布结果结构。

## 6. 发布、快照、回滚与人工冲突

- [x] 6.1 新增 `ai-service/app/wiki/render.py` 的 ProseMirror 渲染与 `prose_signature`：页面互链与来源引用渲染为含 `entityType/entityId/slugId/label/creatorId` 的 mention 节点；验证：单测断言渲染结构、mention 属性、签名忽略非语义 attrs、与导出内容一致。
- [x] 6.2 新增 `ai-service/app/wiki/publisher.py` 的 `DocmostWikiWriter` 协议与 `HttpDocmostWikiWriter`：专用账号登录、目标空间/根页解析、`format=json` 创建/更新/读回/删除、401 重登与脱敏错误；验证：mock `httpx.post` 单测覆盖登录、根页不存在报错、创建/更新/读回/删除 payload 与不泄露密码/token。
- [x] 6.3 实现 `WikiPublisher.publish`：批准哈希复核、发布前审计、依赖拓扑排序与环检测、专用凭据前置检查、写前快照、读回签名校验、发布成功 store/revision 更新；验证：假 writer 单测覆盖新页与更新页成功、链接批次排序、环在写入前拒绝、未批准/哈希不匹配拒绝。
- [x] 6.4 实现回读/写入失败自动回滚与批次逆序恢复：已有页面恢复原内容标题、新页面删除、失败 revision 记录、原状态保持；验证：假 writer 注入回读不一致与写入异常，断言自动恢复调用、store 与 revision 状态，原源页不变。
- [x] 6.5 实现人工编辑检测与拒绝覆盖：发布或回滚前比较当前内容签名与上次发布签名，冲突时标记 `human_edited`/`human_conflict` 且零写入；验证：假 writer 模拟人工改动后断言拒绝与标记，未改动时可更新。
- [x] 6.6 实现 `rollback(page_id, to_revision)` 与发布/回滚后 index 重建：v1→v2→回滚 v1、失败恢复、根页快照与读回校验；验证：假 writer 单测覆盖 v1/v2/回滚内容一致、revision 记录、index 内容顺序无关且排除自身、回滚失败恢复。

## 7. 部署文档与集成验收

- [x] 7.1 更新 `deploy/.env.example`、`deploy/docker-compose.yml`、`deploy/README.md` 与 `deploy/OPS.md`：记录所有 `LLM_WIKI_*` 默认关闭、专用账号最小权限与根页要求、CLI 命令、规范页决定文件与离线快照挂载、回滚/排障；验证：文档命令与实际 CLI/路径一致，仓库不含密钥。
- [x] 7.2 新增完整测试覆盖并运行 `ai-service` 全量 pytest（含现有与新增测试），确认第 1 期测试与 MCP 服务测试不回归；验证：记录 `pytest -q` 通过数与无新增失败。
- [x] 7.3 生成第 2 期验收记录：假 LLM/假 Docmost 闭环测试结果、草稿隔离与源页未改动证据；真实测试环境具备专用账号与语料时执行 mention 反链实验与 Pilot A/B，不具备时明确标记未执行；验证：输出不含密钥/正文的验收 JSON 并检查记录字段。

## Workflow follow-up

- 完成实现与验收后归档本变更，并同步主 specs。
- 按 `docs/llm-wiki/roadmap.md` 进入第 3 期「查询模式」的 OpenSpec 变更规划。
