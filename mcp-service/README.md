# Docmost MCP Service

FastMCP 流式 HTTP 服务，监听 3060，仅容器网络暴露，经 Nginx `/mcp`、`/signup` 与 `/api/register` 访问。

## 环境变量

- `MCP_SERVICE_TOKEN`：必填。缺失时服务拒绝启动。对应服务的只读令牌。
- `MCP_TOKEN_FILE`：令牌哈希存储文件，默认 `data/tokens.json`。
- `MCP_TOKEN_SECRET`：加密保存个人登录凭据的密钥，只放在 600 权限环境文件。
- `DOCMOST_URL`：Docmost 内部地址，默认 `http://docmost:3000`。
- `MCP_DOCMOST_SESSION_TOKEN`：只读服务令牌使用的 Docmost 会话（可选）。
- `DRAWIO_RENDER_URL`：无头渲染服务地址（可选）。
- `DOCMOST_ADMIN_EMAIL`、`DOCMOST_ADMIN_PASSWORD`：新用户注册使用的管理员凭据（与 editing-proxy 共用同一组 `.env` 变量）。缺失时注册接口拒绝创建账号。
- `REGISTRATION_ENABLED`：是否开放自助注册，默认关闭；设为 `true`/`1`/`yes`/`on` 时开启。
- `REGISTRATION_CODE`：可选注册邀请码；配置后注册必须提交匹配的 `code`，服务端使用常量时间比较。

## MCP 工具

当前共 12 个工具，只读工具 6 个：`whoami`、`list_spaces`、`list_pages`、`read_page`、`search_pages`、`get_page_links`；写工具 6 个（需管理员个人令牌）：`create_page`、`update_page`、`append_to_page`、`rewrite_page_section`、`upload_attachment`、`generate_diagram`。

### `get_page_links(page_id)`

- 只读工具，任意有效令牌均可调用，遵循 Docmost 页面查看权限。
- 参数：`page_id` 必填，为目标页面的 UUID 或 slug ID。
- 返回：`{"page_id", "title", "incoming": [...], "outgoing": [...]}`；`incoming` / `outgoing` 条目包含 `page_id`、`title`、`slug_id`、`url`、`kind`。
- `kind` 取值：`hierarchy`（父子层级）、`mention`（页面提及）、`link_internal`（站内页面链接）、`link_plain`（外部普通链接，`page_id` 为空、`url` 为原始链接）、`unknown`（无法分类的来源页）。
- 页面不存在返回 404，无权访问返回 403，且不返回页面内容；入链来源无法读取或分类失败时降级为 `unknown`。

## 令牌管理

```bash
python -m app.token_cli list
python -m app.token_cli create-team --name team-readonly --out /secure/path/token.txt
python -m app.token_cli revoke <八位编号或名称>
```

`list` 只显示名称、八位编号与到期时间，不显示令牌明文。变更或撤销令牌按“停服务 → 改文件/管理命令 → 启动”执行。

## 登录签发

浏览器访问 `/signup`，使用 Docmost 账号登录，服务签发 30 天滑动续期的个人令牌，并在服务端加密保存登录凭据用于会话失效自动重登；响应仅在签发时显示一次令牌明文，服务端只存哈希。

## 新用户注册

注册接口经 Nginx 同源暴露为 `/api/register`：

- `GET /api/register`：返回 `{enabled, requiresCode}`，供前端决定是否展示注册入口。
- `POST /api/register`：接受 JSON 或表单字段 `name`、`email`、`password`、`confirmPassword` 与可选的 `code`；成功返回 `{ok: true, email, requiresLogin}`，由前端随后调用现有登录接口。
- 字段校验：姓名 2–60 字符且不含 URL/域名，邮箱格式合法，密码 8–70 字符，确认密码一致；新用户固定授予 `member` 角色。
- 流程：检查注册开关与邀请码 → 以管理员凭据登录 Docmost → 检查成员邮箱冲突（409）→ 创建邀请 → 获取邀请链接与 token → 接受邀请创建账号；中途失败会撤销本次创建的邀请。
- 错误响应为 `{message, code, field?}`，不泄露管理员凭据、内部地址或堆栈，也不记录明文密码。
- 网关对 `/api/register` 限流，超限返回 429。审计上账号来源表现为接受邀请，自托管无 SMTP 时邀请邮件只走 `log` 驱动。

## OAuth

OAuth 授权服务器代码不在此明文部署中启用，对外未暴露 OAuth 授权端点。
