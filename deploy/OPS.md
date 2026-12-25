# Docmost AI 运维手册

## 1. 环境与端口

- 唯一对外入口：Nginx `3020`（`/` Docmost、`/ai/` 多问智能体、`/mcp` MCP、`/signup` 个人令牌登录签发、`/api/register` 新用户注册接口（限流）、`/register` 站点注册页、`/drawio/` Draw.io 编辑器）。公网通过 Cloudflare Named Tunnel 访问 `https://docs.wattsentry.com.de`，`cloudflared` 容器主动出站连接 `nginx:3020`，无需路由器端口转发或入站端口；`APP_URL` 与隧道 Token（`CLOUDFLARE_TUNNEL_TOKEN`）配置在 `deploy/.env`。
- 内部服务仅容器网络可达：ai-service `3050`、mcp-service `3060`、editing-proxy `3052`；Draw.io 编辑器 `8080`、无头渲染 `8082`；Docmost `3000` 与 Langfuse `3030` 仅绑定 `127.0.0.1`。
- 密钥只存放在 `deploy/.env`（权限 600、已 gitignore）与令牌存储文件（权限 600），不写入仓库、镜像或插件配置。
- 界面语言：Docmost 原生支持简体中文，用户在 `Settings > Preferences > Language` 选择「中文 (简体)」，管理员在 `Settings > General > Default language` 设置工作区默认语言；AI 助教面板与入口文案内置简体中文/英文资源，跟随用户界面语言切换（缺少翻译时回退英文）。

## 2. 健康检查与探针

```bash
bash scripts/healthcheck.sh          # 直连 Docmost 3000、网关 3020、Postgres、Redis
curl -fsS http://127.0.0.1:3020/ai/health
curl -fsS http://127.0.0.1:3020/ai/healthz
curl -fsS http://127.0.0.1:3060/health
curl -fsS http://127.0.0.1:3052/health
```

`/ai/health` 返回索引状态与观测（Langfuse）状态；索引或 Langfuse 失败不会阻塞服务，但会在健康 JSON 中如实暴露。排障顺序：先直连容器端口证明应用正常，再检查网关 `nginx` 日志与上游解析（resolver 10 秒刷新）。

`/ai/healthz` 是聚合只读健康视图，服务存活时始终返回 HTTP 200，字段包括：

- `ok`、`built`、`chunks`：服务与索引基础状态。
- `index`：`ready`、`pages`、`chunks`、`error`。
- `links`：`pages`、`edges`、`by_kind`（`hierarchy`/`mention`/`link_internal`/`link_plain`）、`dangling`、`zero_incoming`、`error`、`updated_at`。
- `wiki`：规范页决定文件状态 `loaded`、`space`、`confirmed_at`、`counts`（`canonical`/`archived`/`pending_cleanup`）、`path`、`error`。
- `llm_wiki`：Wiki 状态 `enabled`、`prompt_version`、`schema_ready`、`counts`（源页/草稿/已批准/已发布/条目/引用/链接/修订）、`human_conflict`、`credentials_configured`、`last_error`（脱敏，不含草稿正文、引用原文、密钥、密码或令牌）。
- `wiki_query`：第 3 期查询状态 `configured_mode`、`effective_mode`、`experimental`、`source_excludes_wiki` 与 `index`（`ready`/`pages`/`chunks`/`error`；错误脱敏，不含草稿正文、引用原文、密钥、密码或令牌）。
- `langfuse`：观测服务健康状态。

索引、链接图、决定文件或 Wiki 建表异常只写入对应分节的错误字段，不会导致 5xx，也不影响既有 `/health` 与 `/ai/health` 字段。

## 3. 备份与恢复

- 生成备份：`bash scripts/backup.sh`，产出数据库转储、`storage` 目录、`env.token`（0600）、`tokens`（如存在）与 `checksums.sha256`，默认保留 7 份（`BACKUP_KEEP`）。
- 校验：`sha256sum -c backups/<时间戳>/checksums.sha256`。
- 恢复：停止自建服务 → 恢复 PostgreSQL 转储与 Docker 卷中的存储目录 → 将 `env.token` 放回 `deploy/.env` 并保持 600 权限 → 启动 compose → 执行健康检查与 `scripts/smoke-docmost.sh`。

## 4. 发布与回滚

- 发布：`scripts/release.sh <标签>` 构建前端补丁镜像、更新 `DOCMOST_IMAGE`、执行 `docker compose up -d` 并做网关心跳；成功后记录 `.last-release-tag`。
- 回滚：`scripts/release.sh <上一标签>`（或直接修改 `deploy/.env` 中 `DOCMOST_IMAGE` 后 `docker compose up -d`），确认网关返回 200。
- 前端补丁构建：`NPM_REGISTRY=https://mirrors.cloud.tencent.com/npm/ scripts/build-frontend-patches.sh`，输出产物校验值 `checksum.txt`。

## 5. 令牌轮换演练

按“停服务 → 改文件/管理命令 → 启动”的流程执行，管理命令从不输出令牌明文：

