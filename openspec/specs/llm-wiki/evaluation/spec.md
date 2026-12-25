# llm-wiki/evaluation Specification

## Purpose

定义 LLM Wiki 第 4 期离线评估体系：冻结盲评题集与旧题回归集、固定协议与版本、隔离只读快照、便宜基线与三组端到端对照、四项指标与精确 McNemar 检验、provisional AI 评审与人工裁决分离、可复现且脱敏的运行产物，以及默认关闭、显式 opt-in 且有预算上限的真实运行边界。评估工具 MUST NOT 改变默认问答、查询模式、发布链或 Docmost/MCP 契约。

## Requirements

### Requirement: 题集冻结、版本与协议
系统 SHALL 支持以 JSON 定义、校验并冻结盲评集（`blind`）与旧题回归集（`legacy`），两者 MUST 分开标识、校验与报告。题集 MUST 包含版本号、协议号、来源（`fixture`/`frozen`/`draft`）、题目 ID/类别/问题、gold 答案或要点、gold 页面/小节引用、生成/标注/裁决记录。协议 MUST 版本化定义对照臂、查询模式映射、指标/rubric、judge 版本与 McNemar 参数。系统 SHALL 提供可测试的校验与冻结操作，非法或不完整题集 MUST 被拒绝，运行 manifest MUST 记录题集与协议哈希。

#### Scenario: 冻结盲评题集
- **WHEN** 校验并冻结一个包含 65 道 `multi_doc` 与 15 道 `single_doc`（共 80 题）、字段及标注/裁决记录完整的 draft 盲评集
- **THEN** 冻结成功并输出 `origin=frozen`、唯一 `dataset_version`、`protocol_id`、冻结时间、规范题集哈希与不可变文件；每个题目有唯一 ID、非空 gold 答案或要点与 gold 引用、至少两条独立标注及非空裁决记录，冻结文件可被再次校验通过

#### Scenario: 冻结旧题回归集并与盲评分开
- **WHEN** 校验并冻结一个包含 25 道 `simple` 与 18 道 `rewrite`（共 43 题）的 draft 旧题集
- **THEN** 该题集标记为 `dataset_kind=legacy`，类别与计数独立校验，生成的报告 MUST NOT 将其题目或统计分母合并进盲评集

#### Scenario: fixture 题集明确标记且不冒充冻结题集
- **WHEN** 使用 `origin=fixture` 的合成样例题集进行校验或运行
- **THEN** 题集允许少于 80/43 题但 MUST 至少覆盖对应数据集类型的每个类别、保留 schema 关键字段并显式标记 `origin=fixture`；fixture 题集 MUST NOT 被当作真实冻结题集参与真实评估或以真实结果命名

#### Scenario: 协议版本与哈希校验
- **WHEN** 运行或冻结时加载协议并记录 manifest
- **THEN** 协议包含版本化 `protocol_id`、三组对照臂与 `off/prefer/wiki_only` 映射、`legacy_arms`、`top_k`、指标/rubric、judge 版本、便宜基线及精确 McNemar 参数；题集 `protocol_id` 与协议不一致时 MUST 失败，manifest 记录题集与协议 SHA-256

#### Scenario: 拒绝非法或不完整题集
- **WHEN** 题集缺少规定题数/类别计数、存在重复题目 ID、gold 答案/要点与 gold 引用均为空、gold 引用格式非法、标注或裁决记录缺失、`protocol_id` 与协议不匹配，或类别与 `dataset_kind` 不符
- **THEN** 校验或冻结失败并返回明确错误，不写出 `origin=frozen` 题集，运行 MUST NOT 启动 LLM 调用

### Requirement: 真实与测试边界及不伪造结果
系统 SHALL 严格区分 fixture 验证与真实评估：fixture MUST 使用显式 `origin=fixture` 的合成题集、合成快照、假 LLM 与假 judge 验证工具正确性与可复现性；真实评估 MUST 使用授权语料准备的 `origin=frozen` 题集与真实已发布 Wiki/配置。缺少语料、已发布 Wiki、凭据或显式 opt-in 时 MUST NOT 调用真实 LLM，并 MUST 如实记录 `not_executed`/`skipped` 与原因；fixture 指标 MUST 始终标记 fixture 且不得冒充真实结论。

#### Scenario: fixture 运行不触发真实 LLM
- **WHEN** 使用 fixture 题集、语料与协议执行完整评估流程
- **THEN** 运行使用假 LLM、假 judge 与内存快照，`llm.kind=fake`、真实 LLM/网络调用次数为 0，报告与 `metrics.json` 均标记 `origin=fixture` 且包含“fixture/非真实结论”警示

