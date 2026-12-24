# Spec Delta

## MODIFIED Requirements

### Requirement: 单端口统一路由
系统 SHALL 仅通过 3020 端口对外提供入口，将站点路由到根路径 `/`、多问智能体路由到 `/ai/`、MCP 服务路由到 `/mcp`、个人令牌登录入口路由到 `/signup`、新用户注册接口路由到 `/api/register`、Draw.io 图表路由到 `/drawio/`。

#### Scenario: 按路径分流到对应服务
- **WHEN** 客户端依次访问 `/`、`/ai/`、`/mcp`、`/signup`、`/api/register` 与 `/drawio/`
- **THEN** 各请求分别被转发到 Docmost 平台、多问智能体、MCP 服务、个人令牌登录入口（mcp-service）、新用户注册接口（mcp-service）与 Draw.io 服务并返回对应响应

## ADDED Requirements

### Requirement: 注册接口限流与失败语义
系统 SHALL 对 `/api/register` 注册接口按客户端来源限流，超过限制时返回 429；当上游 mcp-service 不可用或超时，MUST 返回可读的 JSON 错误响应而不是挂起或含糊的网关错误。

#### Scenario: 注册请求过于频繁
- **WHEN** 同一客户端来源在限流窗口内频繁请求 `/api/register` 并超过限制
- **THEN** 网关拒绝请求并返回 429 状态码

#### Scenario: 注册上游不可用
- **WHEN** 请求 `/api/register` 时 mcp-service 拒绝连接或超时
- **THEN** 客户端收到可读的 JSON 错误响应，且不无限挂起
