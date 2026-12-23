---
description: 登录 Docmost AI 并签发个人 MCP 令牌
---

引导用户打开 `http://<主机>:3020/signup`，使用 Docmost 工作区账号登录并复制签发的个人令牌（30 天滑动续期）。
随后让用户执行：

```bash
export DOCMOST_MCP_TOKEN='<个人令牌>'
export DOCMOST_MCP_URL='http://<主机>:3020/mcp'
```

提醒：个人令牌仅管理员可用于写工具，不要写入仓库或提交到版本控制。
