# llm-wiki/publishing Specification

## Purpose

定义 LLM Wiki 的人工审阅、批准、专用账号发布、快照回滚与人工冲突保护闭环，确保只有通过确定性审计并获得明确批准的结构化草稿才能写入 Docmost 的 Wiki 子树，且每次写入都可验证、可回滚且不覆盖人工编辑。

## Requirements

### Requirement: 管理员审阅与草稿导出
系统 SHALL 提供管理员 CLI 与管理接口导出草稿内容、查看审计结果与引用校验状态；导出 MUST NOT 触发 Docmost 写入或改变草稿状态，非管理员调用管理接口 MUST 被拒绝。

#### Scenario: 管理员导出草稿
- **WHEN** 管理员导出一篇草稿的 Markdown 或结构化 JSON
- **THEN** 返回包含标题、条目、引用与链接的当前草稿，且 Docmost 页面、草稿状态与修订号保持不变

#### Scenario: 非管理员被拒绝
- **WHEN** 普通用户调用草稿导出、审计、批准、发布或回滚接口
- **THEN** 系统返回 403 且不执行对应操作

### Requirement: 草稿修订与结构化导入
系统 SHALL 允许管理员以结构化 JSON 修订草稿或导入新草稿；修订 MUST 递增修订号并清除旧的批准状态，JSON 结构无效或页面类型非法时 MUST 拒绝且保留原草稿不变。

#### Scenario: 修订草稿递增修订号并取消批准
- **WHEN** 管理员对已批准草稿提交有效的结构化修订
- **THEN** 草稿修订号递增、状态回到草稿、旧批准哈希失效，审计需重新通过后才能再次批准

#### Scenario: 非法修订不破坏原草稿
- **WHEN** 提交缺少必需字段、引用结构不自洽或类型为 index 的修订
- **THEN** 系统返回明确错误，原草稿内容、修订号与状态保持不变

### Requirement: 人工批准绑定内容哈希
系统 SHALL 要求发布前由管理员显式批准草稿，批准时重新执行完整确定性审计并将批准绑定到当前草稿内容哈希；审计未通过、草稿未批准或批准后内容已变化时 MUST 拒绝发布。

#### Scenario: 审计通过后批准
- **WHEN** 管理员批准一篇完整审计通过且绑定当前内容哈希的草稿
- **THEN** 草稿状态变为已批准并记录批准人、批准时间与内容哈希

#### Scenario: 审计失败或哈希不匹配拒绝发布
- **WHEN** 草稿存在阻断项未通过审计、尚未批准，或批准后草稿被修改导致内容哈希不匹配
- **THEN** 发布在任何 Docmost 写调用前被拒绝并返回明确原因

### Requirement: 专用账号写入 Wiki 子树
系统 SHALL 使用独立配置的专用 Docmost 账号（`DOCMOST_WIKI_EMAIL`/`DOCMOST_WIKI_PASSWORD`）登录并只向目标空间的 `Wiki 知识库` 根页面及其子树写入；专用凭据缺失时 MUST 在任何 Docmost 写调用前拒绝发布，发布 MUST NOT 使用管理员账号或现有 MCP 写工具。

#### Scenario: 缺少专用凭据拒绝写入
- **WHEN** Wiki 已启用但未配置专用账号凭据就请求发布
- **THEN** 系统返回凭据未配置错误且不发出任何 Docmost 登录或写入请求

#### Scenario: 仅发布到 Wiki 子树
- **WHEN** 执行发布
- **THEN** 新建 Wiki 页面作为 `Wiki 知识库` 根页面的子页面，更新仅作用于该子树内已由 Wiki 管理的页面，原始源页与子树外页面不被写入

### Requirement: ProseMirror JSON 与 mention 渲染
系统 SHALL 以 `format=json` 向 Docmost 创建或更新页面，将结构化草稿确定性地渲染为 ProseMirror JSON；Wiki 互链与来源引用链接 MUST 渲染为页面 mention 节点（`entityType=page`，包含 `entityId`、`slugId`、`label`、`creatorId`），页面标题与正文内容由同一草稿确定生成。

