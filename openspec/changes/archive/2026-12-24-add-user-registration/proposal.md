# Proposal

## Why

平台前端目前只有登录、忘记密码和邀请注册入口，未登录用户无法自行创建账号；而 Docmost 0.98.1 官方服务端不提供公开自助注册接口，只支持首次初始化与管理员邀请。当前部署又采用“官方镜像 + 前端补丁 + 侧车服务”的方式，因此需要在不重建 Docmost 服务端的前提下补齐新用户注册能力。

## What Changes

- 前端新增 `/register` 注册页与注册表单，并在登录页提供注册入口；页面与入口遵循现有登录页的校验、主题、响应式、无障碍与中英文文案规范。
- mcp-service 新增同源注册接口 `GET/POST /api/register`，通过环境变量控制是否开放注册与可选邀请码，使用现有管理员凭据调用 Docmost 邀请接口创建 `member` 账号，失败时清理临时邀请；注册成功后复用现有登录接口完成登录。
- Nginx 网关新增 `/api/register` 精确路由到 mcp-service，并对注册接口增加基础限流；同步更新部署编排、环境变量示例与运维文档。
- 新增 OpenSpec 能力 `user-registration` 描述注册开关、字段校验、账号创建与失败语义，并更新 `api-gateway` 规格以纳入注册接口路由。

## Capabilities

### New Capabilities

- `user-registration`: 新用户自助注册的开关与邀请码校验、表单与接口字段约束、新用户角色与创建流程、重复邮箱与失败清理、前端入口、登录衔接、国际化与可访问性。

### Modified Capabilities

- `api-gateway`: 单端口统一路由新增 `/api/register` 到 mcp-service 的转发，并约束注册接口的限流与可用性语义。

## Impact

- 前端：新增补丁文件于 `patches/frontend-extra`，补丁更新 `App.tsx`、`app-route.ts`、`api-client.ts`、`login-form.tsx` 并登记到 `patches/frontend-manifest.txt`；需重新构建前端补丁镜像。
- 后端：`mcp-service` 新增注册模块与 Docmost 邀请 API 调用，新增测试；`deploy/docker-compose.yml` 为 mcp-service 传入管理员凭据与注册配置环境变量。
- 网关与部署：`deploy/nginx/nginx.conf` 新增 `/api/register` 路由与限流；更新 `deploy/.env.example`、`deploy/OPS.md`、`deploy/README.md`。
- 依赖：不新增第三方依赖，不重建或修改 Docmost 服务端镜像，不改变现有 `/signup` 个人令牌登录路径。
