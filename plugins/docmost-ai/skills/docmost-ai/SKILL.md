---
name: docmost-ai
description: 通过 Docmost AI MCP 工具查询与编辑团队文档。当用户询问团队文档、规范、周报或要求写入/修改 Docmost 页面时使用。
---

# Docmost AI 技能

当前 MCP 服务共 12 个工具（6 个只读、6 个写工具）。

## 工具选择

- 确认当前身份：`whoami`
- 浏览空间与页面：`list_spaces`、`list_pages`
- 阅读页面：`read_page(page_id)`
- 搜索团队文档：`search_pages(query)`（优先用关键词/中文二元组）
- 查询页面链接：`get_page_links(page_id)`（只读；返回入链 `incoming`、出链 `outgoing` 及层级父子页，条目含页面 id、标题、slug、可跳转 url 与链接类型 `hierarchy`/`mention`/`link_internal`/`link_plain`/`unknown`）
- 新建页面：`create_page(title, space_id, content)`
- 覆盖更新页面：`update_page(page_id, content, title?)`
- 追加内容：`append_to_page(page_id, content)`
- 局部改写：`rewrite_page_section(page_id, old_text, new_text)`（原文必须唯一匹配）
- 上传附件：`upload_attachment(filename, content_base64)`（≤15MB 直接上传）
- 生成图表：`generate_diagram(title, source, diagram_type, page_id?, anchor_text?, position?, index?)`

## 权限与写操作约束

- 读工具（含 `get_page_links`）对任意有效令牌开放；`create_page`、`update_page`、`append_to_page`、`rewrite_page_section`、`upload_attachment`、`generate_diagram` 必须使用**管理员个人令牌**。
- `get_page_links` 页面不存在或无权访问时返回明确错误；需要了解页面上下文关联时先调用它，不要用写操作试探。
- 只读令牌调用写工具会返回 401，请引导用户在登录页 `/signup` 登录后签发个人令牌并更新 `DOCMOST_MCP_TOKEN`。
- 普通用户的个人令牌调用写工具会被拒绝（无权限），不要重试。
- 写入前先用 `read_page` 或 `search_pages` 确认目标页面与原文；局部改写命中多处时会返回候选预览，需补充更精确原文。
- 大文件（>15MB）不能直接上传，请登录换取令牌后走表单上传。
- 图表插入位置参数 `anchor_text` 与 `index` 不可同时指定；`position` 只能是 `before`/`after` 且必须配合 `anchor_text`。