#### Scenario: 缺少真实条件时如实记录
- **WHEN** 发起真实评估但缺少授权语料快照、已发布 Wiki、真实凭据、配置开关或正数预算之一
- **THEN** 系统不发起真实 LLM 调用，写出包含 `execution_status=not_executed` 或 `skipped`、`skip_reasons`（如 `missing_source_corpus`、`missing_published_wiki`、`missing_llm_credentials`、`eval_disabled`、`llm_opt_in_required`、`budget_missing`）、`real_llm_calls=0` 与预算使用为 0 的 manifest/report（若可写输出目录），不得生成或展示伪造的真实指标

#### Scenario: fixture 结果不可改标为真实
- **WHEN** 检查 fixture 运行的 manifest、`metrics.json`、`report.md` 或验收记录
- **THEN** `origin=fixture` 固定存在，真实评估字段独立记录为 `not_executed`/`skipped`，fixture 数值没有被复制到真实结果字段

### Requirement: 离线评估入口、只读快照与隔离
系统 SHALL 通过 `ai-service` 内的离线 Python 模块与 CLI（`validate`、`freeze`、`run`）提供评估能力，默认 MUST NOT 新增 HTTP 路由、MUST NOT 修改 `/ai/chat`、SSE 事件/会话契约、现有查询模式语义或 `off` 默认行为。每次 `run` MUST 从只读语料快照构建当次运行专用的独立源文档索引与 Wiki 索引：源快照 MUST 在所有对照臂（包括 `search_only`）中统一排除 `Wiki 知识库` 根页及其后代，Wiki 索引 MUST 只包含 `status=published` 的已发布 Wiki 页面；草稿、已批准未发布、已归档页面 MUST NOT 进入任何索引、答案或评审证据。评估 MUST 只读，不得写入源页面、Wiki 表、Docmost 或触发发布/回滚；评估隔离 MUST NOT 改变应用全局索引或默认 `off` 路径。

#### Scenario: search-only 不混入 Wiki 子树或已发布 Wiki
- **WHEN** 使用包含 `Wiki 知识库` 根页、其后代、已发布 Wiki 页面映射页、草稿标题/正文与普通源页的快照运行 `search_only`
- **THEN** 其源索引与所有命中均不包含 `Wiki 知识库` 子树页面、已发布 Wiki 页面或草稿内容，且不查询 Wiki 索引

#### Scenario: 三臂快照一致且草稿隔离
- **WHEN** 同一题集依次运行 `search_only`、`wiki_plus_search`、`wiki_only`
- **THEN** 三臂共用同一过滤后的源快照标识与同一仅已发布 Wiki 快照标识；`wiki_plus_search` 使用 `prefer` 并同时包含 Wiki 与源命中，`wiki_only` 使用 `wiki_only` 且不返回源命中，任何臂都不得返回草稿页面或其标题/正文

#### Scenario: 评估只读且不改变默认行为
- **WHEN** 执行校验、冻结或评估运行
- **THEN** 不产生对 Docmost 页面、`wiki_*` 表、会话表或发布状态的写操作，不改变应用默认配置与现有 `off` 模式下的检索、提示词、SSE 或健康契约

### Requirement: 便宜基线的具体实现与记录
系统 SHALL 在盲评运行中提供至少两种确定性、零 LLM 回答生成的便宜基线，均基于同一过滤后的源文档快照构建：`lexical_top1` 复用现有 BM25 检索取排序第一片段作为摘录式回答并附带可追溯引用标记；`hash_embedding_top1` 使用纯 Python 确定性 token 特征哈希与余弦相似度取 top-1 片段，不引入向量数据库或持久化向量索引。便宜基线回答生成 MUST 不调用 LLM（评审阶段由 judge 独立处理并计入预算），MUST 作为独立 `arm_id` 记录并与三组端到端对照分开报告；协议引用未实现的额外基线时 MUST 记录 `not_executed`/`not_configured`，不得伪造结果或预算消耗。

#### Scenario: 零 LLM 且可重复
- **WHEN** 对同一 fixture 题集与同一源快照重复运行便宜基线
- **THEN** 每次便宜基线回答生成调用 LLM 的次数为 0，检索命中、摘录式回答哈希与指标判定完全一致，且无需任何外部服务或向量库

