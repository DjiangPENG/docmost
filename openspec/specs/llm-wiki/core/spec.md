# llm-wiki/core Specification

## Purpose

定义 LLM Wiki 核心闭环的持久化、来源治理、页面规则、确定性校验、受预算约束的草稿生成及默认关闭配置与健康暴露，确保草稿与源页隔离且所有发布前约束由代码确定性判定。

## Requirements

### Requirement: Wiki 数据存储与幂等建表
系统 SHALL 在 Docmost PostgreSQL 中维护 `wiki_` 前缀表（`wiki_source_pages`、`wiki_pages`、`wiki_items`、`wiki_citations`、`wiki_links`、`wiki_revisions`），由 ai-service 启动或命令行幂等建表；重复执行 MUST 保留既有数据，建表失败 MUST NOT 阻塞服务且错误在健康接口可见。

#### Scenario: 幂等创建 wiki 表
- **WHEN** ai-service 启动或命令行首次及重复执行建表
- **THEN** 六张 `wiki_*` 表全部存在且结构与约定一致，重复执行不删除或修改既有数据

#### Scenario: 建表失败不阻塞服务
- **WHEN** 数据库不可用或建表执行失败
- **THEN** ai-service 与 `/ai/healthz` 仍能响应并在 `llm_wiki` 状态中暴露脱敏错误，既有问答与健康接口不受影响

### Requirement: 草稿隔离与只读边界
系统 SHALL 将 Wiki 草稿仅保存于 `wiki_*` 表；草稿 MUST NOT 写入 Docmost 的 `pages` 表或页面接口、MUST NOT 进入现有 BM25 索引或链接图、MUST NOT 被检索或 MCP 工具返回；源页与 Wiki 子树之外的页面 MUST 保持只读。

#### Scenario: 草稿不进入索引与检索
- **WHEN** 生成或修订草稿后检查 Docmost `pages`、检索索引、链接图与 MCP 工具结果
- **THEN** `pages` 内容与更新时间不变、没有向 Docmost 写入、索引与链接图统计不变，检索与 MCP 结果中不出现草稿内容或标识

#### Scenario: 源页保持只读
- **WHEN** 执行生成、审计、批准或发布流程
- **THEN** 规范源页的内容、标题与 `updated_at` 保持不变，任何对源页或 Wiki 子树之外页面的写入被拒绝

### Requirement: 源页指纹与规范页分类
系统 SHALL 为源页记录内容指纹（内容哈希与 `updated_at`）和分类（`canonical`、`archived`、`pending_cleanup` 或未分类），仅允许 `canonical` 且位于目标空间、非 Wiki 子树的页面参与生成；决定文件缺失或无效时 MUST 显式报错。

#### Scenario: 指纹与分类同步
- **WHEN** 同步源页时页面内容或 `updated_at` 变化，或规范页决定文件更新
- **THEN** 对应源页指纹、分类与处理水位被更新，变化后的源页被标记为待处理且旧指纹引用被识别为过期

#### Scenario: 非规范来源被拒绝
- **WHEN** 生成请求引用归档页、待清理页、未分类页，或规范页决定文件缺失/格式无效/规范列表为空
- **THEN** 系统在调用 LLM 前返回明确错误，不生成草稿且不修改源页

### Requirement: 六类页面类型与来源数量规则
系统 SHALL 只接受 `source_summary`、`entity`、`concept`、`comparison`、`synthesis`、`index` 六类页面；`entity`、`concept`、`synthesis`、`comparison` 发布需至少 2 个不同规范源页，单来源仅可保存草稿；日志等未知类型 MUST 被拒绝。

#### Scenario: 多来源类型的发布门
- **WHEN** `entity`、`concept`、`synthesis` 或 `comparison` 草稿只引用 1 个独立规范源页
- **THEN** 草稿可以保存且审计给出 `source_count` 阻止发布的结论，只有至少 2 个不同规范源页时才通过来源数量校验

#### Scenario: 未知页面类型被拒绝
- **WHEN** 生成、导入或校验请求使用 `log` 或其他未定义页面类型
- **THEN** 系统返回类型无效错误并且不保存草稿