```bash
bash scripts/token-rotation-drill.sh
```

演练步骤：
1. 签发新团队只读令牌（写入 600 权限文件）并保留旧令牌。
2. `python -m app.token_cli list` 只显示名称、八位编号、到期时间，确认不包含令牌值。
3. `python -m app.token_cli revoke <旧八位编号>` 撤销旧令牌。
4. 重启 MCP 服务加载新令牌存储，确认新令牌有效、旧令牌被拒绝。

个人令牌通过 `/signup` 登录签发，30 天滑动续期，凭据使用 `MCP_TOKEN_SECRET` 加密保存，Docmost 会话失效时自动重登。

## 6. 观测（Langfuse）

- 自托管 Langfuse 项目名固定为 `Docmost AI`，密钥只在 `deploy/.env`；模型 `deepseek-flash` 价格定义：输入 0.32 USD/百万 token、缓存读 0.032 USD/百万 token、输出 0.522486 USD/百万 token（样例 255/768/37 token 折算 0.000125508 美元）。
- 问答或重新生成各上报一条追踪记录（根跨度包含问题/页面/思考档位/最终回答，模型调用为 generation，工具调用为 span），输入输出脱敏并截断到 2 万字符。
- Langfuse 未配置或不可达时静默降级为空操作，不影响问答；`/ai/health` 的 `observability` 字段显示 `disabled`/`ready`/`degraded`。FastAPI 自身遥测通过 `OTEL_SDK_DISABLED=true` 关闭。

## 7. Draw.io 无头渲染服务（宿主机 8082）

- 启动：在仓库根目录执行 `scripts/start-drawio-render.sh`（内部执行 `node drawio-render/server.mjs`，使用本机 Playwright Chromium 打开自托管 Draw.io `export3.html` 导出 SVG，并把内嵌 XML 压缩为纯 ASCII）。
- 健康检查：`curl http://127.0.0.1:8082/health`，返回 `{"status":"ok","service":"drawio-render"}`。
- 渲染接口：`POST http://127.0.0.1:8082/render`，JSON `{"source":"...","diagram_type":"xml|mermaid"}`。
- `deploy/.env` 的 `DRAWIO_RENDER_URL=http://172.20.0.1:8082` 供容器访问宿主机；若本机缓存 Chromium 路径不同，可设置 `CHROMIUM_PATH`。
- 2026-12-22 验收环境无法访问 GitHub 下载 drawio-desktop，因此使用 Chromium 方案；`drawio-render/render_server.py` 与 `Dockerfile` 保留为 drawio-desktop+xvfb 备用实现。

## 8. 宿主机数据库客户端（DBeaver）

- 启动只监听 `127.0.0.1:5432` 的 TCP 转发容器：`bash scripts/start-db-proxy.sh`（目标为 compose 网络内的 `db:5432`，不改动 `db` 服务配置，也不需要重启数据库容器）。
- DBeaver 新建 PostgreSQL 连接：Host `127.0.0.1`，Port `5432`，Database `docmost`，User `docmost`，Password 取自 `deploy/.env` 的 `DB_PASSWORD`；SSL 关闭。
- 停止转发：`docker rm -f docmost-db-proxy`。
- 若未来需要 Docker 原生端口映射，可在 `docker compose` 的 `db` 服务添加 `ports: ["127.0.0.1:5432:5432"]` 并重建 `db`；重建前请先移除转发容器避免端口冲突。

## 9. 新用户自助注册

- 入口：前端 `/register` 注册页与登录页注册链接；接口为 Nginx 同源 `/api/register`（`GET` 返回 `{enabled, requiresCode}`，`POST` 提交注册），转发到 mcp-service。`/signup` 仍为个人 MCP 令牌登录页，二者互不影响。
- 配置：`REGISTRATION_ENABLED=false` 为安全默认值，在 `deploy/.env` 设为 `true` 后重启 mcp-service 开启；可选 `REGISTRATION_CODE` 设置注册邀请码（服务端常量时间比较）。mcp-service 同时读取 `DOCMOST_ADMIN_EMAIL` 与 `DOCMOST_ADMIN_PASSWORD`（与 editing-proxy 共用），管理员须具备成员管理权限。
- 开启与验证：
  ```bash
  cd deploy
  docker compose --env-file .env -f docker-compose.yml up -d mcp-service nginx
  curl -fsS http://127.0.0.1:3020/api/register
  ```
  返回 `{"enabled":true,"requiresCode":...}` 即生效；关闭注册时将 `REGISTRATION_ENABLED=false` 并重启 mcp-service 即可，前端入口会随配置隐藏，已有账号不受影响。
