# Docmost+AI 平台部署说明

本文说明平台底座（Docmost 0.98.1 + PostgreSQL + Redis）的配置、初始化、构建、发布、回滚、备份与故障演练命令。后续新增的 `ai-service`、MCP、编辑代理等启用后沿用同一套脚本约定。

## 1. 环境文件

```bash
cp deploy/.env.example deploy/.env
chmod 600 deploy/.env
```

在 `deploy/.env` 中填入非占位值：

- `APP_URL`：站点地址，默认 `http://localhost:3020`
- `DOCMOST_IMAGE`：Docmost 镜像，默认 `docmost/docmost:0.98.1`
- `APP_SECRET`：至少 32 字符的随机密钥，可用 `openssl rand -hex 32` 生成
- `DB_PASSWORD`：数据库密码
- 初始化/冒烟脚本使用：`DOCMOST_URL`、`DOCMOST_ADMIN_EMAIL`、`DOCMOST_ADMIN_PASSWORD`、`DOCMOST_ADMIN_NAME`、`DOCMOST_WORKSPACE_NAME`
- 新用户注册：`REGISTRATION_ENABLED`（默认 `false`）、可选的 `REGISTRATION_CODE`；注册接口同时使用 `DOCMOST_ADMIN_EMAIL` / `DOCMOST_ADMIN_PASSWORD`（与编辑代理共用）

`deploy/.env` 已被 `deploy/.gitignore` 忽略，权限必须保持 600，禁止提交真实密钥。

## 2. 启动与初始化

```bash
cd deploy
docker compose --env-file .env -f docker-compose.yml up -d
```

等待健康检查通过后执行首次初始化（创建第一个管理员账号并成为拥有者，同时验证登录与创建页面）：

```bash
set -a; . deploy/.env; set +a
scripts/init-docmost.sh
```

脚本是幂等的：已初始化时会使用 `DOCMOST_ADMIN_EMAIL` / `DOCMOST_ADMIN_PASSWORD` 登录并验证创建页面。

## 3. 冒烟与健康检查

```bash
set -a; . deploy/.env; set +a
scripts/healthcheck.sh
scripts/smoke-docmost.sh
scripts/smoke-docmost.sh
```

- `healthcheck.sh`：检查 Docmost `/api/health`、PostgreSQL 与 Redis
- `smoke-docmost.sh`：首页返回 200 且为 HTML、登录、创建页面并验证刷新后内容仍在；连续执行两次均应通过

## 4. 前端补丁构建

```bash
scripts/build-frontend-patches.sh artifacts/frontend
```

脚本会从 `v0.98.1` 标签导出干净源码、应用 [patches/frontend-manifest.txt](../patches/frontend-manifest.txt) 中的整文件补丁、安装依赖并构建客户端，输出前端产物与 `checksum.txt`。

构建补丁镜像：

```bash
scripts/build-patch-image.sh 0.98.1
```

镜像以 `docmost/docmost:0.98.1` 为基础覆盖 `/app/apps/client/dist`。

## 5. 发布与回滚

```bash
scripts/release.sh <tag>
```

发布脚本会构建 `docmost-patch:<tag>` 镜像、更新 `deploy/.env` 中的 `DOCMOST_IMAGE`、启动编排并等待健康检查通过；当前标签记录在 `deploy/.last-release-tag`。

回滚到上一个标签：使用保存的上一个标签重新执行发布脚本，例如：

```bash
scripts/release.sh <previous-tag>
```

若没有 `SKIP_IMAGE_BUILD=1`，脚本会重新构建对应标签镜像；使用固定标签镜像可复现旧版本。

## 6. 备份与校验

```bash
scripts/backup.sh
```

默认备份到 `backups/<UTC时间戳>/`，包含：

- `db.sql`：PostgreSQL 转储
- `storage/`：Docmost 附件存储目录
- `env.token`：环境与令牌数据（权限 600）
- `checksums.sha256`：全部文件的校验和

默认保留最近 7 份，可通过 `BACKUP_KEEP` 调整，`BACKUP_ROOT` 可指定备份根目录。校验命令：

```bash
cd backups/<timestamp>
sha256sum -c checksums.sha256
```

## 7. 网关排障

网关 3020 返回 502 时按以下顺序定位：

1. 先直连容器证明应用正常：`curl -i http://127.0.0.1:3000/api/health`
2. 再查网关健康：`curl -i http://127.0.0.1:3020/api/health`
3. 检查 Nginx 日志：`docker compose --env-file .env -f docker-compose.yml logs --tail=100 nginx`
4. 确认上游容器名解析：`docker compose --env-file .env -f docker-compose.yml ps`
5. 若刚重建过容器，等待 10 秒解析器刷新后重试；网关返回的 502 JSON 包含 `error: bad_gateway` 供判断失败来源。

