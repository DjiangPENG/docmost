import http from "node:http";
import { pathToFileURL } from "node:url";

import { AuditLog } from "./audit.mjs";
import {
  appendBlocks,
  batchEdit,
  execute,
  patchAttachmentPaths,
  readBlockTree,
  rewriteByPath,
  rewriteSection,
} from "./block-engine.mjs";
import { CollabHub } from "./collab-hub.mjs";
import { DocmostHttpClient } from "./docmost-http.mjs";
import { MarkdownWriter, splitComplexMarkdownBatches } from "./markdown-writer.mjs";
import { pollForContent, withDeadlines } from "./write-flow.mjs";

const JSON_HEADERS = { "content-type": "application/json; charset=utf-8" };

function sendJson(res, status, payload) {
  const body = JSON.stringify(payload);
  res.writeHead(status, { ...JSON_HEADERS, "content-length": Buffer.byteLength(body) });
  res.end(body);
}

async function readJson(req) {
  const chunks = [];
  for await (const chunk of req) chunks.push(chunk);
  if (!chunks.length) return {};
  try {
    return JSON.parse(Buffer.concat(chunks).toString("utf-8"));
  } catch {
    throw new Error("请求体不是合法 JSON");
  }
}

export function createHandler({
  token,
  hub = new CollabHub(),
  audit = new AuditLog(),
  writer = null,
  readPage = null,
  upstreamTimeoutMs = 5000,
  totalDeadlineMs = 3000,
} = {}) {
  const config = { upstreamTimeoutMs, totalDeadlineMs };

  return async function handler(req, res) {
    const url = new URL(req.url, "http://localhost");
    if (url.pathname === "/health" && req.method === "GET") {
      return sendJson(res, 200, { status: "ok", service: "editing-proxy" });
    }

    const supplied = req.headers["x-internal-token"];
    if (!token || supplied !== token) {
      return sendJson(res, 401, { error: "invalid internal token" });
    }

    const operator = String(req.headers["x-user-id"] || req.headers["x-user-email"] || "unknown");
    const role = String(req.headers["x-user-role"] || "");
    const pageId = url.searchParams.get("pageId") || "";

    const requireAdmin = (action) => {
      if (role !== "admin") {
        audit.record({
          operator,
          action,
          pageId,
          result: "denied",
          state: "not_applied",
          error: "写操作仅管理员可用",
        });
        sendJson(res, 403, { error: "写操作仅管理员可用", state: "not_applied" });
        return false;
      }
      return true;
    };

    const finishMutation = (result, action, pid, meta = {}) => {
      const ok = result.state === "applied" || result.state === "confirmed";
      audit.record({
        operator,
        action,
        pageId: pid,
        result: ok ? "success" : result.state,
        state: result.state,
        error: result.error || null,
      });
      const status = result.state === "not_applied" ? 409 : 200;
      return sendJson(res, status, { ...meta, ...result });
    };

    try {
      if (req.method === "GET" && url.pathname === "/blocks/tree") {
        if (!pageId) return sendJson(res, 400, { error: "pageId required" });
        return sendJson(res, 200, { pageId, blocks: hub.readTree(pageId) });
      }
      if (req.method === "GET" && url.pathname === "/audit") {
        return sendJson(res, 200, { entries: audit.list(pageId) });
      }
      if (req.method !== "POST") {
        return sendJson(res, 404, { error: "not found" });
      }
      const body = await readJson(req);
      const pid = body.pageId || pageId;

      switch (url.pathname) {
        case "/blocks/read": {
          if (!pid) return sendJson(res, 400, { error: "pageId required" });
          const doc = hub.loadDoc(pid);
          const blocks = readBlockTree(doc);
          if (body.path !== undefined) {
            const found = blocks.find((b) => b.path === String(body.path));
            if (!found) return sendJson(res, 404, { error: `路径不存在: ${body.path}` });
            return sendJson(res, 200, { pageId: pid, block: found });
          }
          return sendJson(res, 200, { pageId: pid, blocks });
        }
        case "/blocks/op": {
          if (!requireAdmin("blocks.op")) return;
          if (!pid || !body.op) return sendJson(res, 400, { error: "pageId and op required" });
          const result = hub.applyOp(pid, body.op);
          return finishMutation(result, `blocks.${body.op.type}`, pid, { pageId: pid });
        }
        case "/append": {
          if (!requireAdmin("append")) return;
          if (!pid || !Array.isArray(body.blocks)) {
            return sendJson(res, 400, { error: "pageId and blocks required" });
          }
          const result = hub.applyMutation(pid, (doc) => appendBlocks(doc, body.blocks));
          return finishMutation(result, "append", pid, { pageId: pid });
        }
        case "/rewrite": {
          if (!requireAdmin("rewrite")) return;
          if (!pid) return sendJson(res, 400, { error: "pageId required" });
          let result;
          if (body.path !== undefined) {
            result = hub.applyMutation(pid, (doc) =>
              rewriteByPath(doc, body.path, body.oldText, body.newText)
            );
          } else {
            result = hub.applyMutation(pid, (doc) =>
              rewriteSection(doc, body.oldText, body.newText)
            );
          }
          return finishMutation(result, "rewrite", pid, { pageId: pid });
        }
        case "/batch": {
          if (!requireAdmin("batch")) return;
          if (!pid || !Array.isArray(body.ops)) {
            return sendJson(res, 400, { error: "pageId and ops required" });
          }
          const result = hub.applyMutation(pid, (doc) => batchEdit(doc, body.ops));
          return finishMutation(result, "batch", pid, { pageId: pid });
        }
        case "/attachments/patch": {
          if (!requireAdmin("attachments.patch")) return;
          if (!pid) return sendJson(res, 400, { error: "pageId required" });
          const result = hub.applyMutation(pid, (doc) => {
            const patched = patchAttachmentPaths(doc);
            return {
              state: patched.patched > 0 ? "applied" : "applied",
              doc: patched.doc,
              patched: patched.patched,
            };
          });
          return finishMutation(result, "attachments.patch", pid, { pageId: pid });
        }
        case "/docmost/rewrite": {
          if (!requireAdmin("docmost.rewrite")) return;
          if (!writer) return sendJson(res, 503, { error: "markdown writer not configured" });
          if (!pid || !body.oldText) {
            return sendJson(res, 400, { error: "pageId and oldText required" });
          }
          const page = await writer.client.readPage(pid);
          const content = typeof page?.content === "string" ? page.content : JSON.stringify(page?.content ?? "");
          const oldText = String(body.oldText);
          const newText = String(body.newText ?? "");
          const hits = content.split(oldText).length - 1;
          if (hits !== 1) {
            const candidates = [];
            if (hits > 1) {
              let start = 0;
              for (let i = 0; i < hits; i += 1) {
                const idx = content.indexOf(oldText, start);
                candidates.push(content.slice(Math.max(0, idx - 20), idx + oldText.length + 20));
                start = idx + 1;
              }
            }
            const message = hits === 0 ? "未找到匹配原文，文档未修改" : "原文命中多处，无法唯一定位，请补充上下文";
            audit.record({
              operator,
              action: "docmost.rewrite",
              pageId: pid,
              result: "not_applied",
              state: "not_applied",
              error: message,
            });
            return sendJson(res, 409, {
              state: "not_applied",
              error: message,
              candidates,
            });
          }
          const updated = content.replace(oldText, newText);
          await writer.client.updatePageMarkdown(pid, updated);
          audit.record({
            operator,
            action: "docmost.rewrite",
            pageId: pid,
            result: "success",
            state: "applied",
          });
          return sendJson(res, 200, { state: "applied", pageId: pid, content: updated });
        }
        case "/markdown/new": {
          if (!requireAdmin("markdown.new")) return;
          if (!writer) return sendJson(res, 503, { error: "markdown writer not configured" });
          if (!body.spaceId || !body.title) {
            return sendJson(res, 400, { error: "spaceId and title required" });
          }
          const outcome = await withDeadlines(
            () => writer.createPageWithMarkdown(body),
            config
          );
          if (outcome.state === "result_unknown") {
            audit.record({
              operator,
              action: "markdown.new",
              pageId: pid,
              result: "result_unknown",
              state: "result_unknown",
              error: outcome.error,
            });
            return sendJson(res, 504, { state: "result_unknown", error: outcome.error });
          }
          audit.record({
            operator,
            action: "markdown.new",
            pageId: outcome.result?.page?.id || "",
            result: "success",
            state: "applied",
          });
          return sendJson(res, 200, { state: "applied", result: outcome.result });
        }
        case "/markdown/append": {
          if (!requireAdmin("markdown.append")) return;
          if (!writer) return sendJson(res, 503, { error: "markdown writer not configured" });
          if (!pid) return sendJson(res, 400, { error: "pageId required" });
          const outcome = await withDeadlines(
            () => writer.appendMarkdown(pid, body.markdown || "", body.images || {}),
            config
          );
          if (outcome.state === "result_unknown") {
            audit.record({
              operator,
              action: "markdown.append",
              pageId: pid,
              result: "result_unknown",
              state: "result_unknown",
              error: outcome.error,
            });
            return sendJson(res, 504, { state: "result_unknown", error: outcome.error });
          }
          audit.record({
            operator,
            action: "markdown.append",
            pageId: pid,
            result: "success",
            state: "applied",
          });
          return sendJson(res, 200, { state: "applied", result: outcome.result });
        }
        case "/markdown/batches": {
          const batches = splitComplexMarkdownBatches(
            body.markdown || "",
            Math.min(Number(body.batchSize) || 3, 10)
          );
          return sendJson(res, 200, { batches });
        }
        case "/confirm-write": {
          if (!pid) return sendJson(res, 400, { error: "pageId required" });
          if (!readPage) return sendJson(res, 503, { error: "page reader not configured" });
          const timeoutMs = Math.min(Number(body.timeoutMs) || 16000, 16000);
          const outcome = await pollForContent({
            readPage,
            pageId: pid,
            marker: body.marker || "",
            maxWaitMs: timeoutMs,
            pollIntervalMs: Number(body.pollIntervalMs) || 2000,
            ...(body._sleep ? { sleep: body._sleep, now: body._now } : {}),
          });
          audit.record({
            operator,
            action: "confirm-write",
            pageId: pid,
            result: outcome.state,
            state: outcome.state,
            error: outcome.error || null,
          });
          return sendJson(res, outcome.state === "confirmed" ? 200 : 504, outcome);
        }
        default:
          return sendJson(res, 404, { error: "not found" });
      }
    } catch (error) {
      return sendJson(res, 500, { error: error.message || String(error) });
    }
  };
}

