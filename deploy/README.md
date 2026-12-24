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
