import test from "node:test";
import assert from "node:assert/strict";

import {
  appendBlocks,
  batchEdit,
  countBlockTypes,
  createDoc,
  execute,
  findNode,
  listPaths,
  parsePath,
  patchAttachmentPaths,
  readBlockTree,
  rewriteByPath,
  rewriteSection,
  splitIntoBatches,
} from "../src/block-engine.mjs";

function sampleDoc() {
  return createDoc([
    { id: "a", type: "heading", attrs: { level: 1 }, text: "标题" },
    { id: "b", type: "paragraph", attrs: {}, text: "第一段 原文内容" },
    {
      id: "c",
      type: "paragraph",
      attrs: { bold: true },
      text: "第二段",
      children: [{ id: "c1", type: "paragraph", attrs: {}, text: "子块" }],
    },
  ]);
}

test("1. parsePath 解析点分路径并拒绝非法输入", () => {
  assert.deepEqual(parsePath("0.1.2"), [0, 1, 2]);
  assert.deepEqual(parsePath(""), []);
  assert.throws(() => parsePath("-1"), /非法路径/);
});

test("2. findNode 定位节点与不存在路径", () => {
  const doc = sampleDoc();
  assert.equal(findNode(doc, "1").node.id, "b");
  assert.equal(findNode(doc, "2.0").node.id, "c1");
  assert.match(findNode(doc, "9").error, /路径不存在/);
});

test("3. readBlockTree 返回路径、类型、属性与预览", () => {
  const blocks = readBlockTree(sampleDoc(), 3);
  const first = blocks.find((b) => b.path === "0");
  assert.equal(first.type, "heading");
  assert.deepEqual(first.attrs, { level: 1 });
  assert.equal(first.preview, "标题");
  assert.ok(blocks.find((b) => b.path === "2.0"));
});

test("4. replace 仅替换目标块内容并保留标识与其他块", () => {
  const doc = sampleDoc();
  const result = execute(doc, {
    type: "replace",
    path: "1",
    block: { type: "paragraph", text: "已替换" },
  });
  assert.equal(result.state, "applied");
  assert.equal(result.doc.children[1].id, "b");
  assert.equal(result.doc.children[1].text, "已替换");
  assert.equal(result.doc.children[0].text, "标题");
  assert.equal(result.doc.children[2].children[0].id, "c1");
});

test("5. replace 未提供 children 时保留原有子块", () => {
  const result = execute(sampleDoc(), {
    type: "replace",
    path: "2",
    block: { type: "paragraph", text: "新文字" },
  });
  assert.equal(result.doc.children[2].children[0].text, "子块");
  assert.equal(result.doc.children[2].attrs.bold, true);
});

test("6. insertBefore 在目标前插入且不改变其他块", () => {
  const doc = sampleDoc();
  const result = execute(doc, {
    type: "insertBefore",
    path: "1",
    block: { id: "x", type: "paragraph", text: "前插" },
  });
  assert.equal(result.state, "applied");
  assert.deepEqual(result.doc.children.map((b) => b.id), ["a", "x", "b", "c"]);
  assert.equal(doc.children.length, 3);
});

test("7. insertAfter 在目标后插入", () => {
  const result = execute(sampleDoc(), {
    type: "insertAfter",
    path: "1",
    block: { id: "x", type: "codeBlock", text: "code" },
  });
  assert.deepEqual(result.doc.children.map((b) => b.id), ["a", "b", "x", "c"]);
  assert.equal(result.doc.children[2].type, "codeBlock");
});

test("8. 插入重复块标识被拒绝且文档不变", () => {
  const doc = sampleDoc();
  const result = execute(doc, {
    type: "insertAfter",
    path: "0",
    block: { id: "b", type: "paragraph", text: "dup" },
  });
  assert.equal(result.state, "not_applied");
  assert.match(result.error, /标识重复/);
  assert.equal(result.doc.children.length, 3);
});

test("9. delete 删除目标块且兄弟块内容与标识保持不变", () => {
  const result = execute(sampleDoc(), { type: "delete", path: "1" });
  assert.deepEqual(result.doc.children.map((b) => b.id), ["a", "c"]);
  assert.equal(result.doc.children[1].children[0].text, "子块");
});

test("10. 不能删除根节点或使用非法路径", () => {
  const doc = sampleDoc();
  assert.equal(execute(doc, { type: "delete", path: "" }).state, "not_applied");
  assert.equal(execute(doc, { type: "delete", path: "5" }).state, "not_applied");
});

test("11. setAttrs 默认合并属性且只修改目标", () => {
  const result = execute(sampleDoc(), {
    type: "setAttrs",
    path: "2",
    attrs: { color: "red" },
  });
  assert.deepEqual(result.doc.children[2].attrs, { bold: true, color: "red" });
  assert.equal(result.doc.children[1].attrs.bold, undefined);
});

test("12. setAttrs 指定覆盖时替换属性对象", () => {
  const result = execute(sampleDoc(), {
    type: "setAttrs",
    path: "2",
    attrs: { italic: true },
    merge: false,
  });
  assert.deepEqual(result.doc.children[2].attrs, { italic: true });
});