- 限流与安全：网关对 `/api/register` 按客户端来源限制 `5r/m`、`burst=3`，超限返回 429，上游失败返回可读 502 JSON。新用户固定为 `member` 角色；接口不记录明文密码，错误响应不包含管理员凭据或内部细节。公网暴露环境下建议同时设置 `REGISTRATION_CODE`。
- 管理员凭据轮换：`DOCMOST_ADMIN_PASSWORD` 同时影响 editing-proxy 与注册接口；修改 `deploy/.env` 后需重建这两个服务（`docker compose ... up -d editing-proxy mcp-service`），并重启 mcp-service 清除内存中的管理员会话。
- 审计与邮件差异：注册通过管理员创建临时邀请并接受邀请完成，审计记录来源表现为邀请（接受时记录 `USER_CREATED`）；自托管未配置 SMTP 时邮件驱动为 `log`，不会真正发出邀请邮件，失败时临时邀请会被撤销清理。自托管下不强制邮箱验证。

## 10. 只读页面审计与规范页决定文件（第 1 期基线）

- 只读审计：在 `ai-service` 容器内执行，只做 `SELECT`，不写库、不修改页面内容或 `updated_at`，报告不包含页面正文：
  ```bash
  cd deploy
  docker compose --env-file .env -f docker-compose.yml exec -T ai-service \
    python -m app.wiki.audit > /tmp/docmost-audit.json
  ```
  报告 JSON 字段：`pages`、`total_chars`、`empty_pages`、`duplicate_candidates`（`by_title`/`by_content`）、`links`（与 `/ai/healthz` 的 `links` 相同）与 `canonical`（决定文件状态）。也可指定 `--database-url`、`--canonical-file` 或 `--output` 参数；容器内默认使用环境变量 `DATABASE_URL`。
- 规范页决定文件：
  - 镜像内置默认文件位于容器 `/app/app/wiki/data/canonical-decisions.json`（仓库 `ai-service/app/wiki/data/canonical-decisions.json`），结构为 `{"space","confirmed_at","canonical","archived","pending_cleanup"}`，默认列表为空。
  - 可用环境变量 `LLM_WIKI_CANONICAL_FILE` 覆盖路径。文件缺失时 `/ai/healthz` 的 `wiki.error` 为 `missing`，格式无效时为 `invalid: ...`，`wiki.loaded=false`，服务与审计仍可正常运行。
  - 只读挂载覆盖（无需重建镜像）：先把填写好的决定文件放到宿主机 `deploy/wiki/canonical-decisions.json`，在 `deploy/.env` 设置 `LLM_WIKI_CANONICAL_FILE=/data/canonical-decisions.json`，再在 `deploy/docker-compose.yml` 的 `ai-service` 下增加只读挂载（环境变量已由 compose 透传）：
    ```yaml
    volumes:
      - ./wiki/canonical-decisions.json:/data/canonical-decisions.json:ro
    ```
    执行 `docker compose --env-file .env -f docker-compose.yml up -d ai-service` 后，通过 `curl -fsS http://127.0.0.1:3020/ai/healthz` 检查 `wiki.loaded=true` 与 `counts`。挂载为只读，应用不会写入该文件；修改宿主机文件后重启或刷新即可生效。

## 11. LLM Wiki 核心闭环、发布与回滚（第 2 期）

- 默认状态：所有 `LLM_WIKI_*` 开关与 `DOCMOST_WIKI_*` 凭据在 `deploy/.env.example` 和 compose 中默认关闭/为空；`LLM_WIKI_ENABLED=false` 时生成、导入、修订、批准、发布、回滚均在 LLM/Docmost 调用前拒绝。查询模式默认 `off`（语义见第 12 节），自动维护/自动发布/organizer/自动章节/自动主题/评论软边全部保持 `false`，第 2 期仅支持人工审阅与人工触发发布。
- 启动建表：ai-service 启动时对 `wiki_source_pages`、`wiki_pages`、`wiki_items`、`wiki_citations`、`wiki_links`、`wiki_revisions` 执行幂等 `CREATE TABLE IF NOT EXISTS`，不修改既有表；建表失败不阻塞服务，`/ai/healthz.llm_wiki.schema_ready=false` 且 `last_error` 显示脱敏原因。也可执行 `python -m app.wiki.cli schema` 手动幂等建表。
- 专用账号与 Wiki 子树：
  - 创建专用非管理员 Docmost 账号并写入 `deploy/.env` 的 `DOCMOST_WIKI_EMAIL`/`DOCMOST_WIKI_PASSWORD`（文件保持 600 权限）。不要使用 `DOCMOST_ADMIN_EMAIL` 或 MCP 写工具发布。
  - 仅授予目标空间（默认 `general`）`Wiki 知识库` 子树的最小编辑权限；发布器只更新 `wiki_pages` 中已记录 Docmost 页面标识的页面，并只把新页面创建为根页面子页面。
  - 根页面必须预先在目标空间手动创建为顶级页面，标题精确匹配 `LLM_WIKI_ROOT_TITLE`（默认 `Wiki 知识库`）；缺失时发布返回 `未找到 Wiki 知识库根页面`，没有任何写入。
