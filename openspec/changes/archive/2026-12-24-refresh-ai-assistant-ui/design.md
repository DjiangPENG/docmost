# Design

## Context

当前 AI 助教完全通过前端补丁实现：面板位于 `patches/frontend-extra/apps/client/src/features/ai-assistant/`，入口分布在 `patches/frontend` 的顶栏与公共阅读页；构建时由 `scripts/apply-frontend-patches.sh` 覆盖到 Docmost v0.98.1 源码。后端 `/ai/sessions*`、`/ai/chat`、反馈接口均已存在。

Docmost 自带 `marked`、`@docmost/editor-ext` 的 `markdownToHtml`、`DOMPurify`、`@mantine/core` 与 `@tabler/icons-react`，内置 AI Chat 已有 Markdown 安全渲染和站内引用链接处理可参考。目标样式见用户提供的截图 4，详见 proposal.md。

## Goals / Non-Goals

**Goals:**
- 在不改动后端接口的前提下，将入口与面板升级到截图 4 的目标样式并补齐可用性。
- 所有新增代码保持在前端补丁内，随现有镜像构建/发布流程交付。

**Non-Goals:**
- 不新增单条消息永久链接、服务端 TTS、会话重命名/删除或移动端原生应用适配。
- 不改动 Docmost 上游翻译包的大体积文件，不重写内置 AI Chat 功能。
- 不进行 Docmost 本体汉化（已原生支持简体中文）。

## Decisions

### 1. 复用现有 Markdown 渲染链路
使用 `@docmost/editor-ext` 的 `markdownToHtml` 与 `DOMPurify` 渲染助手回答；在净化钩子中处理链接：站内 `/s/...`、`/p/...` 链接通过路由跳转，外链加 `target="_blank" rel="noopener noreferrer"`。流式阶段持续解析并替换 HTML。

- 原因：与内置 AI Chat 行为一致，避免重复实现解析器和 XSS 白名单。
- 备选：引入 `react-markdown` 新依赖；会增大前端包并需要新增依赖锁文件变更，放弃。

### 2. 入口统一为星火图标组件
新增共享样式/组件约定：浅蓝圆角底 + `IconSparkles`。顶栏桌面展示「图标 + AI 助教」文字按钮，公共阅读页顶栏与悬浮入口使用图标按钮，移动端使用图标 + Tooltip；所有入口提供 `aria-label` 与 `t()` 文案。

若工作区启用内置 AI Chat，保留其「AI Chat」入口但不改变原有名称，自研入口使用带浅蓝底的品牌化星火图标与「AI 助教」名称区分；不在顶栏移除内置功能。

- 原因：保持单一视觉语言，同时不破坏上游已有功能。
- 备选：隐藏内置 AI Chat 入口；会静默移除上游功能，放弃。

### 3. 保留自定义右侧抽屉架构，内部改用 Mantine 组件
继续使用 `.ai-panel-drawer` 与 `body.ai-panel-open` 挤压机制（公共页与编辑器均依赖 `--ai-panel-width`），内部改用 `ActionIcon`、`Tooltip`、`Textarea`、`Button`、`Select`/`NativeSelect`、`Loader`、`Collapse` 等 Mantine 组件，颜色使用 Mantine 主题变量与 `light-dark()`。窄屏（`<= 768px`）下抽屉宽度 100vw 且不再挤压正文。

- 原因：现有挤压逻辑已通过验收，替换为 Mantine Modal 会破坏页面布局补丁。
- 备选：改用 Mantine `Drawer` 并重接挤压；改动面过大，放弃。

### 4. 消息与欢迎语模型
将欢迎问候表示为带 `kind: "welcome"` 标记的虚拟助手消息，消息列表为空时展示；渲染复用助手消息组件。真实消息操作行：
- 复制：`navigator.clipboard.writeText`，失败时 `execCommand` 降级，显示约 1.5 秒「已复制」。
- 赞/踩：仅在存在 `messageId` 时展示，调用现有反馈接口。
- 朗读：使用 `speechSynthesis`，不支持时隐藏；再次点击或切换消息时停止。
- 分享：优先 `navigator.share`，否则复制当前页面 URL 与回答文本；不支持剪贴板时隐藏。
生成中的消息不显示操作行；欢迎消息只显示复制、朗读、分享，不显示赞/踩。