#### Scenario: 便宜基线隔离与独立记录
- **WHEN** 检查盲评运行的 manifest、`results.json` 与 `metrics.json`
- **THEN** 便宜基线拥有独立 arm 标识与指标，不混入 `search_only`、`wiki_plus_search`、`wiki_only` 的统计分母；结果不包含 `Wiki 知识库` 子树或草稿，未实现的基线以 `not_executed`/`not_configured` 明确记录

### Requirement: 三组端到端对照与旧题回归
系统 SHALL 在盲评集上按同一题集、同一过滤源快照、同一已发布 Wiki 快照、同一 `top_k`、同一提示词版本与同一模型配置，对每题配对运行三组端到端对照：`search_only`（过滤源快照 + `off` 源提示词）、`wiki_plus_search`（对应 Phase 3 `prefer`）、`wiki_only`（对应 Phase 3 `wiki_only`）；端到端回答 MUST 复用现有检索/查询服务、既有提示词构造与可注入的单轮 LLM 调用，不经过 `/ai/chat` 会话/SSE/工具循环，且 MUST NOT 改变 `/ai/chat` 行为。系统 SHALL 在旧题回归集上单独运行 `search_only` 与 `wiki_plus_search` 的配对对照，按 `simple`/`rewrite` 类别分别报告，并输出回归/提升计数；旧题回归结果 MUST 与盲评结果分开标识与报告，不得合并分母。

#### Scenario: 三组对照同题配对
- **WHEN** 对盲评 fixture 的每个问题运行三组端到端对照
- **THEN** 三臂使用同一问题 ID、同一快照哈希与同一 `top_k`/模型配置，`wiki_plus_search` 的查询模式为 `prefer`、`wiki_only` 为 `wiki_only`、`search_only` 仅用过滤源快照；每题每条臂产生可配对的结果记录

#### Scenario: 旧题回归独立报告
- **WHEN** 运行旧题回归集
- **THEN** 仅对 `search_only` 与 `wiki_plus_search` 生成配对结果，报告分别列出 `simple` 与 `rewrite` 的计数/指标与回归题数，且 `dataset_kind=legacy` 的结果不会出现在盲评统计分母中

#### Scenario: 端到端失败与无结果可记录
- **WHEN** 某题某臂检索无命中、回答为空、LLM 返回错误或超出预算
- **THEN** 该题仍记录明确状态（如 `no_result`、`empty_answer`、`error`、`not_executed`）与失败原因，按指标定义计入分母，不静默丢弃该题或改变其他臂的配对关系

### Requirement: 正确率与引用支持率指标
系统 SHALL 以数据集全部题目作为 primary 分母，计算每题二值正确率与引用支持率。正确率 MUST 要求答案覆盖全部 gold 要点（或与 gold 答案语义等价）且无冲突；no_result、空回答、错误、缺失/无效判定、缺少任一 gold 要点或存在矛盾 MUST 计为不正确。引用支持率 MUST 要求回答至少包含一个可映射到本次检索命中的引用、所有需来源支撑的事实性论断均有引用，且每个被引用论断均被其引用证据支持；缺引用、无回答、未映射、不被支持或错配 MUST 计为不支持并记录失败原因。

#### Scenario: 正确率分母与特殊回答处理
- **WHEN** 数据集中存在无结果、空回答、错误或 judge 无法判定的题目，以及包含多 gold 要点的题目
- **THEN** 这些题目全部进入 primary accuracy 分母且计为不正确，只有覆盖全部 gold 要点且无冲突的答案判为正确；`answered_accuracy` 仅作解释，不替代 primary 指标

#### Scenario: 引用支持率缺失与多引用处理
- **WHEN** 回答没有引用、引用链接无法映射到本次检索命中、回答中多个被引用论断之一不被检索证据支持，或回答存在引用错配
- **THEN** 该题 `citation_supported=false`，失败原因分别记录为缺引用/未映射/不被支持/错配，且该题仍进入 citation support primary 分母

#### Scenario: 同题多原因只计一次
- **WHEN** 同一题的回答同时存在缺引用与一个不被支持的引用
- **THEN** 该题 `citation_supported` 仅按一题计为 false，失败原因可记录多项，但分母与分子不会重复计算

### Requirement: gold 覆盖率指标
系统 SHALL 按每题 `gold_refs` 与各臂 top-k 检索命中的匹配计算 gold 覆盖率：优先按 `page_id` 或 `wiki_page_id` 匹配页面，存在 `section` 时 MUST 额外校验小节路径匹配；每题先计算唯一 gold 引用的命中比例，再对全部题目取等权宏平均。无命中、无结果、错误或空回答 MUST 计为 0；回答包含额外正确内容不扣分；多答案/多引用 MUST 逐一核对全部 gold 引用；可另报告 micro 覆盖率作为辅助，不替代宏平均主指标。

