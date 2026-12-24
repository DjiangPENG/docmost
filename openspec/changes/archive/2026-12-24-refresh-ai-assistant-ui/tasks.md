# Tasks

## 1. 统一 AI 助教入口与图标

- [x] 1.1 在 `patches/frontend` 中新增统一的星火图标入口组件（浅蓝圆角底 + `IconSparkles`，支持图标+文字与纯图标两种形态，带 `aria-label`、Tooltip 与 `t()` 文案），确认编辑器顶栏、公共阅读页顶栏、移动端与悬浮入口均复用它
- [x] 1.2 改造 `patches/frontend/apps/client/src/components/layouts/global/app-header.tsx` 的「AI 助教」入口为统一图标样式，并验证工作区内置 AI Chat 开启/关闭两种情况下入口不重叠、名称可区分
- [x] 1.3 改造 `patches/frontend/apps/client/src/features/public-space/components/docs/docs-shell.tsx` 与 `docs.module.css` 的公共页入口，并验证匿名分享页与公共空间顶栏展示一致
- [x] 1.4 调整 `ai-panel.css` 中悬浮 `.ai-panel-launcher` 为统一图标入口（含打开/关闭位移与 Tooltip），在宽屏与窄屏下目视确认不遮挡正文且可点击

## 2. AI 面板国际化

- [x] 2.1 新增 `patches/frontend-extra/apps/client/src/features/ai-assistant/locales/zh-CN.json` 与 `en-US.json`，覆盖标题、欢迎语、会话/思考强度标签、档位、占位符、操作按钮、状态与错误提示
- [x] 2.2 在 AI 面板模块中通过 i18next `addResourceBundle` 注入资源并替换 `ai-panel.tsx` 与入口组件中的所有硬编码文案，验证切换 `zh-CN`/`en-US` 时面板与入口全部同步且缺失键回退英文
- [x] 2.3 更新 `deploy/OPS.md` 或 `deploy/README.md` 中的 AI 面板语言说明，确认文档描述与实际界面语言切换行为一致

## 3. 面板布局、主题与可访问性

- [x] 3.1 按目标样式重写面板头部：仅保留标题与蓝色关闭图标按钮，验证关闭后正文挤压恢复且面板不卸载、草稿保留
- [x] 3.2 实现欢迎问候虚拟消息替换空状态文案，验证首次打开显示欢迎语与可用操作行，发送首条消息后欢迎语仍按既有规则处理且不产生重复问候
- [x] 3.3 将控制栏移到输入区上方并定义「会话」「思考强度」两个选择器，思考强度保留无/低/高/最高四档且默认高档，验证与现有 `/ai/chat` 请求参数一致
- [x] 3.4 将输入框与发送按钮改为同一行布局，验证 Enter 发送、Shift+Enter 换行、禁用态与生成态按钮切换正常
- [x] 3.5 使用 Mantine 组件与 `light-dark()`/主题变量替换硬编码颜色与原生控件，验证浅色/深色主题下文字、边框、用户气泡、按钮与状态颜色可读
- [x] 3.6 在 `<=768px` 断点实现全屏抽屉并取消正文挤压，验证移动端无横向滚动、正文不被固定宽度挤压
- [x] 3.7 补齐 `role="dialog"`/`aria-modal`、打开聚焦输入框、Esc 关闭、关闭后焦点返回入口及减少动态效果支持，并通过键盘操作验证

## 4. Markdown 与引用渲染

- [x] 4.1 复用 `@docmost/editor-ext` 的 `markdownToHtml` 与 `DOMPurify` 渲染助手回答，配置链接净化钩子：站内链接走路由跳转、外链加 `target="_blank" rel="noopener noreferrer"`，验证引用链接可点击且跳到正确页面/小节
- [x] 4.2 用户消息保持纯文本展示（保留换行），验证输入 HTML/脚本按文本显示且不执行
- [x] 4.3 在流式增量更新中渲染 Markdown（段落、列表、代码块、表格、链接），验证生成过程中无整段闪烁、完成后内容稳定
- [x] 4.4 增加渲染安全测试（恶意 `<script>`、事件属性、`javascript:` 链接被过滤），并运行前端测试或最小构建验证通过

## 5. 会话切换、消息操作与流式控制

- [x] 5.1 接入 `GET /ai/sessions` 与 `GET /ai/sessions/{id}/messages`：实现「当前会话」占位、历史会话加载与新建会话，验证切换后消息与 `messageId`/反馈状态正确恢复、用户隔离仍由后端保证
- [x] 5.2 生成中禁用会话选择器与新建会话，验证并发请求不会从 UI 触发，加载失败显示非阻塞提示且可继续提问
- [x] 5.3 实现助手消息操作行：复制（含已复制反馈与降级）、赞/踩（复用反馈接口并标记选中）、朗读（`speechSynthesis` 能力检测与切换/停止）、分享（`navigator.share` 优先，否则复制页面链接与回答摘要），验证不支持能力时隐藏或降级不报错
- [x] 5.4 将生成中的发送按钮切换为「停止生成」并复用 `AbortController`，验证中止后保留已生成内容、状态标记正确且可重新生成
- [x] 5.5 实现贴近底部时的自动滚动跟随与用户上滚后暂停跟随，验证长回答流式输出与手动回看历史时的滚动行为
- [x] 5.6 优化思考过程折叠区、工具步骤状态与错误/中断/重新生成展示，验证七类 SSE 事件在面板中均有对应可见状态

## 6. 构建与端到端验证

- [x] 6.1 运行 `scripts/apply-frontend-patches.sh` 到临时 Docmost 源码目录，确认补丁无冲突、所有新增文件与 manifest 一致
- [x] 6.2 执行 `NPM_REGISTRY=https://mirrors.cloud.tencent.com/npm/ scripts/build-frontend-patches.sh` 并记录 `checksum.txt`，验证客户端构建成功
- [x] 6.3 通过 `scripts/release.sh <标签>` 发布到验收环境，运行 `scripts/healthcheck.sh`、`scripts/smoke-docmost.sh` 与 `scripts/mcp_acceptance.py` 相关验收脚本，验证编辑器页、匿名分享页、公共空间页的入口与面板
- [x] 6.4 在验收环境手工回归：浅色/深色、桌面/窄屏、中文/英文、会话切换、复制/朗读/分享降级、停止生成与引用跳转全部符合规格