export function createProxyServer(options = {}) {
  const hub = options.hub || new CollabHub();
  const audit = options.audit || new AuditLog(options.auditFile || "");
  const handler = createHandler({ ...options, hub, audit });
  const server = http.createServer(handler);
  return { server, hub, audit };
}

if (import.meta.url === pathToFileURL(process.argv[1] || "").href) {
  const token = process.env.EDITING_PROXY_TOKEN || "";
  if (!token) {
    console.error("EDITING_PROXY_TOKEN is required");
    process.exit(1);
  }
  const docmostClient = process.env.DOCMOST_URL
    ? new DocmostHttpClient({
        baseUrl: process.env.DOCMOST_URL,
        email: process.env.DOCMOST_ADMIN_EMAIL || "",
        password: process.env.DOCMOST_ADMIN_PASSWORD || "",
        sessionToken: process.env.DOCMOST_SESSION_TOKEN || "",
      })
    : null;
  const { server } = createProxyServer({
    token,
    audit: new AuditLog(process.env.AUDIT_FILE || "data/audit.jsonl"),
    writer: docmostClient ? new MarkdownWriter(docmostClient) : null,
    readPage: docmostClient ? (pageId) => docmostClient.readPage(pageId) : null,
    upstreamTimeoutMs: Number(process.env.UPSTREAM_TIMEOUT_MS || 5000),
    totalDeadlineMs: Number(process.env.TOTAL_DEADLINE_MS || 3000),
  });
  const port = Number(process.env.PORT || 3052);
  server.listen(port, "0.0.0.0", () => {
    console.log(`editing-proxy listening on ${port}`);
  });
}