发布脚本在健康检查阶段会同时检查 Docmost 直连与 3020 网关心跳。

## 8. 故障演练

```bash
python3 scripts/fault-drills.py all
```

覆盖错误上游（502）、假 200（内容类型不符）、端口冲突（EADDRINUSE）、异步写入未确认（轮询超时）四类故障，每类输出 `DIAG` 定位信息并验证可复现。

## 9. 停止服务

```bash
cd deploy
docker compose --env-file .env -f docker-compose.yml down
```

停止服务不影响已有卷数据；完整回滚可在关闭前端 AI 入口并停止新增服务后，继续使用 Docmost 原生浏览与编辑功能。

## 10. 新用户注册

自助注册默认关闭。启用前确认 `deploy/.env` 已配置 `DOCMOST_ADMIN_EMAIL` / `DOCMOST_ADMIN_PASSWORD`（管理员需有成员管理权限），然后设置：

```bash
REGISTRATION_ENABLED=true
# 可选：要求提交注册邀请码
REGISTRATION_CODE=
```

重建 mcp-service 与 nginx 并验证配置接口：

```bash
cd deploy
docker compose --env-file .env -f docker-compose.yml up -d mcp-service nginx
curl -fsS http://127.0.0.1:3020/api/register
```

前端发布新补丁后，未登录访客可从登录页进入 `/register` 注册；注册成功会自动按现有流程登录，新账号固定为 `member` 角色。注册接口通过 mcp-service 调用 Docmost 邀请流程创建账号，失败时自动撤销临时邀请；网关对 `/api/register` 按来源限流，超限返回 429。审计记录会表现为邀请来源，未配置 SMTP 时不会发送邀请邮件。

关闭注册或回滚时，将 `REGISTRATION_ENABLED=false` 并重启 mcp-service 即可，登录页入口会随之隐藏，已有账号和数据不受影响。管理员凭据轮换需同时重建 editing-proxy 与 mcp-service，详见 [OPS.md](OPS.md) 第 9 节。

## 11. 只读链接图与 Wiki 基线（第 1 期）

聚合健康接口 `GET /ai/healthz`（经网关 `3020` 访问）在保留 `/health`、`/ai/health` 原有字段的基础上，额外返回：

- `index`：索引 `ready`/`pages`/`chunks`/`error`
- `links`：链接图 `pages`、`edges`、`by_kind`（`hierarchy`/`mention`/`link_internal`/`link_plain`）、`dangling`、`zero_incoming`、`error`、`updated_at`
- `wiki`：规范页决定文件 `loaded`、`space`、`confirmed_at`、`counts`、`path`、`error`
- `llm_wiki`：第 2 期 Wiki 状态 `enabled`、`prompt_version`、`schema_ready`、`counts`、`human_conflict`、`credentials_configured`、`last_error`（不包含草稿正文、引用原文或密钥）
- `wiki_query`：第 3 期查询状态 `configured_mode`、`effective_mode`、`experimental`、`source_excludes_wiki` 与 Wiki 索引 `index`（`ready`/`pages`/`chunks`/`error`，错误脱敏，不含草稿正文、引用原文或密钥）
- `langfuse`：观测状态

服务存活时始终返回 200，索引、链接图或决定文件异常只体现在对应分节 `error` 中。

只读审计（不写库、不输出页面正文）：

```bash
cd deploy
docker compose --env-file .env -f docker-compose.yml exec -T ai-service \
  python -m app.wiki.audit > /tmp/docmost-audit.json
```

规范页决定文件默认打包在镜像 `/app/app/wiki/data/canonical-decisions.json`，结构为 `{space, confirmed_at, canonical, archived, pending_cleanup}`。需要覆盖时，将文件放到 `deploy/wiki/canonical-decisions.json`，在 `deploy/.env` 设置 `LLM_WIKI_CANONICAL_FILE=/data/canonical-decisions.json`，并在 `deploy/docker-compose.yml` 的 `ai-service` 中增加只读挂载（环境变量已由 compose 透传）：

```yaml
volumes:
  - ./wiki/canonical-decisions.json:/data/canonical-decisions.json:ro
```

