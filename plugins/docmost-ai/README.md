# Docmost AI Claude Code 插件

## 安装

```bash
bash scripts/install-claude-plugin.sh http://<主机>:3020/mcp
source ~/.bashrc
```

脚本只把连接地址和空的令牌环境变量写入用户 shell 配置，不会把令牌写入仓库或插件文件。

## 登录与令牌

1. 浏览器打开 `http://<主机>:3020/signup`，用 Docmost 账号登录。
2. 复制返回页面中的个人令牌（有效期 30 天，每次使用滑动续期），写入环境变量 `DOCMOST_MCP_TOKEN`。
3. 只读需求也可以使用管理员签发的团队只读令牌（180 天）；写工具必须使用**管理员个人令牌**。
4. 若调用写工具返回 401，重新打开 `/signup` 登录并更新令牌。

## 验证

在 Claude Code 中加载本插件并执行工具列表，应看到 12 个工具：`whoami`、`list_spaces`、`list_pages`、`read_page`、`search_pages`、`get_page_links`、`create_page`、`update_page`、`append_to_page`、`rewrite_page_section`、`upload_attachment`、`generate_diagram`。

## 说明

本部署为纯明文 HTTP，未启用 OAuth 授权服务器，统一使用三层令牌鉴权。