- 管理员 CLI（在 `deploy/` 下通过 compose exec 执行，输出 JSON，`export --format markdown` 输出 Markdown）：
  ```bash
  docker compose --env-file .env -f docker-compose.yml exec -T ai-service python -m app.wiki.cli status
  docker compose --env-file .env -f docker-compose.yml exec -T ai-service python -m app.wiki.cli sync-sources
  docker compose --env-file .env -f docker-compose.yml exec -T ai-service python -m app.wiki.cli generate --source-page-id <PAGE_ID>
  docker compose --env-file .env -f docker-compose.yml exec -T ai-service python -m app.wiki.cli generate --topic "<主题>" --page-type synthesis
  docker compose --env-file .env -f docker-compose.yml exec -T ai-service python -m app.wiki.cli list-drafts
  docker compose --env-file .env -f docker-compose.yml exec -T ai-service python -m app.wiki.cli export <DRAFT_ID> --format markdown
  docker compose --env-file .env -f docker-compose.yml exec -T ai-service python -m app.wiki.cli audit <DRAFT_ID>
  docker compose --env-file .env -f docker-compose.yml exec -T ai-service python -m app.wiki.cli import /data/draft.json
  docker compose --env-file .env -f docker-compose.yml exec -T ai-service python -m app.wiki.cli revise <DRAFT_ID> /data/draft-v2.json
  docker compose --env-file .env -f docker-compose.yml exec -T ai-service python -m app.wiki.cli approve <DRAFT_ID> --actor admin
  docker compose --env-file .env -f docker-compose.yml exec -T ai-service python -m app.wiki.cli publish <DRAFT_ID> --actor admin
  docker compose --env-file .env -f docker-compose.yml exec -T ai-service python -m app.wiki.cli rollback <DRAFT_ID> --to-revision 1 --actor admin
  ```
  排查时可加 `--database-url`、`--canonical-file` 或在本地加 `--memory`（仅演示/测试）；生产数据库数据保存在 `db_data` 卷。
- 发布流程与状态：
  - 草稿仅存 `wiki_*` 表；`audit` 只更新引用/链接校验结果，`export` 只读，`revise` 递增 revision 并清空批准，`approve` 重新审计通过后绑定当前内容哈希。
  - `publish` 要求全部页面已批准且批准哈希一致，重新审计并在写入前完成链接依赖拓扑排序与凭据检查；存在循环链接或悬空链接时零写入拒绝。
  - 每次写入前保存完整 Docmost 快照到 `wiki_revisions`，写入 `format=json` ProseMirror 并回读按语义签名校验；写入或回读失败自动恢复已有页面内容/标题、删除失败新建页，批次中此前成功页面按逆序恢复并回到已批准状态，失败修订以 `status=failed` 记录。
  - 发布或回滚已有页面前比较当前 Docmost 内容签名与上次发布签名；若被人工编辑，标记 `human_edited=true`/`human_conflict=true` 并拒绝覆盖。此时 `/ai/healthz.llm_wiki.human_conflict` 计数增加，需人工核对 Docmost 页面后处理，不要绕过保护强制覆盖。
  - 成功发布或回滚后自动重建 `Wiki 知识库` 根页的 `index` 目录（仅含当前已发布非 index 页面，按 slug/title 稳定排序）；根页面写入同样保存快照、回读校验，失败时恢复根页面并报错。
- 排障：
  - `/ai/healthz.llm_wiki.schema_ready=false`：检查数据库连接与 `last_error`；修复后重启 ai-service 或执行 `cli schema`。
  - `credentials_configured=false` 或发布报凭据错误：确认 `DOCMOST_WIKI_EMAIL`/`DOCMOST_WIKI_PASSWORD` 已配置并重建 ai-service；错误信息不会回显密码或登录令牌。
  - 发布报“未找到 Wiki 知识库根页面”：确认目标空间 slug、根页标题和专用账号对该页面的编辑权限。
  - 发布报 `human_conflict`：先在 Docmost 中确认人工修改内容；必要时用 `export`/`audit`/`revise` 走新的批准流程，或使用 `rollback` 回滚到指定内容修订（回滚同样受人工冲突保护）。
  - 回读失败：检查 `wiki_revisions` 中最近 `status=failed` 记录（错误已脱敏），核对 Docmost 对应页面是否已自动恢复；再次发布前先重新 `audit`/`approve`。
  - 迁移与回退：恢复上一 ai-service 镜像即可；`wiki_*` 为新增表且默认无写入，不影响既有服务。已发布 Wiki 页面可用 `rollback` 或按 `wiki_revisions` 快照人工恢复，源页不被修改。
- 只读挂载与验收：
  - 规范页决定文件覆盖同第 10 节：`deploy/wiki/canonical-decisions.json` 以 `:ro` 挂载，`LLM_WIKI_CANONICAL_FILE` 指向容器内路径；文件缺失/无效/规范列表为空时同步、生成、审计、发布均拒绝。
  - 离线备份/验收快照（如 `backups/<timestamp>/`、`artifacts/acceptance/*.json`）仅按需只读挂载查看，例如 `- ./backups/<timestamp>:/data/offline-snapshot:ro`；应用不会写入该挂载。在线发布/回滚快照保存在数据库 `wiki_revisions`，不依赖该挂载。
  - 真实环境 mention 写入/反链实验与 Pilot A/B 仅在私有测试空间、且具备专用账号与课程语料时执行；否则验收记录 `artifacts/acceptance/llm-wiki-core.json` 明确标记 `skipped`/`not_executed`，不得伪造发布结果。验收记录不包含密钥、密码、令牌或草稿正文。