#### Scenario: 渲染页面 mention 节点
- **WHEN** 渲染包含 Wiki 互链和来源引用的已批准草稿
- **THEN** 生成的正文 JSON 中对应链接为 page mention 节点且包含目标页面标识、slug、标签与创建者标识，正文结构与导出内容一致

#### Scenario: 同批次链接按依赖顺序发布
- **WHEN** 同一发布批次中的页面互相引用且无环
- **THEN** 系统按依赖顺序先发布被引用页面，再发布引用页面，使所有 mention 均能解析到真实 Docmost 页面标识与 slug；存在环时在写入前报错

### Requirement: 发布前快照、回读校验与失败回滚
系统 SHALL 在每次发布写入前读取并保存受影响页面的完整 Docmost 快照（新页面记录不存在），写入后回读页面 JSON 并按规范化内容签名校验与预期一致；写入或回读失败时 MUST 自动恢复写入前快照（新页面删除、已有页面恢复内容与标题），并记录失败修订记录。

#### Scenario: 发布成功后保存快照与修订
- **WHEN** 管理员发布新页面或更新已有 Wiki 页面且写入、回读校验均成功
- **THEN** 页面状态变为已发布并记录 Docmost 页面标识、slug、发布内容签名、修订记录与写入前/后快照

#### Scenario: 回读失败自动回滚
- **WHEN** 发布写入后回读内容与预期不符或回读请求失败
- **THEN** 系统恢复写入前快照（更新页面恢复原内容与标题，新页面被删除），记录失败状态并返回发布失败错误，wiki 页状态不会标记为已发布

### Requirement: 人工编辑检测与拒绝覆盖
系统 SHALL 在更新或回滚已有 Wiki 页面之前比较 Docmost 当前内容签名与上次成功发布签名；发现不一致时 MUST 标记 `human_edited` 与 `human_conflict` 并拒绝覆盖，同时保留现有 Docmost 内容与 Wiki 草稿不变。

#### Scenario: 人工编辑后拒绝发布覆盖
- **WHEN** 管理者在 Docmost 中人工修改了已发布 Wiki 页面后再请求发布新草稿或回滚
- **THEN** 系统检测到内容签名变化，将页面标记为人工编辑冲突并拒绝写入，Docmost 页面内容保持不变

#### Scenario: 未发生人工编辑时允许更新
- **WHEN** 已发布页面的当前内容签名与上次发布签名一致
- **THEN** 系统允许按发布或回滚流程更新页面

### Requirement: 手动回滚与 index 确定性重建
系统 SHALL 支持管理员按内容修订号将已发布 Wiki 页面回滚到历史成功发布快照，回滚同样执行人工冲突检查、写前快照与回读校验；每次成功发布或回滚后 MUST 由确定性构建器从当前已发布 Wiki 页面重建 `Wiki 知识库` 根页面的 index 内容。

#### Scenario: 发布 v1、发布 v2 后回滚 v1
- **WHEN** 同一 Wiki 页面依次发布 v1 与 v2，再以管理员命令回滚到 v1
- **THEN** Docmost 页面正文与标题恢复为 v1 快照、回读校验通过，wiki 页状态与修订记录更新，index 根页面按当前已发布集合重建

#### Scenario: 回滚失败自动恢复
- **WHEN** 回滚写入后回读不一致或失败
- **THEN** 系统恢复回滚前的 Docmost 快照、记录失败修订并返回错误，不把回滚标记为成功

### Requirement: 私有测试空间演练与验收记录
系统 SHALL 支持在私有测试空间执行 mention 写入与发布回滚演练，并输出不包含密钥或页面正文的验收摘要；缺少真实环境条件时 MUST 明确记录未执行项，不得伪造成功结果。

#### Scenario: 生成可审计的验收记录
- **WHEN** 在测试环境完成或跳过 Pilot 与回滚演练并记录验收结果
- **THEN** 记录包含环境、执行状态、v1/v2/回滚结果、回读一致性、源页未改动与草稿未入索引等检查项，且不泄露密钥、专用账号密码或草稿正文