重启 `ai-service` 后检查 `curl -fsS http://127.0.0.1:3020/ai/healthz` 的 `wiki.loaded`/`counts`。文件缺失或格式无效时降级为 `error: missing` 或 `invalid: ...`，不会阻塞问答与审计。MCP 工具 `get_page_links(page_id)` 为只读查询，返回页面的 `incoming`/`outgoing` 链接（含 `kind`），详见 [mcp-service/README.md](../mcp-service/README.md)。

## 12. LLM Wiki 核心闭环（第 2 期）

第 2 期新增 Wiki 草稿存储、确定性审计、人工批准、专用账号发布、写前快照、自动回滚与 `index` 根目录重建。草稿只保存在 Docmost PostgreSQL 的 `wiki_source_pages`、`wiki_pages`、`wiki_items`、`wiki_citations`、`wiki_links`、`wiki_revisions` 六张表中，**不写入源页、不进入现有 RAG 索引或链接图，也不被 MCP 工具返回**。发布只通过专用账号写入目标空间 `Wiki 知识库` 根页及其子树。

### 12.1 默认关闭配置

所有 `LLM_WIKI_*` 开关在 `deploy/.env.example` 与 compose 中默认关闭，未显式启用时生成、导入、修订、批准、发布与回滚都会在调用 LLM/Docmost 前拒绝：

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `LLM_WIKI_ENABLED` | `false` | Wiki 核心开关；先在私有测试空间完成演练再开启 |
| `LLM_WIKI_QUERY_MODE` | `off` | 查询模式：`off`/`prefer`/`wiki_only`/`fallback`；仅 `LLM_WIKI_ENABLED=true` 生效；`wiki_only` 为实验对照，默认 `off` 保持现有检索与问答行为不变 |
| `LLM_WIKI_SPACE` / `LLM_WIKI_ROOT_TITLE` | `general` / `Wiki 知识库` | 目标空间 slug 与 Wiki 根页面标题 |
| `LLM_WIKI_CANONICAL_FILE` | 空（使用镜像内置路径） | 规范页决定文件只读覆盖路径 |
| `LLM_WIKI_AUTO_MAINTENANCE` | `false` | 自动维护（第 5 期能力，第 2 期不启用） |
| `LLM_WIKI_AUTO_PUBLISH` | `false` | 自动发布（第 5 期能力，第 2 期不启用） |
| `LLM_WIKI_ORGANIZER_ENABLED` | `false` | organizer 建议（第 5 期能力） |
| `LLM_WIKI_AUTO_BACKFILL_CHAPTERS` | `false` | 章节自动补齐（第 5 期能力） |
| `LLM_WIKI_AUTO_TOPIC_DISCOVERY` | `false` | 自动主题发现（第 5 期能力） |
| `LLM_WIKI_COMMENTS_ENABLED` | `false` | 评论软边（第 5 期能力） |
| `LLM_WIKI_SCAN_INTERVAL` / `LLM_WIKI_DEBOUNCE_SECONDS` | `900` / `120` | 预留调度间隔（秒） |
| `LLM_WIKI_LINT_INTERVAL` / `LLM_WIKI_DREAM_INTERVAL` | `86400` / `86400` | 预留检查/离线整理间隔（秒） |
| `LLM_WIKI_JOB_STALE_SECONDS` / `LLM_WIKI_MAX_ATTEMPTS` / `LLM_WIKI_MAX_JOBS` | `1800` / `3` / `10` | 预留任务治理参数 |
| `LLM_WIKI_PROMPT_VERSION` | `llm-wiki-v1` | 提示词版本，写入草稿便于追溯 |
| `LLM_WIKI_MAX_CALLS` / `LLM_WIKI_MAX_TOKENS` | `10` / `60000` | 单次生成预算上限，超限停止调用 |
| `DOCMOST_WIKI_EMAIL` / `DOCMOST_WIKI_PASSWORD` | 空 | 专用发布账号；为空时发布在写入前拒绝 |

`deploy/.env` 保持 600 权限且不入库；不要复用 `DOCMOST_ADMIN_EMAIL`/`DOCMOST_ADMIN_PASSWORD` 作为 Wiki 发布账号。

### 12.2 专用账号与根页面

1. 在 Docmost 创建专用非管理员账号（`DOCMOST_WIKI_EMAIL` / `DOCMOST_WIKI_PASSWORD`），只授予目标空间 `general` 中 `Wiki 知识库` 子树的最小编辑权限；禁止授予管理员角色，禁止复用编辑代理或 MCP 的管理员凭据。
2. 在 `general` 空间手动创建一个顶级页面，标题必须为 `Wiki 知识库`（`LLM_WIKI_ROOT_TITLE`）。发布器不会自动创建根页面；找不到根页面会返回明确错误且不写入任何页面。
3. 将凭据只写入 `deploy/.env`（`chmod 600`），然后重建 `ai-service` 使配置生效。`/ai/healthz.llm_wiki.credentials_configured` 只暴露是否已配置，不泄露账号或密码。