## 12. LLM Wiki 查询模式与索引（第 3 期）

- 默认与生效边界：`LLM_WIKI_QUERY_MODE` 默认 `off`，取值为 `off`/`prefer`/`wiki_only`/`fallback`，非法值安全回退 `off`；仅 `LLM_WIKI_ENABLED=true` 时查询模式生效。`LLM_WIKI_ENABLED=true` 且模式为 `off` 时仍保持既有检索、提示词与源索引（不排除 Wiki 子树、不读取 Wiki 索引）不变。
- 模式语义：
  - `off`：只走现有源文档检索与问答。
  - `prefer`：先返回 Wiki 整理内容，再附排除 `Wiki 知识库` 子树后的源文档片段；两侧按配额合并（默认 `top_k=8` 时 Wiki 最多 4 条，另一侧补足剩余名额），不是二选一。
  - `fallback`：Wiki 有命中时只返回 Wiki；无命中或 Wiki 索引不可用时回退到排除 Wiki 子树的源检索。
  - `wiki_only`：只查询 Wiki 索引，不返回源文档片段；**实验对照用途**，健康与提示词均标明实验模式，无命中返回无结果。
- 独立 Wiki BM25 索引与权限：
  - 仅索引 `status=published` 的 Wiki 页面，草稿、已批准未发布、归档页面不进入任何索引、答案、来源或 `search_docs` 工具结果。
  - 复用现有 chunker/tokenizer/BM25 与 120 秒增量刷新，不引入向量库；Wiki 索引与源索引相互独立。
  - 非 `off` 模式刷新源索引时通过只读查询读取父页面关系，排除目标空间中 `LLM_WIKI_ROOT_TITLE`（默认 `Wiki 知识库`）根页面及其后代；`off` 保持原全量源索引。
  - 当前用户的 Docmost 页面权限同时过滤 Wiki 索引与源检索；普通用户不可访问的已发布 Wiki 页面不会返回，发布页缺少 `docmost_page_id` 时同样对普通用户不可见（安全优先）。
  - `/ai/chat` 初始检索与 `search_docs` 共用同一请求内确定的模式、权限集合与来源路由；Wiki 来源包含 `source=wiki`、`page_type`、`wiki_page_id` 与链接，原始文档来源保持原有字段；上下文分为「Wiki 整理内容（优先参考）」与「原始文档片段」，保持 SSE 事件契约不变。
- 健康与刷新：
  - `/ai/healthz.wiki_query` 字段：`configured_mode`（规范化配置值）、`effective_mode`（受 `LLM_WIKI_ENABLED` 约束）、`experimental`（`wiki_only` 为 true）、`source_excludes_wiki`（非 `off` 为 true）与 `index`（`ready`/`pages`/`chunks`/`error`）。既有 `wiki`、`llm_wiki`、`index`、`links` 以及 `/health`、`/ai/health` 字段不变。
  - `off` 模式不刷新 Wiki 索引，`index` 保持 `ready=false`、`pages=0`、`chunks=0`、`error=""`；非 `off` 模式下刷新失败保留原有源检索可用，只记录脱敏错误并置 `ready=false`。
  - Wiki 发布或回滚成功后自动强制刷新 Wiki 索引；管理员调用 `POST /ai/index/refresh` 同时刷新源索引、链接图与（非 `off`）Wiki 索引，响应追加 `wiki_query` 状态且保留既有字段。刷新失败不影响发布/回滚结果。
- 切换与回退步骤：
  ```bash
  cd deploy
  # 将 .env 中 LLM_WIKI_ENABLED=true、LLM_WIKI_QUERY_MODE 设为 prefer/fallback/wiki_only
  docker compose --env-file .env -f docker-compose.yml up -d ai-service
  curl -fsS http://127.0.0.1:3020/ai/healthz
  # 管理员强制刷新索引（可选）
  curl -fsS -X POST -H "Authorization: Bearer <ADMIN_TOKEN>" http://127.0.0.1:3020/ai/index/refresh
  ```
  运行中修改模式需重建/重启 `ai-service` 并等待 TTL 或强制刷新；回退时将 `LLM_WIKI_QUERY_MODE=off` 并重建 `ai-service`，即可恢复既有源检索与提示词。
