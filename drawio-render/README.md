# Draw.io 无头渲染服务（8082，宿主机/仅内部网络）

把 Draw.io XML 或 Mermaid 导出为带内嵌图表数据的 SVG，并在返回前把内嵌 XML 压缩成纯 ASCII Draw.io 格式（避免中文乱码）。

当前运行实现：`server.mjs`
- 使用 `playwright-core` 驱动本机已缓存的 Playwright Chromium 无头浏览器，打开自托管 Draw.io 的 `export3.html`，调用 Draw.io 官方导出逻辑生成 SVG（含 `content` 图表数据）。
- 通过 `npm install` 安装依赖后，在仓库根目录执行 `scripts/start-drawio-render.sh` 启动（监听 `0.0.0.0:8082`，容器经宿主机网关访问）。
- 可选环境变量：`PORT`（默认 8082）、`CHROMIUM_PATH`（默认自动发现 `~/.cache/ms-playwright/chromium-*/chrome-linux/chrome`）、`DRAWIO_EXPORT_URL`（默认 `http://127.0.0.1:3020/drawio/export3.html`）。

接口：
- `GET /health`
- `POST /render` JSON `{ "title", "source", "diagram_type": "xml" | "mermaid" }` -> `{ "svg": "<svg ...>" }`

`deploy/.env` 中 `DRAWIO_RENDER_URL=http://172.20.0.1:8082`（容器访问宿主机渲染服务）；MCP 服务在拿到 SVG 后会再次确保内嵌 XML 压缩为纯 ASCII Draw.io 格式。

保留的 `render_server.py` / `Dockerfile` 是 `drawio-desktop + xvfb` 命令行方案的备用实现；当前环境无法访问 GitHub 下载 `drawio-desktop` deb，因此默认使用上面的 Chromium 渲染方案。
