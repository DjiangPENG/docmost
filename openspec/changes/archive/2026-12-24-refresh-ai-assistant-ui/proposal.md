# Proposal

## Why

AI 助教的入口分散且视觉不统一（顶栏文字链接、公共页描边按钮、右下角蓝色胶囊），面板布局较简陋，回答内容未渲染 Markdown 与可跳转引用链接，与目标样式（截图 4）和产品阅读体验不一致。Docmost 已原生支持简体中文设置，无需汉化，但自研 AI 面板需跟随界面语言切换。

## What Changes

- 统一 AI 助手入口：所有入口使用浅蓝圆角底 + 星火图标（桌面可搭配文字，移动端/公共页/悬浮入口使用纯图标 + Tooltip），并处理与内置 AI Chat 入口重复的问题。
- 按截图 4 重做 AI 面板：
  - 顶部仅保留标题与蓝色关闭图标。
  - 用首条助手欢迎消息替代空状态文案。
  - 助手消息增加操作图标行：复制、赞、踩、朗读、分享（降级实现）。
  - 控制栏移到底部输入区上方，标签为「会话」「思考强度」，档位保留无/低/高/最高。
  - 输入框与发送按钮并排。
- 会话下拉接入现有会话接口：可显示当前会话、切换历史会话、新建会话并加载历史消息。
- 补齐阅读与交互：回答以安全 Markdown 渲染，引用链接可点击跳转；流式输出自动滚动到底部；支持停止生成；思考区与工具步骤使用统一视觉；深色主题与移动端全屏适配；Esc 关闭与焦点管理。
- AI 面板全部文案接入 Docmost i18n，跟随用户界面语言（中文/英文至少完整）。
- 会话历史接口以向后兼容方式补充每条消息的 id 与助手消息的反馈值，用于切换历史会话后的赞踩恢复；其余 AI 接口不变。
- 单条消息永久链接不在本次范围，分享使用 Web Share 或复制页面链接与回答文本降级。
- 修复顶栏 `PageHeader` 在页面数据尚未加载时访问 `page.lastUpdatedBy` 导致页面路由崩溃的问题（增加空数据守卫）。

## Capabilities

### New Capabilities

无。

### Modified Capabilities

- `frontend-experience`: 修改「AI 面板入口与右侧抽屉」要求，并新增 AI 面板统一入口图标、截图 4 布局、会话切换、消息操作、Markdown 与引用渲染、响应式与国际化等行为。

## Impact

- 前端补丁：
  - `patches/frontend-extra/apps/client/src/features/ai-assistant/ai-panel.tsx`
  - `patches/frontend-extra/apps/client/src/features/ai-assistant/ai-panel.css`
  - `patches/frontend/apps/client/src/components/layouts/global/app-header.tsx` 及其样式
  - `patches/frontend/apps/client/src/features/page/components/header/page-header.tsx`（新增空数据守卫补丁）
  - `patches/frontend/apps/client/src/features/public-space/components/docs/docs-shell.tsx` 与 `docs.module.css`
  - 客户端语言包 `docmost/apps/client/public/locales/{zh-CN,en-US}/translation.json`
- 复用已有依赖：`marked`、`dompurify`、`@mantine/core`、`@tabler/icons-react`；无数据库结构变更。
- `ai-service/app/sessions.py` 与 `ai-service/app/main.py`：会话历史接口增量返回 `id` 与 `feedback` 字段，其余请求协议保持不变；同步更新 `ai-service/tests/test_chat_endpoints.py`。
- 现有 `GET /ai/sessions`、`POST /ai/sessions`、`POST /ai/sessions/{id}/feedback` 与 `/ai/chat` 保持不变。