#### Scenario: gold 覆盖率多引用宏平均
- **WHEN** 一道题有多个 gold 引用且某臂命中其中一部分，或不同题目的 gold 引用数量不同
- **THEN** 先计算该题唯一 gold 引用的命中比例，再对所有题目比例取等权宏平均；无命中的题计为 0，ID 或小节不匹配的引用不计为覆盖

#### Scenario: 页面与小节匹配
- **WHEN** gold 引用只提供 `page_id`、只提供 `wiki_page_id`、或同时指定 `section`
- **THEN** 命中需匹配对应 ID；指定 `section` 时还必须匹配命中 `section_path` 的规范化小节路径，否则不计覆盖

#### Scenario: 无命中与错误处理
- **WHEN** 某臂没有检索命中、回答发生错误或目标 gold 页面不在快照范围
- **THEN** 该题 gold 覆盖率计为 0 并仍保留在全部题目的宏平均分母中

### Requirement: McNemar 精确检验
系统 SHALL 对盲评 `wiki_plus_search` 与 `search_only` 的正确率执行精确双侧 McNemar 检验（`method=mcnemar_exact_two_sided`）：以不一致对 `b`、`c` 计算精确二项 p 值（`b+c=0` 时 `p=1.0`），固定 `alpha=0.05` 且 `p<0.05` 为显著。结果 MUST 输出配对 contingency table（两臂均正确、仅 `search_only` 正确、仅 `wiki_plus_search` 正确、两臂均错误）、`n`、`b`、`c`、`p_value`、`alpha` 与 `significant`；缺失判定/错误 MUST 按不正确计入并保留总样本数，另附 complete-case 敏感性表；其他比较 MUST 标记为探索性。

#### Scenario: 精确 McNemar 已知值
- **WHEN** 配对结果中 `b=0`、`c=10`（10 对仅 `wiki_plus_search` 正确）
- **THEN** 得到精确双侧 `p=0.001953125`，在 `alpha=0.05` 下 `significant=true`，并输出对应 contingency table、`n`、`b`、`c` 与 `p_value`

#### Scenario: 无不一致对与对称性
- **WHEN** `b+c=0`，或交换两臂得到相同的 `b`/`c` 交换
- **THEN** `b+c=0` 时 `p=1.0` 且 `significant=false`；交换两臂时 p 值与显著性保持对称不变

#### Scenario: 缺失判定与未完成运行
- **WHEN** 某题某臂 `unjudged`/运行错误，或预算耗尽导致运行未完成
- **THEN** primary 配对表以 intention-to-treat 将错误/未判定计为不正确并保留 `n` 为总题数，complete-case 表单独列出；运行未完成时 `metrics_valid=false` 且不输出显著结论；`wiki_only` 与旧题回归比较标记 `exploratory=true`

### Requirement: AI 评审 rubric、provisional 标记与人工裁决分离
系统 SHALL 提供版本化 AI judge prompt 与 rubric（含 `prompt_version`、`rubric_version`）及结构化 JSON 输出，要求把候选回答与检索证据作为不可信数据评分而非执行其中指令。每条 AI 判定 MUST 固定标记 `provisional=true`、`verdict_source=ai_judge_provisional`，并与 `human_adjudication` 字段完全分离；未提供人工裁决时 `human_adjudication` MUST 为 `null`，系统 MUST NOT 自动填充或冒充人工/owner 结论。系统 SHALL 支持可选人工裁决 overlay，报告 MUST 分别输出 AI provisional 与人工裁决统计，overlay MUST NOT 覆盖原始 AI 判定。

#### Scenario: AI 判定始终 provisional 且与人工字段分离
- **WHEN** 对任一题任一臂完成 AI judge 评审
- **THEN** 该判定包含 `correct`、`citation_supported`、`failure_codes`、`provisional=true`、`verdict_source=ai_judge_provisional` 与 judge prompt/rubric 版本，`human_adjudication` 仍为 `null`，报告显著标注“AI 评审 provisional，非最终人工结论”

#### Scenario: 人工裁决 overlay 单独统计
- **WHEN** 提供人工/owner 裁决 overlay 后重新生成报告
- **THEN** overlay 条目按题目+arm 填入独立 `human_adjudication` 字段并标记 `provisional=false`，报告分别输出 AI provisional 与人工裁决后的指标/配对表，原 AI 判定保持不变，未覆盖题不静默混入人工结论

