# Tasks

## 1. 后端注册接口（mcp-service）

- [x] 1.1 在 `mcp-service/app/docmost.py` 增加成员查询、创建邀请、按邮箱查询邀请、获取邀请链接、接受邀请与撤销邀请方法，并在 `mcp-service/tests/test_mcp_service.py` 补充对应请求路径与响应解包测试
- [x] 1.2 新增 `mcp-service/app/registration.py`：读取 `REGISTRATION_ENABLED` 与可选 `REGISTRATION_CODE`（常量时间比较），校验姓名 2–60 且无 URL、合法邮箱、密码 8–70、确认密码一致，返回 `{enabled, requiresCode}` 配置
- [x] 1.3 实现注册编排：管理员登录与 401 重登、成员重复检查（409）、创建 `member` 邀请、查找邀请并解析 token、接受邀请、失败时撤销临时邀请，返回脱敏错误且不记录明文密码；在 `test_mcp_service.py` 覆盖成功、关闭、邀请码错误、重复邮箱、接受失败清理与错误脱敏
- [x] 1.4 在 `mcp-service/app/server.py` 将 `/api/register` 作为公开路径接入 `GET` 配置与 `POST` 注册路由，补充路由测试并运行 `cd mcp-service && pytest -q`
- [x] 1.5 更新 `mcp-service/README.md` 说明注册配置、接口与管理员凭据依赖，并验证文档中的环境变量与当前实现一致

## 2. 前端注册页面与补丁

- [x] 2.1 在 `patches/frontend-extra/apps/client/src` 新增注册页、注册表单、注册服务与独立 i18n 命名空间资源（zh-CN、en-US），实现字段校验、字段级错误提示、提交中禁用、注册关闭/强制 SSO 提示与登录页一致的 `AuthLayout`/明暗主题/响应式/键盘可访问性
- [x] 2.2 更新 `patches/frontend/apps/client/src/App.tsx`、`lib/app-route.ts`、`lib/api-client.ts` 与 `features/auth/components/login-form.tsx`，加入 `/register` 路由、`REGISTER` 常量、未登录白名单与按注册配置及 `enforceSso` 显隐的登录页注册入口，并把改动文件登记到 `patches/frontend-manifest.txt`
- [x] 2.3 为注册表单校验与注册服务补充前端单元测试，并验证在干净源码上执行 `scripts/apply-frontend-patches.sh` 与 `scripts/build-frontend-patches.sh artifacts/frontend` 可成功产出前端产物

## 3. 网关与部署配置

- [x] 3.1 在 `deploy/nginx/nginx.conf` 增加 `limit_req_zone` 与 `location = /api/register` 转发到 `http://mcp-service:3060`（超限 429），验证 `nginx -t` 通过且 `/signup`、`/drawio/` 路由保持不变
- [x] 3.2 在 `deploy/docker-compose.yml` 为 mcp-service 传入 `DOCMOST_ADMIN_EMAIL`、`DOCMOST_ADMIN_PASSWORD`、`REGISTRATION_ENABLED`（默认 `false`）与 `REGISTRATION_CODE`，在 `deploy/.env.example` 增补同名字段，验证 `docker compose --env-file deploy/.env -f deploy/docker-compose.yml config` 通过
- [x] 3.3 更新 `deploy/OPS.md` 与 `deploy/README.md`，记录注册开关、邀请码、限流、管理员凭据轮换影响、审计/邮件差异与关闭注册回滚方式

## 4. 集成验证

- [x] 4.1 重启 mcp-service 与 nginx 后验证注册关闭状态下 `GET /api/register` 返回 `enabled: false`、`POST` 被拒绝，`/api/health` 与 `/signup` 正常
- [x] 4.2 开启注册（有/无邀请码两种情况）验证：注册成功可登录且角色为 `member`、重复邮箱返回 409、错误邀请码被拒绝、失败请求不残留邀请、超限请求返回 429
- [x] 4.3 发布前端补丁镜像后验证：未登录可访问 `/register`、登录页注册入口按开关与 `enforceSso` 显隐、中英文切换与深色主题正常、`/invites/:invitationId` 邀请注册与 `/signup` 不受影响
- [x] 4.4 运行 `openspec validate add-user-registration --strict` 并确认全部任务与规格校验通过

## Workflow follow-up

- 实现与验收完成后归档该变更，将 `user-registration` 与 `api-gateway` 规格同步到主规格。