### 12.3 管理员 CLI

以下命令均通过 `python -m app.wiki.cli` 执行，默认读取容器环境变量并输出 JSON（`export --format markdown` 输出 Markdown）：

```bash
cd deploy
# 健康状态与幂等建表（wiki_* 表由 ai-service 启动时也会自动幂等创建）
docker compose --env-file .env -f docker-compose.yml exec -T ai-service \
  python -m app.wiki.cli status
docker compose --env-file .env -f docker-compose.yml exec -T ai-service \
  python -m app.wiki.cli schema

# 同步源页指纹与规范/归档/待清理分类（只读源页）
docker compose --env-file .env -f docker-compose.yml exec -T ai-service \
  python -m app.wiki.cli sync-sources

# 按来源页或主题生成结构化草稿（草稿只进入 wiki_* 表）
docker compose --env-file .env -f docker-compose.yml exec -T ai-service \
  python -m app.wiki.cli generate --source-page-id <DOCMOST_PAGE_ID>
docker compose --env-file .env -f docker-compose.yml exec -T ai-service \
  python -m app.wiki.cli generate --topic "评测与可观测性" --page-type synthesis

# 审阅：列表、导出、审计、修订/导入、批准
docker compose --env-file .env -f docker-compose.yml exec -T ai-service \
  python -m app.wiki.cli list-drafts
docker compose --env-file .env -f docker-compose.yml exec -T ai-service \
  python -m app.wiki.cli export <DRAFT_ID> --format markdown
docker compose --env-file .env -f docker-compose.yml exec -T ai-service \
  python -m app.wiki.cli audit <DRAFT_ID>
docker compose --env-file .env -f docker-compose.yml exec -T ai-service \
  python -m app.wiki.cli import /data/draft.json
docker compose --env-file .env -f docker-compose.yml exec -T ai-service \
  python -m app.wiki.cli revise <DRAFT_ID> /data/draft-v2.json
docker compose --env-file .env -f docker-compose.yml exec -T ai-service \
  python -m app.wiki.cli approve <DRAFT_ID> --actor admin

# 发布（可传多个草稿，按 Wiki 链接依赖拓扑排序；写前快照、回读校验、失败自动恢复并重建 index）
docker compose --env-file .env -f docker-compose.yml exec -T ai-service \
  python -m app.wiki.cli publish <DRAFT_ID> --actor admin
# 按内容修订号回滚并重建 index
docker compose --env-file .env -f docker-compose.yml exec -T ai-service \
  python -m app.wiki.cli rollback <DRAFT_ID> --to-revision 1 --actor admin
```

本地临时演示/测试可在命令后加 `--memory` 使用内存 store；生产必须使用数据库并保留卷数据。管理员接口为同源 `/ai/wiki/...`（`/ai/wiki/status`、`/ai/wiki/sync-sources`、`/ai/wiki/generate`、`/ai/wiki/drafts`、`/ai/wiki/drafts/{id}/export|revise|audit|approve|rollback`、`/ai/wiki/import`、`/ai/wiki/publish`），统一要求 Docmost 管理员身份，普通用户返回 403、未登录返回 401。

### 12.4 审计、发布与回滚行为

- 确定性校验：六类页面白名单（`source_summary`/`entity`/`concept`/`comparison`/`synthesis`/`index`；`index` 仅由构建器生成）、来源数量、`source_summary` 末尾 `Key Takeaways`、冲突组 `Contradictions / Updates` 双来源、对比页固定维度与引用占比、逐字引用、密钥扫描、mention 链接可解析与悬空阻断。
- 人工批准绑定当前草稿内容哈希；修订递增 revision 并清空批准；发布前重新审计并要求所有页面已批准且哈希一致。
- 写前保存 Docmost 完整快照到 `wiki_revisions`，写后回读按语义签名校验；写入或回读失败自动恢复已有页面、删除新建页面，批次中此前成功的页面按逆序恢复并回到已批准状态，失败修订记录保留错误信息（已脱敏）。
- 人工编辑保护：发布或回滚前比较 Docmost 当前内容签名与上次发布签名，不一致时标记 `human_edited`/`human_conflict` 并拒绝写入，不覆盖人工修改。
- 每次成功发布或回滚后由确定性构建器重建 `Wiki 知识库` 根页面的 `index` 目录（仅含已发布非 index 页面，顺序稳定）；根页面写入也执行快照、回读校验与失败恢复。

