# Docmost + AI 验收报告

- 验收日期：2026-12-22
- 变更：`openspec/changes/add-ai-assistant-mvp`
- 环境：单机 Docker Compose，3020 单端口网关，Docmost 0.98.1 补丁镜像 `docmost-patch:v0.98.1-ai`
- 证据目录：`artifacts/acceptance/`（`summary.json`、`phase-a.json`、`phase-b-*.json`、`fault-drills.json`、`permission-filter.json`、`mcp-diagram.json`）

## 1. 容器运行状态

`docker compose -f deploy/docker-compose.yml ps`：

| 服务 | 状态 | 健康 |
| --- | --- | --- |
| nginx | running | healthy |
| docmost | running | healthy |
| ai-service | running | healthy |
| mcp-service | running | healthy |
| editing-proxy | running | healthy |
| drawio | running | healthy |
| db / redis / langfuse-db / langfuse | running | healthy / 运行中 |
| drawio-render（宿主机 8082） | running | `{"status":"ok","service":"drawio-render"}` |
| 其他同项目既有容器（etcd/milvus/minio/postgres） | running | healthy |

## 2. 网关与健康检查

- 网关路由：`/` 200 `text/html`；`/ai/health` 200 JSON；`/signup` 200 HTML；`/drawio/` 200 HTML；`/drawio` 301；`/mcp` 未携带令牌 401 JSON。
- `/ai/health` 最终状态：`status=ok`，`observability.status=ready`，`index.ready=true`，`pages=18`，`chunks=18`。
- Langfuse `http://127.0.0.1:3030/api/public/health` 返回 200，版本 2.95.11。
- WebSocket 升级：经 `ws://127.0.0.1:3020/collab` 握手成功（`OPEN`）。
- SSE 流式：mock 模型下 `/ai/chat` 逐帧返回 5 个 chunk，事件顺序包含 `meta → tool_start → tool_result → text_delta → done`，首帧与完成间隔 0.66s（未缓冲）。
- 模块化 Nginx 配置通过 `docker compose config -q`。

## 3. 导入与分享

使用 `importer/live_client.py` + `DocmostImporter` 实机导入周报、月报、指导文档：

- 管理员登录一次并在三篇导入中复用（`login_count=1`）。
- 三篇均返回 `confirmed`，源/远端块计数一致：
  `image=1, codeBlock=1, table=1, callout=1, heading=3`。
- 图片经 `/api/files/{id}/{filename}` 写入并带 `data-attachment-id`，带管理员凭证访问返回 `200 image/png`。
- 匿名分享：创建分享后 `/share/{key}` 返回 200，`/api/shares/page-info` 返回公开内容，图片被改写为 `/api/files/public/{id}/{filename}?jwt=...`，匿名 GET 返回 `200 image/png`（不裂图）。
- 加密/权限边界：`GET /ai/health` 无需登录，其余 AI/MCP 接口需要 Docmost 登录态或 MCP 令牌。

## 4. AI 助教与写回

- 登录态与角色：Docmost owner/admin → `admin`，普通 workspace member → `user`；未登录 `/ai/chat` 返回 401，普通用户访问管理员接口 `/ai/index/refresh` 返回 403。
- 检索与权限过滤：导入后 `/ai/index/refresh` 返回 `refreshed=true`，索引规模增长；新建私有空间加页面后，普通用户用唯一标记检索返回固定“无结果”回复（`finish_reason=no_result`），管理员相同查询进入模型链路，证明按用户权限过滤生效。
- 多问问答与工具：本地 OpenAI 兼容 mock 模型下，SSE 工具调用 `search_docs` 命中新导入内容（标记出现在检索提示中）；普通用户请求装配 6 个只读工具，不包含写工具。
- 管理员写回（经编辑代理，绑定操作人审计）：
  - 新建：工具调用成功，页面正文包含创建的标记，索引页数增加，审计记录 `markdown.new` 成功。
  - 追加：原内容保留且新增追加内容。
  - 局部改写：唯一原文命中后替换成功，追加内容保留，旧文本消失。
  - 审计：编辑代理 `/audit` 中存在成功记录；普通用户角色直接请求编辑代理返回 403 且 `state=not_applied`。
- 模型不可用：真实生产环境 `LLM_API_KEY` 为空时，`/ai/chat` SSE 以 `error` 事件终止并返回明确错误，不挂起、不产生损坏数据。
- 正常流式回答与 Langfuse：mock 正向问答后 Langfuse API 查询到 `docmost-ai-chat` 追踪，输出非空；模型可用性与错误追踪均入库；未配置/不可达时降级为空操作。

## 5. MCP、图表与令牌

- MCP 工具数量 11：`whoami, list_spaces, list_pages, read_page, search_pages, create_page, update_page, append_to_page, rewrite_page_section, upload_attachment, generate_diagram`。
- 管理员个人令牌实机完成：空间/页面读取、新建页面、读回、追加、唯一定位局部改写、搜索；普通用户个人令牌与只读服务令牌调用写工具均被拒绝并返回明确错误；普通用户对授权空间页面读取成功。
- `/signup` 管理员与普通用户登录均返回 200，签发角色分别为 `admin`、`user`；个人令牌 30 天滑动、团队只读 180 天与服务只读逻辑由单测覆盖。
- 图表：宿主机 8082 渲染服务对 XML 与 Mermaid 均返回内嵌图表数据的 SVG；内嵌 XML 压缩为纯 ASCII（含中文标签可解压还原）；MCP `generate_diagram` 上传 `.svg` 为 drawio 类型附件并插入 `drawio` 节点，页面 JSON 中存在 `drawio` 节点，附件经 `/api/files/{id}/{filename}` 返回 `200 image/svg+xml` 且 `content` 属性为纯 ASCII。
- 令牌轮换演练通过：新建团队令牌 → 更新并列出（不显示明文）→ 撤销旧令牌 → 重启确认旧令牌失效（`active=28a23e35 old_rejected=true`）。

