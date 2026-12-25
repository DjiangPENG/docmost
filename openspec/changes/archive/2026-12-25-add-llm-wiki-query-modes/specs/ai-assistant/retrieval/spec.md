# Spec Delta

## ADDED Requirements

### Requirement: 查询模式感知的检索与源索引排除
系统 SHALL 在 Wiki 查询模式生效（`LLM_WIKI_ENABLED=true` 且 `LLM_WIKI_QUERY_MODE` 非 `off`）时，将 `Wiki 知识库` 根页面及其子树从源文档索引中排除，并使 AI 助教的初始检索与 `search_docs` 工具按同一模式路由到 Wiki 索引和/或源索引；`off` 模式下 MUST 保持既有源索引构建与检索行为完全不变，Wiki 索引失败 MUST NOT 影响源检索与问答可用性。

#### Scenario: 非 off 模式源索引排除 Wiki 子树
- **WHEN** 查询模式生效并刷新索引
- **THEN** 源文档索引不包含 `Wiki 知识库` 根页面及其后代页面，源检索结果不会返回 Wiki 子树页面

#### Scenario: off 模式源索引保持原样
- **WHEN** `LLM_WIKI_QUERY_MODE=off`（无论 Wiki 总开关是否开启）
- **THEN** 源索引构建不排除任何页面，检索结果与既有行为一致

#### Scenario: 工具与直接检索共享模式
- **WHEN** 用户在非 `off` 模式下提问并触发 `search_docs` 工具
- **THEN** 工具结果与初始检索使用相同的查询模式、Wiki/源文档分区与权限过滤，不出现同一请求内模式不一致

#### Scenario: Wiki 索引故障降级
- **WHEN** Wiki 索引不可用而源索引正常
- **THEN** `prefer` 仍返回源文档片段、`fallback` 回退到源检索、`off` 不受影响，错误仅在健康状态暴露