- 排障：
  - `/ai/healthz.wiki_query.index.ready=false`：查看脱敏 `index.error`，确认 `wiki_*` 表已建、Wiki store 可读；修复后重启或调用 `POST /ai/index/refresh`。`index.error` 不包含草稿正文、引用原文、密钥、密码或令牌。
  - `source_excludes_wiki=true` 但源检索仍出现 Wiki 子树页面：核对 `LLM_WIKI_SPACE` 与 `LLM_WIKI_ROOT_TITLE` 是否与目标空间实际根页面标题精确一致，随后重启并强制刷新索引。
  - `prefer` 只返回单侧或 `wiki_only` 无结果：确认已发布 Wiki 页面数量、权限过滤（普通用户仅可见有权限页面）、查询词是否被 BM25 命中；`wiki_only` 仅用于实验对照，可切回 `fallback`/`prefer`。
  - 健康页 `llm_wiki` 与 `wiki_query` 分开：前者为第 2 期草稿/发布健康，后者为查询模式与 Wiki 索引状态，互不覆盖。

## 13. LLM Wiki 评估运行与排障（第 4 期）

- 默认安全：`LLM_WIKI_EVAL_ENABLED=false`，`LLM_WIKI_EVAL_MAX_CALLS=0`，`LLM_WIKI_EVAL_MAX_TOKENS=0`；默认不创建评估产物、不调用真实 LLM，不影响 `/ai/chat`、查询模式、索引或发布链。评估为离线 CLI，不新增 HTTP 路由。
- Fixture 验证（测试工具正确性与可复现性，不调用真实 LLM）：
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
  产物在 `artifacts/evaluation/<run-id>/`，报告必须显著显示 fixture 警示与 provisional 声明；fixture 结果不得当作真实结论。
- 题集冻结与复核：
  - 真实题集由授权课程语料按 `docs/llm-wiki/evaluation.md` 的生成→双人独立标注→owner 裁决流程准备；旧题回归集（25 简单 + 18 改写）与盲评集（80 题：65 跨文档 + 15 单文档）分开标识、分别报告，禁止合并。
  - `validate` 校验 schema、精确题数/类别、唯一 ID、gold 字段/引用、标注/裁决记录与协议匹配；`freeze --input draft.json --output frozen.json --version <version>` 输出 `origin=frozen` 不可变版本并拒绝覆盖已有/输入文件。冻结题集不要提交到仓库（放在 gitignored 的 `artifacts/evaluation/datasets/` 或外部只读目录）。
- 真实运行前置与预算：
  - 需要 `.env` 中 `LLM_WIKI_EVAL_ENABLED=true`、`LLM_WIKI_EVAL_MAX_CALLS>0`、`LLM_WIKI_EVAL_MAX_TOKENS>0`（或 CLI `--max-calls/--max-tokens`）、CLI `--allow-llm`、已配置 `LLM_BASE_URL`/`LLM_API_KEY`，以及冻结题集、授权只读源快照与非空已发布 Wiki 快照。
  - 推荐命令（示例，输出目录按需）：
    ```bash
    cd ai-service
    .venv/bin/python -m app.wiki.evaluation run --mode real \
      --dataset ../artifacts/evaluation/datasets/<version>/blind.json \
      --dataset ../artifacts/evaluation/datasets/<version>/legacy.json \
      --protocol app/wiki/data/evaluation/protocol-v1.json \
      --allow-llm --max-calls 700 --max-tokens 2000000 \
      --output ../artifacts/evaluation --round 1
    ```
  - 真实运行读取 PostgreSQL 只读快照（或 `--source-snapshot`/`--wiki-snapshot` 只读 JSON）；源快照在所有臂（含 `search_only`）统一排除 `LLM_WIKI_ROOT_TITLE`/`LLM_WIKI_SPACE` 指定的 `Wiki 知识库` 子树，Wiki 只使用 `status=published`，不写任何页面或表。
  - 回答与 judge 共用预算；`skipped`/`not_executed` 写原因码且真实调用与预算使用为 0；预算耗尽写 `partial`/`budget_exhausted`、`metrics_valid=false`、退出码 2，不宣称统计显著。
- 产物与脱敏：
  - `<run-dir>/manifest.json`：题集/协议哈希、回合、模式/状态、各臂查询模式/提示词版本、模型名与配置就绪标记（不含密钥）、源/Wiki 快照计数与哈希（说明排除 Wiki 子树与已发布过滤）、预算使用、时间、代码版本、`skip_reasons`、人工裁决是否提供、脱敏标记。
  - `results.json` 仅含题目 ID/状态/回答哈希与长度/引用映射/检索命中 ID 与分数/gold 覆盖结果/结构化 judge 判定/失败码，不含原始回答、证据/文档正文或 judge 自由文本理由；`metrics.json` 与 `report.md` 分开输出盲评与旧题回归，并明确 AI provisional 与人工裁决 overlay 统计。
  - 产物不含密钥、密码、真实 `.env` 内容、连接串凭据、课程文档正文；`artifacts/` 保持 gitignored，可按需清理，不影响服务运行数据。
