# document-links Specification

## Purpose

定义只读的页面链接图与页面审计能力：从 Docmost 页面内容抽取层级、mention、内部链接与普通链接，统计链接关系并暴露健康状态，为检索与 MCP 提供按权限过滤的相关页面，同时提供不写库的只读审计与规范页分类基线。

## Requirements

### Requirement: 链接边抽取
系统 SHALL 从 Docmost 页面内容只读解析链接边，按四种类型记录：页面层级父子关系（`hierarchy`）、页面 mention 节点（`mention`）、指向站内页面的内部链接（`link_internal`）与其余普通链接（`link_plain`），并保留来源页、目标页或目标 slug 与链接类型。

#### Scenario: 抽取四类链接边
- **WHEN** 页面内容包含子页面关系、mention 节点、内部页面链接与普通链接
- **THEN** 链接图分别产出 `hierarchy`、`mention`、`link_internal`、`link_plain` 四类边，且来源页与目标标识正确

#### Scenario: 忽略非页面 mention
- **WHEN** 页面内容包含用户 mention 或其他非页面类型 mention
- **THEN** 该 mention 不产生页面链接边，也不计入页面链接统计

### Requirement: 链接图统计与健康暴露
系统 SHALL 统计链接图的页面数、边数、按类型计数、悬空目标数（`dangling`）与零入链页面数（`zero_incoming`），并在健康接口 `/ai/healthz` 的 `links` 字段中暴露这些统计与错误信息；链接图失败 MUST NOT 阻塞服务。

#### Scenario: 健康接口返回链接统计
- **WHEN** 链接图构建完成后请求 `/ai/healthz`
- **THEN** 响应包含 `links.pages`、`links.edges`、`links.by_kind`（四类计数）、`links.dangling` 与 `links.zero_incoming`，原有 `/health` 与 `/ai/health` 仍正常响应

#### Scenario: 链接图失败不阻塞服务
- **WHEN** 页面内容解析或链接图构建发生错误
- **THEN** 服务与 `/ai/healthz` 仍可响应并在链接图状态中暴露错误信息，索引与问答不受影响

#### Scenario: 悬空与零入链统计
- **WHEN** 页面链接指向不存在的页面，或某页面没有任何入链
- **THEN** 前者计入 `dangling`，后者计入 `zero_incoming`

### Requirement: 权限感知的相关页面
系统 SHALL 为指定页面提供入链与出链相关页面查询，返回页面标识、标题与可跳转链接，并按请求用户在 Docmost 中的页面访问权限过滤，按固定顺序去重并限制数量；无链接时不报错。

#### Scenario: 返回相关页面
- **WHEN** 查询具备访问权限的页面的相关页面
- **THEN** 返回其入链与出链页面（包含页面标识、标题与可跳转链接），去重并保持在数量上限内

#### Scenario: 相关页面权限过滤
- **WHEN** 相关页面中存在请求用户无权访问的页面
- **THEN** 结果不包含该页面及其标题或链接

#### Scenario: 无链接页面
- **WHEN** 查询的页面没有任何入链或出链
- **THEN** 返回空的相关页面集合而不报错

### Requirement: 只读页面审计与规范页分类
系统 SHALL 提供只读审计能力，基于页面与空间数据输出页数、字数、空页、重复候选与链接现状等报告，并可读取 `canonical-decisions.json` 中的规范页、归档页与待清理页分类；审计与分类加载过程 MUST NOT 写入或修改 Docmost 页面、数据库记录与文档内容。

#### Scenario: 审计不修改文档
- **WHEN** 执行只读审计
- **THEN** 输出包含页面数量、字数、空页与重复候选、链接统计的报告，Docmost 页面内容、更新时间与数据库记录保持不变

#### Scenario: 加载规范页分类
- **WHEN** 规范页决定文件存在且包含 `canonical`、`archived`、`pending_cleanup` 列表
- **THEN** 系统加载分类并在审计或健康输出中反映确认日期与各分类数量

#### Scenario: 决定文件缺失
- **WHEN** 规范页决定文件缺失或格式无效
- **THEN** 审计仍输出只读统计并在结果中标记决定文件缺失或无效，不崩溃且不写入