### 5. 会话选择器接入真实会话接口
面板打开或进入新页面时调用 `GET /ai/sessions` 获取本人会话列表，映射为「当前会话」+ 历史会话标题；选择历史会话调用 `GET /ai/sessions/{id}/messages` 并转换为现有 `ChatMessage` 结构，保留 `messageId` 与反馈状态。新建会话清空当前消息并清除当前页面绑定的 `sessionId`。生成中禁用选择器与新建按钮；加载失败只提示不阻塞提问。

现有 `get_messages` 返回模型消息结构且不含消息 ID，历史消息无法提交反馈。设计为存储层 `get_messages(include_meta=True)` 增量输出消息 `id`，历史接口再附带 `feedback`；聊天内部调用默认不输出元数据，避免影响 LLM 上下文。`PostgresSessionStore` 与 `MemorySessionStore` 同步支持。

- 原因：向后兼容地满足历史消息反馈恢复，不改变聊天请求与模型历史结构。
- 备选：历史消息隐藏赞踩；会削弱规格要求的消息操作完整性，放弃。

### 6. 流式阅读与停止生成
发送中发送按钮变为「停止生成」，复用现有 `AbortController`；捕获 `AbortError` 时保留已生成内容并标记为中断/已停止，提供重新生成。消息列表通过滚动容器监听用户是否贴近底部（阈值约 80px），仅在底部时随内容更新自动滚动；用户上滚后暂停自动跟随。流式 Markdown 每帧增量更新，React 渲染节流沿用现有 60ms 思考缓冲思路。

### 7. 国际化资源随补丁内置
在 `patches/frontend-extra/.../ai-assistant/locales/` 放置 `zh-CN.json` 与 `en-US.json`，模块加载时通过 i18next `addResourceBundle` 注入现有 `translation` 命名空间，组件使用 `useTranslation()` 与 `t()`；缺键由现有 `fallbackLng: "en-US"` 回退。

- 原因：避免在 `patches/frontend` 复制整份上游 `translation.json` 造成大文件与合并负担。
- 备选：向 `patches/frontend` 添加完整 locale 文件；补丁体积大且升级易冲突，放弃。

### 8. 可访问性与主题
抽屉使用 `role="dialog"`/`aria-modal` 语义，打开时焦点移至输入框，Esc 关闭并恢复触发元素焦点；关闭按钮、操作图标、下拉框均有可访问名称；沿用现有 `prefers-reduced-motion` 处理。所有硬编码颜色替换为 `light-dark()` 与主题变量，确保深色模式对比度。

## Risks / Trade-offs

- [流式 Markdown 每帧重新解析可能卡顿] → 增量更新节流，仅重渲染当前流式消息，完成后再固定 HTML。
- [模型输出恶意或畸形 HTML] → DOMPurify 净化 + 链接协议白名单，仅允许安全链接。
- [历史会话消息字段与前端结构不一致] → 转换层做字段归一化与空值兜底，接口异常显示非阻塞提示。
- [朗读/分享在部分浏览器不可用] → 能力检测后隐藏或降级复制，不产生未处理异常。
- [内置 AI Chat 与自研入口并存造成混淆] → 用不同图标容器与文案区分，测试两种开关状态下的顶栏布局。
- [窄屏挤压规则影响正文] → 媒体查询在窄屏取消挤压并全屏展示，改动公共页与编辑器样式后做响应式检查。
- [前端补丁与上游 v0.98.1 绑定] → 保持补丁仅在既有 manifest 与 frontend-extra 内变更，通过 `scripts/build-frontend-patches.sh` 验证构建。

## Migration Plan

1. 修改补丁源码后执行 `NPM_REGISTRY=https://mirrors.cloud.tencent.com/npm/ scripts/build-frontend-patches.sh` 构建并核对校验值。
2. 通过 `scripts/release.sh <标签>` 发布前端补丁镜像并更新 `DOCMOST_IMAGE`，同时重新构建并启动 `ai-service` 容器以加载历史消息元数据字段；网关心跳与现有冒烟脚本验证编辑器、公共分享页、匿名访问与 AI 问答。
3. 回滚：使用 `scripts/release.sh <上一标签>` 或恢复 `deploy/.env` 中旧 `DOCMOST_IMAGE` 后 `docker compose up -d`。

## Open Questions

无。