### 12.5 规范页决定文件与离线快照只读挂载

- 规范页决定文件（`canonical-decisions.json`）和离线快照/验收产物都只读使用，不得由服务写入。通过 `deploy/wiki/` 目录挂载决定文件：

```yaml
# deploy/docker-compose.yml -> services.ai-service.volumes
- ./wiki/canonical-decisions.json:/data/canonical-decisions.json:ro
```

  配合 `deploy/.env` 的 `LLM_WIKI_CANONICAL_FILE=/data/canonical-decisions.json` 生效。文件缺失、JSON 无效或 `canonical` 列表为空时，同步/生成/审计/发布均明确报错且不调用 LLM 或写入 Docmost。
- 离线备份快照（如 `backups/<timestamp>/` 或 `artifacts/acceptance/*.json`）仅在排障时以只读方式挂载给容器查看，例如 `- ./backups/<timestamp>:/data/offline-snapshot:ro`；服务不会向该挂载写入。Wiki 发布所需的在线快照始终保存在数据库 `wiki_revisions` 表中，回滚不依赖宿主机文件。
- 私有测试空间与 Pilot A/B 的验收摘要写入 `artifacts/acceptance/llm-wiki-core.json`，不包含密钥、密码或草稿正文；当环境缺少专用账号或课程语料时，相关真实环境检查项必须明确标记 `skipped`/`not_executed`，不得伪造结果。

## 13. LLM Wiki 查询模式（第 3 期）

第 3 期新增独立 Wiki BM25 索引与四种查询模式。Wiki 索引只包含已发布 Wiki 页面，复用现有 chunker/tokenizer/BM25 与 120 秒增量刷新，不引入向量库；草稿、已批准未发布与归档页面不会进入索引。权限过滤同时作用于 Wiki 索引与源检索，所有 `LLM_WIKI_*` 默认关闭。

### 13.1 四种模式

| 模式 | 行为 |
| --- | --- |
| `off`（默认） | 只走现有源文档检索与问答。即使 `LLM_WIKI_ENABLED=true`，`off` 仍不查询 Wiki 索引、不排除源索引中的 Wiki 子树，保持既有行为与提示词格式不变 |
| `prefer` | 先返回 Wiki 整理内容，再附排除 `Wiki 知识库` 子树后的源文档片段；两侧按配额合并（默认 top_k=8 时 Wiki 最多 4 条，另一侧补足剩余名额），不是二选一 |
| `fallback` | Wiki 有命中时只返回 Wiki 整理内容；Wiki 无命中或索引不可用时回退到排除 Wiki 子树的源检索 |
| `wiki_only` | 只查询 Wiki 索引并返回 Wiki 整理内容，不返回源文档片段；**实验对照用途**，健康状态 `experimental=true`，提示词明确标注实验模式，无命中返回无结果 |

- 总开关 `LLM_WIKI_ENABLED=false` 时，任何查询模式都等价于 `off`；未知或非法模式值安全回退 `off`。
- 非 `off` 模式刷新源索引时会排除 `LLM_WIKI_ROOT_TITLE`（默认 `Wiki 知识库`）在 `LLM_WIKI_SPACE`（默认 `general`）中的根页面及其后代页面；`off` 模式保持全量源索引与原单参数拉取方式。
- 只有在 Wiki 索引生效且模式非 `off` 时才会读取已发布 Wiki 页面；`off` 不读取 Wiki 索引。
- `/ai/chat` 初始上下文与 Agent `search_docs` 工具共用同一查询模式、权限集合与来源分区；Wiki 命中来源包含 `source=wiki`、`page_type`、`wiki_page_id` 与页面链接，原始文档来源保持原有键集合。
- 上下文分区为「Wiki 整理内容（优先参考）」与「原始文档片段」，分别使用 `[W1]`、`[D1]` 编号，方便回答区分来源；`off` 模式提示词与 SSE 事件契约不变。

### 13.2 启用、切换与回退

```bash
cd deploy
# 1. 在 .env 中设置（示例）：LLM_WIKI_ENABLED=true、LLM_WIKI_QUERY_MODE=prefer
# 2. 重建 ai-service 使配置生效
docker compose --env-file .env -f docker-compose.yml up -d ai-service
# 3. 检查查询状态与 Wiki 索引
curl -fsS http://127.0.0.1:3020/ai/healthz | python3 -m json.tool | grep -A12 wiki_query
```