- 常见错误/排障：
  - `eval_disabled` / `llm_opt_in_required` / `budget_missing`：对应真实开关、`--allow-llm` 或正数预算未配置；确认配置后重跑，不要为绕过检查直接调用外部 API。
  - `missing_source_corpus` / `missing_published_wiki` / `snapshot_unavailable`：当前无授权语料或已发布 Wiki，或只读快照不可读；先完成授权语料导入与 Wiki 发布/验收，或记录为 `not_executed`。
  - `missing_llm_credentials`：`LLM_BASE_URL`/`LLM_API_KEY` 未配置；日志与产物不记录密钥。
  - `judge_invalid_output`/`unjudged`：judge 输出无法解析或缺少字段，按不正确计并记录失败码；检查协议 judge 版本是否与配置一致。
  - 现有文档测试与生产服务不读取评估开关；评估问题不影响 `/ai/chat`、`/ai/healthz` 或发布链，回滚只需保持评估开关关闭并删除不需要的 `artifacts/evaluation/` 目录。

## 14. LLM Wiki 自动维护与排障（第 5 期）

- 默认与生效边界：`LLM_WIKI_AUTO_MAINTENANCE=false`，自动发布/organizer/自动章节/自动主题/评论软边全部默认关闭。仅当 `LLM_WIKI_ENABLED=true` 且 `LLM_WIKI_AUTO_MAINTENANCE=true` 时启用调度器与新表：
  - 启用后 lifespan 先幂等创建 `wiki_pending_changes`、`wiki_jobs`、`wiki_cycles`、`wiki_topics`（不改既有六张 `wiki_*` 表），成功后立即执行一轮 `trigger="startup"`，之后每 `LLM_WIKI_SCAN_INTERVAL`（默认 900 秒）执行 `trigger="schedule"`；退出时取消调度任务。
  - 默认关闭或 schema 初始化失败时不启动调度器、不写新表、不调用 LLM、不写入 Docmost；健康分节静态返回 `disabled`/错误（错误脱敏，不影响既有 `/health`、`/ai/health`、`/ai/healthz` 其他分节）。
  - lint/dream 按 `LLM_WIKI_LINT_INTERVAL`/`LLM_WIKI_DREAM_INTERVAL`（默认 86400 秒）轮转，均为零 LLM 的确定性本地审计；无变更周期 `llm_calls=0`。
- 状态机、账本与暂停原因：
  - 源页快照只读检测 `added/content_changed/category_changed/removed`，写入 `wiki_pending_changes`（含 `dedupe_key`、`fingerprint`、防抖 `available_at`）；同来源同内容同变化类型在活动状态不重复入队；删除/归档不自动删除或改写既有 Wiki 页，而是记为 `source_removed`/`awaiting_manual_review` 暂停。
  - 变更与任务共享 `pending`/`applying`/`done`/`failed`/`paused`；单周期最多领取 `LLM_WIKI_MAX_JOBS` 个，其余记入 `deferred`；`LLM_WIKI_MAX_ATTEMPTS` 限制重试；`applying` 超过 `LLM_WIKI_JOB_STALE_SECONDS` 先回收为可重试或失败（`timeouts`/`stale_recovered`）；领取与更新带 `claimed_by`/`claimed_at` 乐观校验，周期使用 store 锁互斥（Postgres advisory lock）。
  - 暂停原因：`human_conflict`、`human_edited`、`source_removed`、`awaiting_manual_review`；人工保护页在调用 LLM 前即暂停。
- 周期预算、幂等与报告：
  - 每周期共享 `LLM_WIKI_MAX_CALLS`/`LLM_WIKI_MAX_TOKENS` 预算；耗尽立即停止新 LLM 调用、保留待办并记录 `llm.exhausted=true`、`deferred`。`<=0` 预算不发起真实 LLM 调用，但确定性维护仍可执行。
  - LLM 成功后先持久化结果到任务 `result_json`，再落草稿/指针/主题；重试复用已持久化结果或既有草稿，不重复成功 LLM 调用；自动发布前检查已发布状态，失败重试不重复发布成功版本。
  - 每周期写 `wiki_cycles`（触发方式、操作者、状态、预算/使用、`cycle_report`、脱敏错误）；`cycle_report` 包含 `source_changes`、`jobs`、`pause_reasons`、`retries`、`timeouts`、`deferred`、`llm`、`drafts`、`topics`、`organizer`、`auto_publish`、`lint`、`dream`、`comments_soft_edge`、`errors`。
- 章节补齐与主题发现：
  - `LLM_WIKI_AUTO_BACKFILL_CHAPTERS=true` 仅处理规范来源中标题匹配“第 N 章”（阿拉伯/中文数字）的页面；输入指纹含提示词版本/hash 与来源内容 hash；已处理且未变更不重复调用；内容/提示词变化或 A→B→A 回流时更新既有草稿不重复建页；非章节页不处理。
  - `LLM_WIKI_AUTO_TOPIC_DISCOVERY=true` 发现 `entity`/`concept`/`comparison` 并记录到 `wiki_topics`；标题/别名/反向对比（`A vs B` 与 `B vs A` 同键）及既有页面/归档主题去重；全量扫描与候选草稿指纹均含提示词 hash 与相关源内容指纹；归档/非规范来源不参与。