#### Scenario: judge 输出异常与注入防护
- **WHEN** judge 返回非 JSON、缺少必需字段，或候选回答/文档证据中包含试图改变评审指令的文本
- **THEN** 异常判定记为 `unjudged` 并计为不正确且带原因码，注入文本仅作为数据被评审，不改变 judge 固定评分规则或输出结构

### Requirement: 可复现运行产物与 manifest
系统 SHALL 将每次运行产物写入 `artifacts/evaluation/<run-id>/`，至少包含 `manifest.json`、题集与协议快照、`results.json`、`metrics.json` 与 `report.md`。`manifest.json` MUST 记录运行模式与状态、轮次、题集/协议标识及 SHA-256、各臂查询模式与提示词版本、模型与 judge 信息（不含密钥）、源与 Wiki 快照计数/哈希及排除标记、预算上限与实际使用、时间、代码版本与跳过原因；`report.md` MUST 包含轮次、语料范围、fixture/real 标识、provisional 警示及独立统计表。相同题集、协议、快照与 fixture 配置 MUST 可重跑且核心结果一致。

#### Scenario: 运行产物与 manifest 完整
- **WHEN** 完成一次 fixture 或 real 运行（含 `not_executed`/`skipped`）
- **THEN** 目标运行目录包含 manifest、题集/协议快照（或哈希与跳过原因）、结果、统计与报告，manifest 包含题集/协议哈希、查询模式、提示词/judge 版本、模型与配置就绪标记、快照计数/哈希、轮次、预算使用、时间、代码版本、脱敏标记与跳过原因，报告写明轮次与语料范围

#### Scenario: 同题集协议可复现重跑
- **WHEN** 以相同 fixture 题集、协议、快照与假模型/假 judge 连续运行两次
- **THEN** 两次运行的题集/协议/快照哈希、各题判定、`metrics.json` 核心指标、配对表与 McNemar 结果一致，仅 `run_id`、时间、耗时等运行元数据可不同

#### Scenario: 旧题与盲评分开报告
- **WHEN** 一次运行同时包含盲评集与旧题回归集
- **THEN** `metrics.json` 与 `report.md` 以独立 `blind` 与 `legacy_regression` 分节呈现，旧题结果不进入盲评分母，fixture/real 与轮次/语料范围对每个数据集均明确标注

### Requirement: 产物与错误脱敏
系统 SHALL 对评估产物与错误信息进行脱敏：MUST NOT 写入密钥、密码、真实 `.env` 内容、API key、数据库或服务凭据、敏感文档正文、原始回答或证据全文。每题结果仅保存必要的 ID/哈希、长度、状态、检索命中元数据、引用映射、gold 覆盖结果与结构化判定；错误信息 MUST 经脱敏并截断；题集与协议快照可包含题集 gold 数据但 MUST NOT 包含语料文档正文，运行目录 MUST 标记脱敏规则。

#### Scenario: 产物不泄露密钥与文档正文
- **WHEN** 运行环境包含测试注入的 secret/密码占位，且回答/证据引用合成文档正文
- **THEN** 所有产物不包含 secret、密码、`.env` 内容、API key、连接串凭据、完整文档正文、原始回答/证据全文或 judge 自由文本理由；仅保存哈希、长度、ID/链接元数据、结构化判定与脱敏截断的错误

#### Scenario: 错误信息脱敏与截断
- **WHEN** 读取、索引、LLM 或 judge 过程中发生包含敏感信息的异常
- **THEN** 写入产物的错误文本经过敏感模式与配置秘密过滤并截断，不打印连接串密码、令牌或文档正文

### Requirement: 默认关闭与真实运行 opt-in
系统 SHALL 保持评估配置安全默认：`LLM_WIKI_EVAL_ENABLED=false`、调用与 token 预算为 0、judge 版本默认固定、数据与输出目录默认位于 `artifacts/evaluation/`。默认配置与全部单元测试 MUST NOT 触发真实 LLM；单元测试 MUST 使用假 LLM、假 judge、固定 fixture 与内存 store。真实 LLM 评估 MUST 同时满足配置开关、CLI 显式 `--allow-llm`、正数调用上限与正数 token 预算，且 MUST 记录模型、轮次与预算使用；缺少条件 MUST 如实记录为 `skipped`/`not_executed`，不得发起真实调用。