- 管理员可调用 `POST /ai/index/refresh` 强制重建索引（响应包含 `wiki_query` 状态）；发布或回滚 Wiki 页面成功后也会自动刷新 Wiki 索引，刷新失败不影响发布/回滚结果，只会写入 `/ai/healthz.wiki_query.index.error`。
- 建议启用顺序：先完成发布闭环与已发布 Wiki 页面验收 → 设置 `LLM_WIKI_ENABLED=true` → 使用 `fallback` 或 `prefer` → 检查 `/ai/healthz.wiki_query.index.ready=true` 且 `pages`/`chunks` 合理 → 仅在对照实验时使用 `wiki_only`。
- 回退：将 `LLM_WIKI_QUERY_MODE` 改回 `off` 并重建 `ai-service` 即可恢复既有源检索与提示词；源检索不依赖 Wiki 索引可用性。

### 13.3 排障

- `/ai/healthz.wiki_query.index.ready=false`：查看 `index.error`（已脱敏）确认 Wiki store/表是否可用，执行 `python -m app.wiki.cli schema` 或重启 ai-service 后调用 `/ai/index/refresh`。
- `source_excludes_wiki=true` 但源检索仍返回 Wiki 子树：确认 `LLM_WIKI_SPACE`、`LLM_WIKI_ROOT_TITLE` 与实际根页面一致，并重启/强制刷新索引。
- `prefer` 只有源结果或只有 Wiki 结果：检查已发布 Wiki 页面是否存在可用 `docmost_page_id`、普通用户是否有该页面权限（无权限页面会被同时过滤），以及 Wiki 索引页数是否大于 0。
- `wiki_only` 无结果：该模式只查已发布 Wiki 页面且为实验对照用途；核对页面是否已发布并通过审计、查询词是否命中索引，或切回 `fallback`/`prefer`。
- 健康响应只暴露计数、模式与脱敏错误，不包含草稿正文、引用原文、密钥、密码或令牌。

## 14. LLM Wiki 评估体系（第 4 期）

第 4 期提供离线评估 CLI/模块 `python -m app.wiki.evaluation`，用于冻结盲评题集与旧题回归集、运行便宜基线 + 三组端到端对照并产出可复现脱敏产物。评估默认不触发真实 LLM：fixture 使用明确标记的合成题集、假 LLM/假 judge 与内存快照；真实题集必须来自授权课程语料并冻结为 `origin=frozen`。评估工具不修改 `/ai/chat`、SSE、查询模式或发布链。

### 14.1 默认关闭配置

`deploy/.env.example` 中新增配置默认均为关闭/零值，不会改变服务行为：

- `LLM_WIKI_EVAL_ENABLED=false`：真实评估总开关。
- `LLM_WIKI_EVAL_MAX_CALLS=0`、`LLM_WIKI_EVAL_MAX_TOKENS=0`：真实回答生成与 judge 调用的统一预算；0 表示未配置预算，真实运行会被记录为 `skipped`。
- `LLM_WIKI_EVAL_JUDGE_PROMPT_VERSION=llm-wiki-eval-judge-v1`：必须与协议 `judge.prompt_version` 一致。
- `LLM_WIKI_EVAL_JUDGE_MODEL=`：空表示复用 `LLM_MODEL`。
- `LLM_WIKI_EVAL_DATA_DIR=artifacts/evaluation/datasets`、`LLM_WIKI_EVAL_OUTPUT_DIR=artifacts/evaluation`：真实冻结题集与运行产物目录。

### 14.2 Fixture 验证（不调用真实 LLM）

```bash
cd ai-service
.venv/bin/python -m app.wiki.evaluation validate \
  --dataset tests/fixtures/evaluation/fixture-blind-v1.json \
  --dataset tests/fixtures/evaluation/fixture-legacy-v1.json \
  --protocol app/wiki/data/evaluation/protocol-v1.json

.venv/bin/python -m app.wiki.evaluation run --mode fixture \
  --dataset tests/fixtures/evaluation/fixture-blind-v1.json \
  --dataset tests/fixtures/evaluation/fixture-legacy-v1.json \
  --protocol app/wiki/data/evaluation/protocol-v1.json \
  --fixture-corpus tests/fixtures/evaluation/fixture-corpus-v1.json \
  --output ../artifacts/evaluation --run-id fixture-smoke --round 1
```

