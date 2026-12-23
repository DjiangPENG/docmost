# Docmost MCP Service

FastMCP 流式 HTTP 服务，监听 3060，仅容器网络暴露，经 Nginx `/mcp` 访问。

## 环境变量

- `MCP_SERVICE_TOKEN`：必填。缺失时服务拒绝启动。对应服务的只读令牌。
- `MCP_TOKEN_FILE`：令牌哈希存储文件，默认 `data/tokens.json`。
- `MCP_TOKEN_SECRET`：加密保存个人登录凭据的密钥，只放在 600 权限环境文件。
- `DOCMOST_URL`：Docmost 内部地址，默认 `http://docmost:3000`。
- `MCP_DOCMOST_SESSION_TOKEN`：只读服务令牌使用的 Docmost 会话（可选）。
- `DRAWIO_RENDER_URL`：无头渲染服务地址（可选）。

## 令牌管理

```bash
python -m app.token_cli list
python -m app.token_cli create-team --name team-readonly --out /secure/path/token.txt
python -m app.token_cli revoke <八位编号或名称>
```

`list` 只显示名称、八位编号与到期时间，不显示令牌明文。变更或撤销令牌按“停服务 → 改文件/管理命令 → 启动”执行。

## 登录签发

浏览器访问 `/signup`，使用 Docmost 账号登录，服务签发 30 天滑动续期的个人令牌，并在服务端加密保存登录凭据用于会话失效自动重登；响应仅在签发时显示一次令牌明文，服务端只存哈希。

## OAuth

OAuth 授权服务器代码不在此明文部署中启用，对外未暴露 OAuth 授权端点。