## 6. 前端补丁与体验

- 前端补丁文件数 30，`artifacts/frontend/checksum.txt`：
  `docmost_version=v0.98.1`，`dist_checksum=50b7a8fa713758a09788f1e3efef0dab3a967fc9c94460d16d9670b8abf531da`。
- 运行中 Docmost 镜像静态产物检查：733 个文件、103 个字体文件；CSS 包含 `Noto Sans SC` 与 `JetBrains Mono`；JS 包含 `AI 助教`/AI 面板；CSS 包含 `--ai-panel-width`；JS 包含 `data-code-height`。
- 补丁覆盖：AI 抽屉共享宽度变量与正文挤压、面板关闭不卸载与切页草稿恢复、自托管字体、16px/1.75 排版、900/1100 阅读宽、代码块工具栏/行号/折叠/高度拖拽持久化、顶部导航页面头部、目录滚动高亮、表头吸顶、公开分享页样式与图片/公式/代码块/图表兼容。

## 7. 故障演练

证据文件 `artifacts/acceptance/fault-drills.json`：

| 演练 | 结果 |
| --- | --- |
| 模型不可用 | 生产空 `LLM_API_KEY` 下 `/ai/chat` 返回 200 + SSE 终态 `error`，0.4s 内收尾 |
| Langfuse 不可用 | 停止 Langfuse 后无结果问答仍返回 `done/no_result`，`/ai/health` 观测状态变为 `degraded`；重启 Langfuse 恢复 |
| 编辑代理超时 | 单元测试覆盖：超时返回 HTTP 504、`state=result_unknown`、提示禁止盲目重试，并写入审计 |
| 网关上游重建 | 强制重建 `ai-service` 后观测到短暂 502，5.69s 内经网关恢复 200（解析器 10 秒刷新窗口内） |

## 8. 测试结果

| 套件 | 结果 |
| --- | --- |
| ai-service pytest | 51 passed |
| mcp-service pytest | 9 passed |
| editing-proxy node --test | 31 passed |
| importer pytest | 5 passed |
| reliability-checks.py | all checks PASS（passed=true） |
| token-rotation-drill.sh | passed |
| openspec validate add-ai-assistant-mvp --strict | valid |

## 9. 调优记录

- 检索调优记录：`ai-service/docs/retrieval-tuning.md`（中文二元组分词、长度归一化、同页配额与验证样例）。
- 本次验收追加调优：图片写入改为带 `data-attachment-id` 的 HTML `<img>` 片段，使 Docmost 匿名分享服务能将其改写为 `/api/files/public/...?jwt=`；图表节点 `data-src` 统一为 `/api/files/{id}/{filename}` 真实附件路由，并压缩内嵌 XML 为纯 ASCII；Langfuse v2 环境补全 64 位十六进制 `LANGFUSE_ENCRYPTION_KEY` 后正常启动。

## 10. 已知限制与说明

1. **真实模型密钥**：当前 `deploy/.env` 的 `LLM_API_KEY` 为空，生产默认环境无法访问真实 DeepSeek；正向多问问答/工具循环与管理员 AI 写回使用本地 OpenAI 兼容 mock 验证，模型不可用路径使用生产环境验证。填入有效 `LLM_API_KEY` 后即可切换真实模型（默认 `deepseek-flash`）。
2. **图表渲染实现差异**：验收环境访问 GitHub 超时，无法下载 `drawio-desktop` deb；宿主机 8082 改用 Playwright Chromium + 自托管 Draw.io `export3.html` 官方导出逻辑（输出同样的内嵌图表数据 SVG），`drawio-render/render_server.py` 与 Dockerfile 作为 drawio-desktop+xvfb 备用实现保留。交互式图表编辑与保存后附件更新未做自动化浏览器脚本验收，仅验证了节点可编辑数据与附件读取。
3. **组合格式批量写入**：`splitComplexMarkdownBatches` 与 `/markdown/batches` 已实现并测试；复杂组合格式单次大事务写入仍可能在协同层丢失部分格式，需按“拆小批量写入、以协同数据验收”操作（任务 7.9 既定限制）。
4. **检索权限边界**：实时检索按工作区空间成员/开放空间与当前页 `restricted` 权限记录过滤；Docmost 祖先级受限继承的完整语义以平台原生页面接口为准，专题受限页建议在平台侧复核。
5. **浏览器 UI 自动化**：前端补丁通过 TypeScript 编译、干净构建、静态产物特征检查与网关路由验收；AI 面板交互、代码块拖拽高度与目录高亮未用浏览器 E2E 脚本逐项点击验收。
6. **宿主机渲染进程**：`drawio-render` 为宿主机进程（设计指定的 8082 宿主机服务），系统重启后需执行 `scripts/start-drawio-render.sh` 重新拉起；OPS 手册已记录。