- fixture 产物目录 `artifacts/evaluation/<run-id>/` 包含 `manifest.json`、`protocol.json`、`datasets/*.json`、`results.json`、`metrics.json`、`report.md`，报告顶部明确标记 **FIXTURE / 非真实评估结论**；AI judge 判定固定 `provisional=true`，不冒充人工结论。
- fixture 模式只用假 LLM、假 judge 与内存 store，`real_llm_calls=0`、`llm.kind=fake`；不能把 fixture 指标当作真实评估结论。

### 14.3 真实评估（显式 opt-in + 预算）

真实运行只在同时满足以下条件时发起真实 LLM 调用：`.env` 设置 `LLM_WIKI_EVAL_ENABLED=true`；命令行显式 `--allow-llm`；提供正数 `--max-calls` 与 `--max-tokens`（或配置）；题集为授权语料冻结的 `origin=frozen`；可读取授权源快照与已发布 Wiki 快照；`LLM_BASE_URL`/`LLM_API_KEY` 已配置。任一条件不满足时，命令不发起真实调用，写出 `execution_status=skipped` 或 `not_executed` 的运行记录与原因码（`eval_disabled`、`llm_opt_in_required`、`budget_missing`、`missing_source_corpus`、`snapshot_unavailable`、`missing_published_wiki`、`missing_llm_credentials`），不得伪造真实指标。

- 当前仓库/本地环境没有授权课程语料与已发布 Wiki；真实题集与真实运行应记录为 `not_executed`/`skipped`（验收记录见 `artifacts/acceptance/llm-wiki-evaluation.json`）。
- 真实运行读取 PostgreSQL 只读快照（或显式 `--source-snapshot`/`--wiki-snapshot` 只读 JSON），统一排除 `Wiki 知识库` 子树构建源索引，并仅索引已发布 Wiki；不写源页、Wiki 表或 Docmost。
- 回答生成与 judge 调用统一计入预算；预算耗尽时立即停止、剩余题目标记 `not_executed`/`budget_exhausted`、`metrics_valid=false`、不宣称统计显著。
- 完整流程、指标定义与题目规则见 `docs/llm-wiki/evaluation.md`。

## 15. LLM Wiki 自动维护（第 5 期）

第 5 期在现有 Wiki 草稿/审阅/发布链之上增加自动维护调度器、变更账本、受控章节补齐、自动主题发现与 organizer 建议。**所有自动开关默认关闭**；不修改 Docmost 服务端镜像、MCP 12 工具契约、原始源页、已发布 Wiki 页面内容以及默认问答/查询/评估行为。

### 15.1 生效边界与安全默认

- 自动维护仅在 `LLM_WIKI_ENABLED=true` **且** `LLM_WIKI_AUTO_MAINTENANCE=true` 时生效；任一关闭时不启动调度器、不初始化新表、不写账本/任务/周期/主题、不调用 LLM、不改启动与现有健康接口。
- 自动发布 `LLM_WIKI_AUTO_PUBLISH` 默认 `false`：关闭时只保留草稿等待人工审阅。即使显式开启，也只有全部确定性校验（页面规则、逐字引用、密钥扫描、来源数量、链接/对比/摘要约束等）通过、草稿与任务来源/指纹一致且目标无人工保护时才可发布，并保留写前快照、回读校验、失败回滚与 `human_conflict` 跳过。
- `LLM_WIKI_ORGANIZER_ENABLED` 只生成 `merge`/`conflict`/`redirect`/`index_consistency` 建议，**不自动应用**；apply 必须管理员显式批准（API `{"approved": true}` 或 CLI `--approve`），merge/redirect 只建草稿、conflict 仅确认、index 走确定性索引重建。
- `LLM_WIKI_COMMENTS_ENABLED` 默认 `false`；第 5 期**不实现评论软边**，即使置 `true` 也不产生评论写入/同步/LLM 调用，健康与周期报告固定标记 `comments_soft_edge="not_implemented"`。
- 新增四张表 `wiki_pending_changes`、`wiki_jobs`、`wiki_cycles`、`wiki_topics` 以幂等 DDL 创建；既有六张 `wiki_*` 表结构与数据不变。