- organizer 仅建议与受控 apply：
  - `LLM_WIKI_ORGANIZER_ENABLED=true` 时只生成 `merge`/`conflict`/`redirect`/`index_consistency` 建议（仅摘要/ID/slug/哈希元数据，无正文），不自动应用、不写页面/索引、不调用 LLM；同状态指纹不重复生成。
  - 管理员通过 API `POST /ai/wiki/auto-maintenance/organizer/suggestions/{id}/apply`（必须 `{"approved": true}`）或 CLI `auto-apply-suggestion --id ID --approve` 显式批准；未批准 400/退出码 2，未找到 404，目标变化/冲突 409 或非 0。`merge`/`redirect` 仅生成并通过审计草稿（不自动发布），`conflict` 仅确认，`index_consistency` 走既有索引快照/回读/回滚，遇人工保护页跳过并记录；重复 apply 幂等。
- 自动发布保护：
  - `LLM_WIKI_AUTO_PUBLISH=true` 时草稿还须通过 `validate_draft` 全部规则（页面类型、逐字引用、密钥扫描、来源数量、链接解析、对比/摘要约束等）且草稿来源/指纹与任务一致；随后通过既有 `audit_draft` → `approve_draft(actor="auto-maintenance")` → `WikiPublisher.publish`。关闭时只留草稿；校验失败/源绑定不一致跳过并记录 `validation_failed`；写前快照、回读签名校验、失败自动回滚、revision 与 `human_conflict` 检测全部保留；人工编辑/冲突或 Docmost 漂移跳过并暂停，不覆盖人工内容。
- 健康与管理入口：
  - `/ai/healthz.wiki_auto_maintenance` 字段：`configured/enabled/effective/scheduler_running/status/schema_ready/current_cycle/latest_cycle_report/queue{pending,applying,failed,paused,done,paused_reasons}/retries/timeouts/deferred/llm{calls,tokens,budget_max_calls,budget_max_tokens,budget_exhausted}/auto_publish{enabled,published,skipped,rolled_back}/comments_soft_edge/last_error`；retries/timeouts/deferred 与 LLM/自动发布统计取最近周期口径，队列/暂停原因取队列累计，错误统一 `sanitize_error_text` <=300 字符；禁用时不查询新表。
  - 管理路由（均需管理员）：`GET /ai/wiki/auto-maintenance/status|cycles|queue|topics|organizer/suggestions`，`POST /ai/wiki/auto-maintenance/run`（未生效 409 `auto_maintenance_disabled`，周期忙 409 `cycle_running`，零写入），`POST .../organizer/suggestions/{id}/apply`。
  - CLI：`python -m app.wiki.cli auto-status|auto-run [--actor]|auto-cycles [--limit]|auto-queue [--status]|auto-topics [--limit]|auto-organizer-suggestions|auto-apply-suggestion --id ID --approve [--actor]`。
- 排障与关闭：
  - 健康 `status=disabled`：确认 `LLM_WIKI_ENABLED=true` 且 `LLM_WIKI_AUTO_MAINTENANCE=true`，再重建 `ai-service`。
  - `status=error` 且 `schema_ready=false`：检查数据库连接/权限与脱敏 `last_error`，确认 `wiki_*` 建表可用；修复后重启 ai-service。schema 失败不会阻断既有接口。
  - `scheduler_running=false` 但 effective=true：检查 lifespan 日志中 schema 初始化是否失败或 `start_auto_maintenance_scheduler` 是否被测试注入关闭。
  - 队列 `failed`/`paused`：查看 `/ai/wiki/auto-maintenance/queue?status=...` 或 CLI `auto-queue` 的脱敏错误；`human_edited`/`human_conflict` 需人工核对 Docmost 页面后走现有审阅/修订/回滚流程，不要绕过保护；`source_removed` 确认为源页移除或归档，必要时人工处理既有 Wiki 页；`awaiting_manual_review` 核实归档/非规范分类。
  - 预算耗尽：查看 `llm.budget_exhausted=true` 与 `deferred`，任务会保留待下轮；确认 `LLM_WIKI_MAX_CALLS`/`LLM_WIKI_MAX_TOKENS` 后重启；`<=0` 时只会执行确定性 lint/dream/organizer。
  - 自动发布被跳过：查看 `cycle_report.auto_publish.skipped`、`reasons` 与任务 `publish_skipped`/`publish_error_codes`；校验失败保留草稿供人工审阅，冲突/漂移页保持人工保护。
  - 关闭/回退：将 `LLM_WIKI_AUTO_MAINTENANCE=false`（或 `LLM_WIKI_ENABLED=false`）后重建 `ai-service`，调度任务随 lifespan 退出取消；新表仅保留历史记录，不影响既有查询/问答/发布。**评论软边未实现**：`LLM_WIKI_COMMENTS_ENABLED` 仅为后续预留，置 `true` 仍固定 `comments_soft_edge="not_implemented"` 且无任何评论副作用。
  - 详细运行手册见 `docs/llm-wiki/auto-maintenance.md`；验收记录见 `artifacts/acceptance/llm-wiki-auto-maintenance.json`（真实环境未执行项标记 `not_executed`）。