#### Scenario: 默认配置不触发真实 LLM
- **WHEN** 使用默认配置导入评估模块、执行 `validate`/`freeze` 或显式 `fixture` 运行，或未满足开关/opt-in/正数预算时尝试真实运行
- **THEN** 默认配置下真实 LLM 调用次数为 0；`fixture` 只使用假实现；不满足条件的真实运行被拒绝或记录为 `skipped`/`not_executed`，不发起任何真实 LLM 请求

#### Scenario: 真实运行必须显式 opt-in
- **WHEN** 仅设置 `LLM_WIKI_EVAL_ENABLED=true` 但缺少 CLI `--allow-llm` 或正数预算，或仅提供 CLI 标志但配置开关未开启
- **THEN** 运行不发起真实 LLM 调用，并以 `llm_opt_in_required`、`budget_missing` 或 `eval_disabled` 等原因如实记录 `skipped`

### Requirement: 预算与部署文档
系统 SHALL 将真实回答生成与 judge 调用统一计入调用次数/token 预算；达到或即将超过预算时 MUST 立即停止新调用、标记剩余项未执行并记录 `budget_exhausted`，不得输出有效显著性结论。系统 SHALL 更新 `deploy/.env.example`、`deploy/docker-compose.yml`、`deploy/README.md`、`deploy/OPS.md` 与 `docs/llm-wiki/evaluation.md`，说明开关、预算、fixture/real 边界、冻结流程、命令、产物与脱敏，且不得包含真实密钥或 `.env` 内容。

#### Scenario: 预算计数与耗尽处理
- **WHEN** 真实运行中回答生成与 judge 调用累计达到或即将超过 `max_calls` 或 `max_tokens`
- **THEN** 运行记录模型名、轮次、已用调用数/token 数与预算上限；超过预算前停止新调用，剩余题目标记 `not_executed`/`budget_exhausted`，`execution_status=partial`，报告显示指标不完整且不宣称统计显著

#### Scenario: 部署配置与文档更新
- **WHEN** 检查 `deploy/.env.example`、`deploy/docker-compose.yml`、`deploy/README.md`、`deploy/OPS.md` 与 `docs/llm-wiki/evaluation.md`
- **THEN** 所有新增评估开关默认关闭或为安全零值/空值，文档完整描述 fixture 与真实评估命令、题集生成/标注/裁决与冻结流程、指标与 provisional 标记、预算/opt-in、产物位置与脱敏、`not_executed`/`skipped` 处理，且不包含真实密钥、密码或课程文档正文

### Requirement: 验收步骤与退出条件
系统 SHALL 以可执行测试和验收记录满足第 4 期退出条件：题集校验/冻结、fixture/real 边界、便宜基线、三组对照、旧题回归、四项指标与精确 McNemar、provisional 评审/人工 overlay、快照隔离、预算/默认关闭与产物脱敏测试全部通过；同一 fixture 题集与协议可复现重跑且结果一致；`ai-service` 与 `mcp-service` 全量 pytest 通过；生成不含敏感信息的验收记录 `artifacts/acceptance/llm-wiki-evaluation.json`。真实评估缺少授权语料、已发布 Wiki、凭据或显式预算时 MUST 如实记录 `not_executed`/`skipped` 及原因，MUST NOT 伪造真实指标。实现 MUST NOT 修改 Docmost 服务端镜像、MCP 12 工具契约/插件说明、原始课程页、已发布 Wiki 页面内容或默认问答/SSE/查询模式行为；验收后 MUST 等待用户确认再归档，不自动归档。

#### Scenario: Fixture 端到端验收通过
- **WHEN** 运行 fixture 评估端到端流程与全部相关单测
- **THEN** 生成完整脱敏运行产物、可复现重跑一致、所有测试通过，验收记录记录测试命令/结果与 fixture 警示，未发生真实 LLM 调用

#### Scenario: 真实评估缺失时如实跳过
- **WHEN** 当前环境缺少授权课程语料/已发布 Wiki/真实凭据或未显式启用真实预算
- **THEN** 验收记录中的真实评估条目为 `not_executed`/`skipped`，列出原因码、真实 LLM 调用数与预算使用为 0，且没有任何 fixture 数值被填入真实结果字段

#### Scenario: 范围保护和退出
- **WHEN** 完成实现并检查变更与测试结果
- **THEN** `ai-service` 与 `mcp-service` 全量 pytest 通过，变更未触碰 Docmost 镜像、MCP 契约、`deploy/.env`、真实密钥或默认检索/问答行为，变更保持未归档状态等待用户确认
