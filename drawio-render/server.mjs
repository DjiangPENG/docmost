import fs from "node:fs";
import http from "node:http";
import os from "node:os";
import path from "node:path";
import { chromium } from "playwright-core";

const PORT = Number(process.env.PORT || 8082);
const EXPORT_URL =
  process.env.DRAWIO_EXPORT_URL || "http://127.0.0.1:3020/drawio/export3.html";
function findChromium() {
  if (process.env.CHROMIUM_PATH) return process.env.CHROMIUM_PATH;
  const cache = path.join(os.homedir(), ".cache", "ms-playwright");
  try {
    const candidates = fs
      .readdirSync(cache)
      .filter((name) => name.startsWith("chromium-"))
      .sort()
      .reverse();
    for (const name of candidates) {
      const executable = path.join(cache, name, "chrome-linux", "chrome");
      if (fs.existsSync(executable)) return executable;
    }
  } catch {
    // fall through to playwright default resolution
  }
  return undefined;
}
const CHROMIUM_PATH = findChromium();
const USER_AGENT =
  "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/120 Safari/537.36 draw.io/24.0.4 Electron/30.0.0";

function escapeXml(value) {
  return String(value ?? "")
    .replace(/&/g, "&amp;")
    .replace(/"/g, "&quot;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;");
}

export function mermaidToMxfile(source) {
  const nodes = [];
  const edges = [];
  const nodeIds = new Map();
  const addNode = (label) => {
    if (!nodeIds.has(label)) {
      nodeIds.set(label, `n${nodeIds.size + 1}`);
      nodes.push(label);
    }
  };
  for (const rawLine of source.split(/\r?\n/)) {
    const line = rawLine.trim().replace(/;$/, "");
    if (!line || /^(flowchart|graph|%%)\b/.test(line)) continue;
    const edge = line.match(/^(.+?)\s*-->\s*(?:\|([^|]*)\|\s*)?(.+)$/);
    if (edge) {
      const left = edge[1].trim();
      const label = (edge[2] || "").trim();
      const right = edge[3].trim();
      addNode(left);
      addNode(right);
      edges.push([nodeIds.get(left), nodeIds.get(right), label]);
    } else {
      addNode(line);
    }
  }
  const cells = ['<mxCell id="0"/>', '<mxCell id="1" parent="0"/>'];
  nodes.forEach((label, index) => {
    const visible = label.replace(/[\[\]{}()"']/g, "").trim();
    cells.push(
      `<mxCell id="${nodeIds.get(label)}" value="${escapeXml(visible)}" style="rounded=1;whiteSpace=wrap;" vertex="1" parent="1"><mxGeometry x="80" y="${80 + index * 90}" width="140" height="50" as="geometry"/></mxCell>`
    );
  });
  edges.forEach(([src, tgt, label], index) => {
    cells.push(
      `<mxCell id="e${index + 1}" value="${escapeXml(label)}" style="edgeStyle=orthogonalEdgeStyle;" edge="1" parent="1" source="${src}" target="${tgt}"><mxGeometry relative="1" as="geometry"/></mxCell>`
    );
  });
  const model = `<mxGraphModel><root>${cells.join("")}</root></mxGraphModel>`;
  return `<mxfile host="app.diagrams.net"><diagram name="Mermaid">${model}</diagram></mxfile>`;
}

function normalizeXml(source, diagramType) {
  if (diagramType === "mermaid") return mermaidToMxfile(source);
  if (source.includes("<mxfile")) return source;
  return `<mxfile host="app.diagrams.net"><diagram name="Page-1">${source}</diagram></mxfile>`;
}

export class DrawioRenderer {
  constructor() {
    this.browser = null;
    this.context = null;
    this.page = null;
    this.queue = Promise.resolve();
  }

  async ensurePage() {
    if (!this.browser) {
      this.browser = await chromium.launch({
        ...(CHROMIUM_PATH ? { executablePath: CHROMIUM_PATH } : {}),
        headless: true,
        args: ["--no-sandbox", "--disable-dev-shm-usage"],
      });
      this.context = await this.browser.newContext({ userAgent: USER_AGENT });
      await this.context.addInitScript(() => {
        window.__messages = [];
        window.__listeners = {};
        window.electron = {
          registerMsgListener: (name, callback) => {
            (window.__listeners[name] = window.__listeners[name] || []).push(callback);
          },
          sendMessage: (type, data) => {
            window.__messages.push({ type, data });
          },
        };
      });
    }
    if (!this.page) {
      this.page = await this.context.newPage();
      await this.page.goto(EXPORT_URL, { waitUntil: "load", timeout: 30000 });
    } else {
      await this.page.reload({ waitUntil: "load", timeout: 30000 });
    }
    await this.page.waitForFunction(
      () => window.shapesLoaded === true && typeof render === "function",
      { timeout: 15000 }
    );
  }

  async render(source, diagramType = "xml") {
    const run = async () => {
      await this.ensurePage();
      const xml = normalizeXml(source, diagramType);
      await this.page.evaluate(() => {
        window.__messages = [];
        document.querySelectorAll("#LoadingComplete").forEach((el) => el.remove());
      });
      await this.page.evaluate(
        ({ xml }) => {
          render({ xml, format: "svg", embedXml: "1", scale: "1", border: 8 });
        },
        { xml }
      );
      await this.page.waitForFunction(
        () =>
          document.getElementById("LoadingComplete") ||
          window.__messages.some((m) => m.type === "render-finished"),
        { timeout: 20000 }
      );
      const svg = await this.page.evaluate(() => {
        for (const callback of window.__listeners["get-svg-data"] || []) {
          callback({});
        }
        const message = window.__messages.find((m) => m.type === "svg-data");
        return message?.data || "";
      });
      if (!svg.includes("<svg")) throw new Error("drawio export did not return SVG");
      return svg;
    };
    const next = this.queue.then(run, run);
    this.queue = next.catch(() => {});
    return next;
  }

  async close() {
    if (this.browser) await this.browser.close();
    this.browser = null;
    this.context = null;
    this.page = null;
  }
}

const renderer = new DrawioRenderer();

function sendJson(res, status, payload) {
  const body = JSON.stringify(payload);
  res.writeHead(status, {
    "content-type": "application/json; charset=utf-8",
    "content-length": Buffer.byteLength(body),
  });
  res.end(body);
}

const server = http.createServer(async (req, res) => {
  if (req.method === "GET" && req.url === "/health") {
    return sendJson(res, 200, { status: "ok", service: "drawio-render" });
  }
  if (req.method !== "POST" || req.url !== "/render") {
    return sendJson(res, 404, { error: "not found" });
  }
  const chunks = [];
  for await (const chunk of req) chunks.push(chunk);
  try {
    const payload = JSON.parse(Buffer.concat(chunks).toString("utf-8") || "{}");
    if (!payload.source) return sendJson(res, 400, { error: "source is required" });
    const diagramType = payload.diagram_type || "xml";
    if (!["xml", "mermaid"].includes(diagramType)) {
      return sendJson(res, 400, { error: "diagram_type must be xml or mermaid" });
    }
    const svg = await renderer.render(payload.source, diagramType);
    return sendJson(res, 200, { svg });
  } catch (error) {
    return sendJson(res, 500, { error: error.message || String(error) });
  }
});

if (import.meta.url === `file://${process.argv[1]}`) {
  server.listen(PORT, "0.0.0.0", () => {
    console.log(`drawio-render listening on ${PORT}`);
  });
}
