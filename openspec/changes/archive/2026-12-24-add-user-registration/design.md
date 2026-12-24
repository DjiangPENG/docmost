# Design

## Context

见 `proposal.md - Why`。当前实现受以下约束：

- Docmost 0.98.1 运行官方镜像，发布流水线只把前端 `dist` 覆盖进镜像（`deploy/Dockerfile.frontend-patch`），不构建服务端；`AuthController` 没有公开自助注册端点，内部 `SignupService.signup` 未暴露。
- 邀请接口中 `POST /api/workspace/invites/info`、`/workspace/invites/accept` 是公开接口，但接受邀请必须持有管理员创建的邀请记录、邀请 ID 与 token；`/workspace/invites/create`、列表、取链接与撤销需要管理员权限。
- 网关 `location = /signup` 已精确转发到 mcp-service 的个人 MCP 令牌登录页，`/signup` 不能再作为站点注册页。
- `deploy/.env` 已保存管理员账号（`DOCMOST_ADMIN_EMAIL` / `DOCMOST_ADMIN_PASSWORD`，编辑代理必需），自托管环境未配置 SMTP（Docmost 邮件驱动为 `log`），云端的邮箱验证逻辑在自托管下不生效。
- 前端补丁体系：`patches/frontend` + `patches/frontend-manifest.txt` 整文件覆盖既有文件，`patches/frontend-extra` 放入新增文件；AI 助手的独立 i18n 命名空间已验证可用。

## Goals / Non-Goals

**Goals:**

- 在不重建 Docmost 服务端镜像、不改动官方服务端代码的前提下，提供可用的自助注册入口。
- 复用 Docmost 既有邀请创建与接受逻辑，保留默认组、工作区设置、审计与唯一约束等行为。
- 注册默认关闭、支持可选邀请码、具备网关限流，错误与日志不泄露密码或管理员凭据。
- 前端与登录页风格、主题、响应式、无障碍和中英文文案一致，且不影响 `/signup` 与邀请链接。

**Non-Goals:**

- 不实现邮箱验证、邮件发送或找回密码流程改造（当前自托管无 SMTP）。
- 不支持客户端指定角色、批量注册或管理员审批队列。
- 不修改 Docmost 官方镜像、服务端代码与现有邀请管理 UI。
- 不重新设计登录或 MFA 流程，成功注册后直接复用现有登录能力。

## Decisions

### 决策 1：在 mcp-service 增加注册接口，而非补丁 Docmost 服务端

选择在已有公开认证入口（`/signup` 个人令牌登录页）的 mcp-service 中实现 `GET/POST /api/register`。理由：

- 现有发布链路只覆盖前端产物；补丁服务端需要扩展构建流水线构建并覆盖 `apps/server/dist`，发布与升级成本更高。
- mcp-service 已有 `DocmostClient.login()`、`_unwrap`、公开路由调度与 pytest 测试基础；compose 中编辑代理已要求管理员凭据，可复用同一组环境变量。
- 对比在 editing-proxy 中实现：编辑代理面向 AI 写入且是内部服务，把公开注册职责放进去会混淆边界；对比新建独立服务：多一个容器、健康检查与发布面。mcp-service 当前攻击面已包含公网 `/signup`，新增同源注册接口更贴合现状。

### 决策 2：通过管理员邀请流程创建账号

注册处理顺序：

1. 检查 `REGISTRATION_ENABLED` 与可选 `REGISTRATION_CODE`（常量时间比较）。
2. 校验姓名 / 邮箱 / 密码 / 确认密码。
3. 以管理员凭据登录 Docmost，缓存会话；遇 401 重新登录一次。
4. 调用 `/api/workspace/members`（按邮箱查询）确认邮箱未被工作区成员占用，已存在则返回 409。
5. 调用 `/api/workspace/invites/create` 创建 `role: "member"` 的邀请。
6. 调用 `/api/workspace/invites` 按邮箱查找邀请 ID，再调用 `/api/workspace/invites/link` 取邀请链接并解析 token。
7. 调用公开的 `/api/workspace/invites/accept`，传入姓名、密码与 token，由 Docmost 创建用户、加入默认组、删除邀请记录；邀请接口自身会校验 SSO 强制与邮箱域名限制。
8. 第 5–7 步任一步失败时，若临时邀请已创建则调用 `/api/workspace/invites/revoke` 清理后返回脱敏错误。
9. 返回 `{email}`；前端调用现有 `signIn` 完成登录（强制 MFA 时自然进入现有 MFA 流程）。

选择该流程而不是直接写数据库：数据库写入需要复制密码哈希、默认组、工作区设置与审计逻辑，容易随上游表结构变化失效；管理员邀请 API 是官方 HTTP 接口，自托管下邀请邮件仅走 `log` 驱动，不会阻塞。代价是审计记录会显示为邀请来源、且需要维护管理员会话。mcp-service 仅在内存中持有管理员会话 token，不持久化管理员密码；用户密码只透传给 Docmost 接受邀请接口，不落日志、不入令牌存储。