test("13. append 在文档末尾追加多个块", () => {
  const result = appendBlocks(sampleDoc(), [
    { type: "paragraph", text: "追加一" },
    { type: "paragraph", text: "追加二" },
  ]);
  assert.equal(result.state, "applied");
  assert.equal(result.doc.children.length, 5);
  assert.equal(result.doc.children[4].text, "追加二");
});

test("14. append 可指定父路径追加为子块", () => {
  const result = execute(sampleDoc(), {
    type: "append",
    parentPath: "2",
    blocks: [{ id: "c2", type: "paragraph", text: "新子块" }],
  });
  assert.equal(result.doc.children[2].children.at(-1).id, "c2");
});

test("15. append 空块列表返回未生效", () => {
  const result = execute(sampleDoc(), { type: "append", blocks: [] });
  assert.equal(result.state, "not_applied");
});

test("16. move 在同级移动保持块标识与内容", () => {
  const result = execute(sampleDoc(), {
    type: "move",
    fromPath: "0",
    toParentPath: "",
    index: 1,
  });
  assert.equal(result.state, "applied");
  assert.deepEqual(result.doc.children.map((b) => b.id), ["b", "a", "c"]);
  assert.equal(result.doc.children[1].text, "标题");
});

test("17. move 拒绝移动到自身子节点", () => {
  const result = execute(sampleDoc(), {
    type: "move",
    fromPath: "2",
    toParentPath: "2.0",
  });
  assert.equal(result.state, "not_applied");
  assert.match(result.error, /自身子节点/);
});

test("18. move 拒绝越界目标序号", () => {
  const result = execute(sampleDoc(), {
    type: "move",
    fromPath: "0",
    toParentPath: "",
    index: 99,
  });
  assert.equal(result.state, "not_applied");
  assert.match(result.error, /越界/);
});

test("19. batchEdit 任一步预检失败时整体不生效", () => {
  const doc = sampleDoc();
  const result = batchEdit(doc, [
    { type: "setAttrs", path: "0", attrs: { level: 2 } },
    { type: "delete", path: "99" },
  ]);
  assert.equal(result.state, "not_applied");
  assert.equal(doc.children[0].attrs.level, 1);
  assert.equal(result.doc.children[0].attrs.level, 1);
});

test("20. batchEdit 全部合法时按顺序应用", () => {
  const result = batchEdit(sampleDoc(), [
    { type: "setAttrs", path: "0", attrs: { level: 2 } },
    { type: "delete", path: "1" },
    { type: "append", blocks: [{ id: "z", type: "paragraph", text: "尾块" }] },
  ]);
  assert.equal(result.state, "applied");
  assert.deepEqual(result.doc.children.map((b) => b.id), ["a", "c", "z"]);
  assert.equal(result.doc.children[0].attrs.level, 2);
});

test("21. rewriteSection 唯一命中原位替换，多命中与未命中拒绝", () => {
  const unique = rewriteSection(sampleDoc(), "原文内容", "新内容");
  assert.equal(unique.state, "applied");
  assert.equal(unique.path, "1");
  assert.match(unique.doc.children[1].text, /新内容/);

  const doc = sampleDoc();
  doc.children.push({ id: "d", type: "paragraph", attrs: {}, text: "重复文本" });
  doc.children.push({ id: "e", type: "paragraph", attrs: {}, text: "重复文本" });
  const multi = rewriteSection(doc, "重复文本", "X");
  assert.equal(multi.state, "not_applied");
  assert.equal(multi.candidates.length, 2);
  assert.equal(doc.children.at(-1).text, "重复文本");

  const missing = rewriteSection(doc, "不存在", "X");
  assert.equal(missing.state, "not_applied");
});

test("22. rewriteByPath 非法路径返回候选路径且不修改文档", () => {
  const doc = sampleDoc();
  const result = rewriteByPath(doc, "9.9", "原文", "新文");
  assert.equal(result.state, "not_applied");
  assert.ok(result.candidates.includes("1"));
  assert.match(doc.children[1].text, /原文/);
});

test("23. patchAttachmentPaths 补齐接口前缀与图表后缀", () => {
  const doc = createDoc([
    { id: "img", type: "image", attrs: { src: "abc" }, text: "" },
    {
      id: "d",
      type: "drawio",
      attrs: { attachmentId: "abc", src: "123e4567-e89b-12d3-a456-426614174000" },
      text: "",
    },
    { id: "ok", type: "image", attrs: { src: "/api/files/xyz" }, text: "" },
  ]);
  const result = patchAttachmentPaths(doc);
  assert.equal(result.patched, 2);
  assert.equal(result.doc.children[0].attrs.src, "/api/files/abc");
  assert.match(result.doc.children[1].attrs.src, /^\/api\/files\/.+\.svg$/);
  assert.equal(result.doc.children[2].attrs.src, "/api/files/xyz");
});

test("24. 块类型递归计数与批量拆分", () => {
  const counts = countBlockTypes(sampleDoc());
  assert.equal(counts.heading, 1);
  assert.equal(counts.paragraph, 3);
  assert.deepEqual(splitIntoBatches([1, 2, 3, 4, 5], 2), [[1, 2], [3, 4], [5]]);
  assert.deepEqual(listPaths(sampleDoc()), ["0", "1", "2", "2.0"]);
});