### 15.2 配置项

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `LLM_WIKI_AUTO_MAINTENANCE` | `false` | 自动维护开关；还需 `LLM_WIKI_ENABLED=true` |
| `LLM_WIKI_AUTO_PUBLISH` | `false` | 自动发布保护开关；建议先人工审阅后再评估开启 |
| `LLM_WIKI_ORGANIZER_ENABLED` | `false` | organizer 建议（只建议不自动应用） |
| `LLM_WIKI_AUTO_BACKFILL_CHAPTERS` | `false` | “第 N 章”来源摘要自动补齐 |
| `LLM_WIKI_AUTO_TOPIC_DISCOVERY` | `false` | entity/concept/comparison 自动主题发现 |
| `LLM_WIKI_COMMENTS_ENABLED` | `false` | 预留评论软边；第 5 期不实现（固定 `not_implemented`） |
| `LLM_WIKI_SCAN_INTERVAL` | `900` | 启动立即一轮后的扫描间隔（秒） |
| `LLM_WIKI_DEBOUNCE_SECONDS` | `120` | 源页变更入队防抖（秒） |
| `LLM_WIKI_LINT_INTERVAL` / `LLM_WIKI_DREAM_INTERVAL` | `86400` | 零 LLM 的确定性 lint/dream 轮转间隔（秒） |
| `LLM_WIKI_JOB_STALE_SECONDS` | `1800` | `applying` 任务超时回收阈值（秒） |
| `LLM_WIKI_MAX_ATTEMPTS` / `LLM_WIKI_MAX_JOBS` | `3` / `10` | 任务重试上限 / 单周期领取上限 |
| `LLM_WIKI_MAX_CALLS` / `LLM_WIKI_MAX_TOKENS` | `10` / `60000` | 每周期共享 LLM 预算；`<=0` 禁止真实 LLM 调用但允许确定性维护 |
| `LLM_WIKI_PROMPT_VERSION` | `llm-wiki-v1` | 提示词版本（参与输入指纹） |

### 15.3 启用顺序与人工批准 apply

```bash
cd deploy
# 1. 保持 LLM_WIKI_AUTO_PUBLISH=false，先在私有测试空间验证 dry 运行
#    .env 设置：LLM_WIKI_ENABLED=true
#               LLM_WIKI_AUTO_MAINTENANCE=true
#               LLM_WIKI_AUTO_BACKFILL_CHAPTERS=true（按需）
# 2. 重建 ai-service（lifespan 会异步确保新表并启动调度器）
docker compose --env-file .env -f docker-compose.yml up -d ai-service
# 3. 查看自动维护健康与最近周期
curl -fsS http://127.0.0.1:3020/ai/healthz | python3 -c \
  'import json,sys; print(json.dumps(json.load(sys.stdin)["wiki_auto_maintenance"], ensure_ascii=False, indent=2))'
# 4. 管理员可手动触发同一账本/预算周期（未生效返回 409，零写入）
curl -fsS -X POST -H "Authorization: Bearer <ADMIN_TOKEN>" \
  http://127.0.0.1:3020/ai/wiki/auto-maintenance/run
# 5. 查看周期、队列、主题与 organizer 建议；应用建议必须显式 approved=true
curl -fsS -H "Authorization: Bearer <ADMIN_TOKEN>" \
  http://127.0.0.1:3020/ai/wiki/auto-maintenance/organizer/suggestions
curl -fsS -X POST -H "Authorization: Bearer <ADMIN_TOKEN>" \
  -H 'Content-Type: application/json' -d '{"approved": true}' \
  http://127.0.0.1:3020/ai/wiki/auto-maintenance/organizer/suggestions/<ID>/apply
```

- CLI 等价入口（容器内执行）：`python -m app.wiki.cli auto-status`、`auto-run`、`auto-cycles`、`auto-queue`、`auto-topics`、`auto-organizer-suggestions`、`auto-apply-suggestion --id <ID> --approve`；未启用时 `auto-run` 退出码 2 且无副作用；缺少 `--approve` 退出码 2。
- `LLM_WIKI_AUTO_PUBLISH` 建议在自动补齐/主题草稿经人工审阅并确认校验门稳定后再考虑开启；开启后每次自动发布仍写 `wiki_revisions`、`approved_by="auto-maintenance"` 并自动刷新 Wiki 查询索引。人工编辑/冲突页（`human_edited`/`human_conflict`）会暂停并跳过，不覆盖内容。
- 关闭/回退：将 `LLM_WIKI_AUTO_MAINTENANCE=false`（或 `LLM_WIKI_ENABLED=false`）并重建 `ai-service`；lifespan 退出会取消调度任务。新表仅保留历史记录，不影响既有查询/问答/发布链。
- 详细运行手册、状态机/暂停原因、指纹与排障见 `docs/llm-wiki/auto-maintenance.md`；第 5 期单测全部使用假 LLM/内存 store/固定时间，无真实 LLM 调用。验收记录：`artifacts/acceptance/llm-wiki-auto-maintenance.json`（真实环境未执行项如实标记 `not_executed`）。