### 决策 3：路由与路径

- 页面路由使用 `/register`，与 `/signup`（mcp-service 个人令牌登录页）区分；登录页新增注册链接。
- 注册接口使用 `/api/register`：nginx 在 `location /` 之前增加 `location = /api/register` 转发到 `http://mcp-service:3060`，保留原路径；`GET` 返回 `{enabled, requiresCode}`，`POST` 执行注册。`/register` 继续由 Docmost SPA 处理。
- `/register` 加入前端 `redirectToLogin` 白名单，未登录访问不会跳转登录页。

### 决策 4：注册门槛与限流

- `REGISTRATION_ENABLED` 默认关闭，在部署 `.env` 中显式开启；`REGISTRATION_CODE` 可选，配置后侧车常量时间比较；请求体额外字段中的角色等被忽略。
- Nginx 在 `http` 块定义 `limit_req_zone` 并以 `limit_req` 保护 `/api/register`，超限返回 429；上游不可用沿用现有 `@upstream_error` 的可读 502 JSON。
- 侧车配置接口在关闭时返回 `enabled: false`，前端隐藏登录页入口并让直接访问 `/register` 展示不可用提示。

### 决策 5：前端补丁组织

- 既有文件改动放 `patches/frontend` 并加入 `patches/frontend-manifest.txt`：`App.tsx`（新增 `/register` 路由）、`lib/app-route.ts`（`REGISTER` 常量）、`lib/api-client.ts`（白名单）、`features/auth/components/login-form.tsx`（入口链接，按注册配置与 `enforceSso` 显隐）。
- 新增文件放 `patches/frontend-extra`：注册页、表单组件、注册服务、`i18next` 独立命名空间资源（`zh-CN.json` / `en-US.json`，仿照 AI 助手实现），不修改整份 `public/locales/*/translation.json`。
- 表单复用登录页 zod v4 + Mantine `useForm`、`AuthLayout` 与 `notifications`；字段错误内联展示并带 `role="alert"`，提交中禁用重复提交。

## Risks / Trade-offs

- [Docmost 邀请接口行为在升级后变化] → 版本固定在 0.98.1，注册流程封装在独立模块并有针对 4 步接口调用的单元测试；升级时先跑测试与冒烟。
- [管理员凭据缺失或轮换导致注册 502/503] → 配置缺失时注册关闭并返回脱敏错误；沿用编辑代理已有的 `.env` 变量轮换流程；管理员会话遇 401 重登一次。
- [已存在的实时邀请被本次注册复用] → 仅当邮箱不是工作区成员时才会走到接受邀请；注册开放意味着任意邮箱可注册，接受后旧邀请被消费属于预期；接受失败立即撤销临时邀请。
- [并发同邮箱注册竞争] → Docmost 唯一约束兜底返回可读冲突；失败路径执行邀请清理，不产生半成品账号。
- [公网滥用注册] → 默认关闭、可选邀请码、网关按来源限流、新用户固定 `member` 角色；后续如需更严格可加邮箱域名白名单或人工审批。
- [审计与邮件记录表现为邀请] → 接受邀请的审计事件记录 `USER_CREATED` 且来源为 invitation；自托管邮件驱动为 `log`，不会发信。在运维文档说明该差异。
- [无邮箱验证] → 自托管 Docmost 本身不强制邮箱验证且当前无 SMTP；如需验证需另行引入邮件能力，不在本次范围。

## Migration Plan

1. 更新 `deploy/.env`：为 mcp-service 增加 `DOCMOST_ADMIN_EMAIL`、`DOCMOST_ADMIN_PASSWORD` 引用，新增 `REGISTRATION_ENABLED=false` 与可选的 `REGISTRATION_CODE`。
2. 更新 compose、nginx 配置并重启 mcp-service 与 nginx；验证 `/api/register` 在关闭状态下返回 `enabled: false`，`/signup` 与 `/api/health` 正常。
3. 重新构建前端补丁镜像并按 `scripts/release.sh <tag>` 发布；验证登录页不显示注册入口且 `/register` 显示未开放提示。
4. 在 `deploy/.env` 将 `REGISTRATION_ENABLED=true`（按需设置 `REGISTRATION_CODE`）并重启 mcp-service，冒烟验证注册成功、重复邮箱与错误邀请码被拒绝。
5. 回滚：将 `REGISTRATION_ENABLED=false` 并重启 mcp-service 即可立即关闭注册；前端回滚使用上一发布标签镜像，既有账号与邀请不受影响。

## Open Questions

无阻塞性问题。是否未来增加邮箱验证或邮箱域名白名单可在后续独立变更中评估。