### Requirement: 来源摘要与冲突标注规则
系统 SHALL 要求 `source_summary` 对应唯一源页并在正文末尾包含 `Key Takeaways` 小节；存在来源冲突时 MUST 包含 `Contradictions / Updates` 小节，且每个冲突组必须并列引用至少两个不同规范来源的原文。

#### Scenario: 来源摘要结构校验
- **WHEN** `source_summary` 引用多个源页、缺少末尾 `Key Takeaways` 小节或该小节不在正文末尾
- **THEN** 审计将摘要结构规则标记为不通过并阻止发布

#### Scenario: 冲突显式并列
- **WHEN** 草稿包含冲突组但缺少 `Contradictions / Updates` 小节，或冲突条目未同时引用两个不同来源
- **THEN** 审计将冲突标注规则标记为不通过并阻止发布；补齐小节与双方引用后通过

### Requirement: 对比页固定维度与引用占比
系统 SHALL 限定 `comparison` 只使用固定维度（定义与定位、核心机制、适用场景、优点、局限与风险、选型建议），至少覆盖 4 个维度、每个已用维度两侧均有条目且每侧合计至少 2 条；引用文本占比 MUST 在 10% 到 60% 之间（含边界）。

#### Scenario: 对比页维度与条目校验
- **WHEN** `comparison` 使用非固定维度、维度少于 4 个、某维度缺少一侧或某侧条目少于 2 条
- **THEN** 审计将对比维度规则标记为不通过并阻止发布

#### Scenario: 对比页引用占比边界
- **WHEN** 已校验且去重的引用文本长度占全部条目文本长度的比例为 0.09、0.10、0.60 或 0.61
- **THEN** 0.10 与 0.60 通过，0.09 与 0.61 被标记为引用占比不通过并阻止发布

### Requirement: index 目录确定性生成
系统 SHALL 仅通过确定性构建器从已发布 Wiki 页面生成 `index` 根目录页，内容排序与节点稳定且不包含自身；AI 生成或人工提交 `index` 草稿 MUST 被拒绝，index 页面只在发布或回滚后由构建器重建。

#### Scenario: 目录构建可复现
- **WHEN** 对同一组已发布 Wiki 页面以不同输入顺序重复构建 index 内容
- **THEN** 两次生成的排序、标题、mention 链接节点与内容签名完全一致，且不包含 index 自身

#### Scenario: 禁止 AI 编排 index
- **WHEN** 生成或草稿导入请求的页面类型为 `index`
- **THEN** 系统拒绝请求并提示 index 只能由确定性构建器生成

### Requirement: 逐字引用校验
系统 SHALL 对每条事实条目要求至少一条引用并校验 `source_page_id`、声明小节与 `quote`：来源必须在当前规范来源集合内，引用原文经空白规范化后 MUST 逐字出现在声明小节的源文本中且不低于最小长度；校验结果 MUST 持久化到引用记录。

#### Scenario: 逐字引用通过
- **WHEN** 条目的引用来自规范源页，且引用原文经空白规范化后逐字出现在声明小节文本中并达到最小长度
- **THEN** 引用记录标记为已验证且审计通过，条目计入已引用条目

#### Scenario: 改写、错节或缺少引用阻止发布
- **WHEN** 引用是改写内容、位于错误小节、短于最小长度、来源非规范，或事实条目没有任何引用
- **THEN** 审计将引用规则标记为不通过并阻止发布，并在引用记录中保存失败原因

### Requirement: 密钥扫描
系统 SHALL 在审计与发布前对草稿正文、条目、引用与元数据执行确定性密钥扫描，发现疑似 API 密钥、私钥、口令或令牌 MUST 阻止发布；错误信息与日志 MUST NOT 回显命中的密钥原文。

#### Scenario: 检测到疑似密钥阻止发布
- **WHEN** 草稿包含合成的 API key、私钥头、Bearer 令牌或明文口令赋值模式
- **THEN** 审计返回密钥扫描失败并阻止发布，结果仅包含位置与脱敏占位而不包含命中的敏感值

