#!/usr/bin/env bash
set -euo pipefail

# Usage: install-claude-plugin.sh <mcp-url> [profile-file]
MCP_URL="${1:-http://localhost:3020/mcp}"
PROFILE="${2:-$HOME/.bashrc}"
PLUGIN_DIR="$(cd "$(dirname "$0")/.." && pwd)"

if ! command -v claude >/dev/null 2>&1; then
  echo "未找到 claude 命令；请先安装 Claude Code CLI。" >&2
  exit 1
fi

if ! grep -q "DOCMOST_MCP_URL=" "$PROFILE" 2>/dev/null; then
  printf '\nexport DOCMOST_MCP_URL=%q\n' "$MCP_URL" >> "$PROFILE"
fi
if ! grep -q "DOCMOST_MCP_TOKEN=" "$PROFILE" 2>/dev/null; then
  printf 'export DOCMOST_MCP_TOKEN=""\nexport DOCMOST_MCP_LOGIN_URL=%q\n' "${MCP_URL%/mcp}/signup" >> "$PROFILE"
fi

echo "插件目录: $PLUGIN_DIR"
echo "已将 DOCMOST_MCP_URL 与 DOCMOST_MCP_TOKEN 占位写入 $PROFILE（不包含令牌明文）。"
echo "请执行: source $PROFILE，然后访问 ${MCP_URL%/mcp}/signup 登录，将个人令牌填入 DOCMOST_MCP_TOKEN。"
echo "在 Claude Code 中安装插件: claude plugin marketplace add \"$PLUGIN_DIR\" 或按本地插件目录加载，然后请求 MCP 工具列表验证。"
