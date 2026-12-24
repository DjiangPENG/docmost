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
curl -fsS http://127.0.0.1:3060/health
curl -fsS http://127.0.0.1:3052/health
```

`/ai/health` 返回索引状态与观测（Langfuse）状态；索引或 Langfuse 失败不会阻塞服务，但会在健康 JSON 中如实暴露。排障顺序：先直连容器端口证明应用正常，再检查网关 `nginx` 日志与上游解析（resolver 10 秒刷新）。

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
