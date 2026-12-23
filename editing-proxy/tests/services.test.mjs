import test from "node:test";
import assert from "node:assert/strict";
import http from "node:http";

import { AuditLog } from "../src/audit.mjs";
import { CollabHub, createYjsClient } from "../src/collab-hub.mjs";
import { createDoc } from "../src/block-engine.mjs";
import { MarkdownWriter, splitComplexMarkdownBatches } from "../src/markdown-writer.mjs";
import { createProxyServer } from "../src/server.mjs";
import { pollForContent, withDeadlines } from "../src/write-flow.mjs";

async function request(port, method, path, { headers = {}, body } = {}) {
  const response = await fetch(`http://127.0.0.1:${port}${path}`, {
    method,
    headers: { "content-type": "application/json", ...headers },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  return { status: response.status, body: await response.json() };
}

async function startServer(options = {}) {
  const { server, hub, audit } = createProxyServer({ token: "secret", ...options });
  await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
  const port = server.address().port;
  return { server, hub, audit, port };
}

test("Yjs 协同客户端实时收到块更新且未保存编辑不丢失", () => {
  const hub = new CollabHub();
  const client = createYjsClient("p1", hub);
  hub.applyOp("p1", { type: "append", blocks: [{ id: "a", type: "paragraph", text: "初始" }] });
  assert.equal(client.getDoc().children[0].text, "初始");
  client.setDoc(createDoc([{ id: "draft", type: "paragraph", text: "本地未保存编辑" }]));
  hub.applyOp("p1", {
    type: "append",
    blocks: [{ id: "b", type: "paragraph", text: "管理员追加" }],
  });
  const ids = client.getDoc().children.map((b) => b.id);
  assert.ok(ids.includes("b"));
  assert.ok(ids.includes("draft"));
  client.close();
});

test("编辑代理要求内部共享令牌与管理员角色并记录审计", async () => {
  const ctx = await startServer();
  try {
    assert.equal((await request(ctx.port, "GET", "/health")).status, 200);
    const noToken = await request(ctx.port, "POST", "/append", {
      body: { pageId: "p1", blocks: [{ type: "paragraph", text: "x" }] },
    });
    assert.equal(noToken.status, 401);

    ctx.hub.replaceDoc("p1", createDoc([{ id: "a", type: "paragraph", text: "原文" }]));
    const headers = { "x-internal-token": "secret", "x-user-id": "u1", "x-user-role": "user" };
    const denied = await request(ctx.port, "POST", "/append", {
      headers,
      body: { pageId: "p1", blocks: [{ type: "paragraph", text: "越权" }] },
    });
    assert.equal(denied.status, 403);
    assert.equal(ctx.hub.loadDoc("p1").children.length, 1);
    assert.equal(ctx.audit.entries.at(-1).result, "denied");

    const admin = { "x-internal-token": "secret", "x-user-id": "admin1", "x-user-role": "admin" };
    const appended = await request(ctx.port, "POST", "/append", {
      headers: admin,
      body: { pageId: "p1", blocks: [{ id: "b", type: "paragraph", text: "追加" }] },
    });
    assert.equal(appended.status, 200);
    assert.equal(appended.body.state, "applied");
    assert.equal(ctx.hub.loadDoc("p1").children.length, 2);
    assert.equal(ctx.audit.entries.at(-1).result, "success");

    const tree = await request(ctx.port, "GET", "/blocks/tree?pageId=p1", { headers: admin });
    assert.equal(tree.status, 200);
    assert.equal(tree.body.blocks.length, 2);
    const rewrite = await request(ctx.port, "POST", "/rewrite", {
      headers: admin,
      body: { pageId: "p1", oldText: "原文", newText: "新文" },
    });
    assert.equal(rewrite.body.state, "applied");
    assert.equal(ctx.hub.loadDoc("p1").children[0].text, "新文");
  } finally {
    ctx.server.close();
  }
});

test("整体时限先于上游超时返回结果未确认", async () => {
  const result = await withDeadlines(
    () => new Promise((resolve) => setTimeout(() => resolve("late"), 200)),
    { upstreamTimeoutMs: 150, totalDeadlineMs: 20 }
  );
  assert.equal(result.state, "result_unknown");
  assert.match(result.error, /禁止盲目重试/);
});

test("写入后轮询确认：成功与时序超时未确认", async () => {
  let clock = 0;
  const sleep = async (ms) => {
    clock += ms;
  };
  let reads = 0;
  const confirmed = await pollForContent({
    readPage: async () => {
      reads += 1;
      return { content: reads >= 3 ? "包含 标记" : "旧内容" };
    },
    pageId: "p1",
    marker: "标记",
    pollIntervalMs: 4000,
    maxWaitMs: 16000,
    sleep,
    now: () => clock,
  });
  assert.equal(confirmed.state, "confirmed");
  assert.equal(confirmed.elapsedMs, 8000);

  clock = 0;
  const timeout = await pollForContent({
    readPage: async () => ({ content: "始终没有" }),
    pageId: "p1",
    marker: "标记",
    pollIntervalMs: 4000,
    maxWaitMs: 16000,
    sleep,
    now: () => clock,
  });
  assert.equal(timeout.state, "result_unknown");
  assert.match(timeout.error, /结果未确认/);
});

class FakeMarkdownClient {
  constructor() {
    this.pages = new Map();
    this.uploads = [];
    this.failUpdate = false;
    this.deleted = [];
  }
  async createEmptyPage({ spaceId, title }) {
    const id = `page${this.pages.size + 1}`;
    this.pages.set(id, { id, spaceId, title, content: "" });
    return { id };
  }
  async uploadImage({ filename, data, pageId }) {
    this.uploads.push({ filename, pageId });
    return { id: `att${this.uploads.length}`, fileName: filename };
  }
  async updatePageMarkdown(pageId, markdown) {
    if (this.failUpdate) throw new Error("docs upload failed");
    this.pages.get(pageId).content = markdown;
    return { ok: true };
  }
  async appendPageMarkdown(pageId, markdown) {
    this.pages.get(pageId).content += "\n" + markdown;
    return { ok: true };
  }
  async deletePage(pageId) {
    this.deleted.push(pageId);
    this.pages.delete(pageId);
  }
}

test("Markdown 写入：复杂结构服务器解析、图片编号补齐与失败删空页", async () => {
  const client = new FakeMarkdownClient();
  const writer = new MarkdownWriter(client);
  const markdown = "| a | b |\n\n> [!NOTE] 提示\n\n![图](local.png)\n\n$$x^2$$";
  const result = await writer.createPageWithMarkdown({
    spaceId: "s1",
    title: "复杂页面",
    markdown,
    images: { "local.png": { filename: "local.png", contentBase64: Buffer.from("img").toString("base64") } },
  });
  assert.equal(client.uploads.length, 1);
  assert.equal(client.uploads[0].pageId, result.page.id);
  assert.ok(result.markdown.includes("/api/files/att1/local.png"));
  assert.ok(client.pages.get(result.page.id).content.includes("| a | b |"));

  client.failUpdate = true;
  await assert.rejects(
    () => writer.createPageWithMarkdown({ spaceId: "s1", title: "失败页", markdown: "正文" }),
    /docs upload failed/
  );
  assert.equal(client.deleted.length, 1);
  assert.equal(client.pages.size, 1);

  await assert.rejects(
    () => writer.appendMarkdown("page2", "![缺图](missing.png)"),
    /缺少附件编号/
  );
});

test("组合格式拆小批量写入", () => {
  const md = Array.from({ length: 7 }, (_, i) => `**粗体** \`code_${i}\``).join("\n\n");
  const batches = splitComplexMarkdownBatches(md, 3);
  assert.equal(batches.length, 3);
  assert.equal(batches[0].split("\n\n").length, 3);
  assert.equal(batches[2], "**粗体** `code_6`");
});

test("编辑代理写入超时返回 504 结果未确认并记录审计", async () => {
  const ctx = await startServer({
    writer: { createPageWithMarkdown: () => new Promise(() => {}) },
    upstreamTimeoutMs: 150,
    totalDeadlineMs: 20,
  });
  try {
    const headers = { "x-internal-token": "secret", "x-user-id": "admin1", "x-user-role": "admin" };
    const response = await request(ctx.port, "POST", "/markdown/new", {
      headers,
      body: { spaceId: "s1", title: "超时页", markdown: "正文" },
    });
    assert.equal(response.status, 504);
    assert.equal(response.body.state, "result_unknown");
    assert.match(response.body.error, /禁止盲目重试/);
    assert.equal(ctx.audit.entries.at(-1).action, "markdown.new");
    assert.equal(ctx.audit.entries.at(-1).result, "result_unknown");
  } finally {
    ctx.server.close();
  }
});