#### Scenario: 敏感值不落日志与输出
- **WHEN** 密钥扫描命中并生成审计、日志或错误响应
- **THEN** 这些输出中不包含命中的密钥原文，也不包含专用账号密码或环境变量值

### Requirement: mention 链接可解析
系统 SHALL 校验草稿中的 Wiki 互链与来源引用链接：Wiki 链接目标必须对应已批准、已发布或同一发布批次中的 Wiki 页，来源链接必须对应规范源页；无法解析的目标 MUST 标记为悬空并由审计阻止发布。

#### Scenario: 链接可解析通过
- **WHEN** 草稿中的所有 Wiki 互链指向可发布或已发布页面且所有来源链接指向规范源页
- **THEN** 链接记录标记为已解析，审计链接规则通过

#### Scenario: 悬空链接阻止发布
- **WHEN** 草稿链接指向不存在页面、未批准且不在发布批次内的草稿或非规范源页
- **THEN** 链接记录标记为悬空，审计将链接规则标记为不通过并阻止发布

### Requirement: 结构化草稿生成与提示词版本
系统 SHALL 读取只读规范源页与决定文件，复用现有 LLM 配置生成包含 `items`、`citations`、`links` 与 `meta` 的结构化草稿，按来源页或主题入库并记录提示词版本；无效模型输出 MUST 报错且不保存半成品草稿。

#### Scenario: 按来源页或主题生成草稿
- **WHEN** Wiki 启用且假 LLM 为来源摘要或主题请求返回符合结构的 JSON
- **THEN** 系统原子保存草稿、条目、引用、链接与元数据并记录提示词版本和所选源页，返回草稿标识与修订号

#### Scenario: 无效模型输出不落库
- **WHEN** LLM 返回非 JSON、缺少必需字段或条目引用结构不自洽
- **THEN** 系统返回生成失败错误，数据库不新增草稿、条目或引用，且不调用任何 Docmost 写接口

### Requirement: 试调用预算与默认关闭
系统 SHALL 默认关闭 `LLM_WIKI_ENABLED` 以及自动维护、自动发布、organizer、评论软边等开关；启用后的生成与修订调用 MUST 受每次运行的最大调用次数和最大 token 数限制，超出预算时 MUST 停止且不发超限调用。

#### Scenario: 默认关闭时不调用 LLM
- **WHEN** 使用默认配置请求生成、修订或发布
- **THEN** 系统在任何 LLM 或 Docmost 调用前拒绝请求并返回功能未启用，相关自动开关均为关闭状态

#### Scenario: 预算耗尽停止调用
- **WHEN** 单次运行的调用次数或累计 token 达到配置上限后再请求一次生成
- **THEN** 系统返回预算耗尽错误、不发出新的 LLM 调用且不修改既有草稿

### Requirement: 健康状态与配置文档
系统 SHALL 在 `/ai/healthz` 增加 `llm_wiki` 分节暴露启用状态、提示词版本、表就绪状态、各状态计数、人工冲突计数与脱敏错误，不泄露草稿正文、密钥或密码，且不影响现有字段及 `/health`、`/ai/health`；新增配置 MUST 默认关闭并记录在部署示例与文档。

#### Scenario: 健康接口返回 llm_wiki 分节
- **WHEN** 请求 `/ai/healthz`
- **THEN** 响应包含 `llm_wiki` 的 `enabled`、`prompt_version`、`schema_ready`、`counts`、`human_conflict`、`credentials_configured` 与 `last_error`，不包含草稿正文、引用原文、密钥、密码或令牌，现有字段与 `/health`、`/ai/health` 响应不变

#### Scenario: 默认配置与离线快照记录在部署清单
- **WHEN** 检查 `deploy/.env.example`、`deploy/docker-compose.yml`、`deploy/README.md` 与 `deploy/OPS.md`
- **THEN** 所有 `LLM_WIKI_*` 开关保持关闭/默认值，专用账号变量为空占位，规范页决定文件与离线快照的只读挂载方式有说明，仓库与镜像中不存在真实密钥
