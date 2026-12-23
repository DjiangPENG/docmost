let idCounter = 0;

export function nextBlockId(prefix = "blk") {
  idCounter += 1;
  return `${prefix}_${Date.now().toString(36)}_${idCounter}`;
}

export function cloneDoc(doc) {
  return structuredClone(doc);
}

export function parsePath(path) {
  if (path === "" || path === null || path === undefined) return [];
  if (Array.isArray(path)) return path.map(Number);
  return String(path)
    .split(".")
    .filter((part) => part.length > 0)
    .map((part) => {
      const value = Number(part);
      if (!Number.isInteger(value) || value < 0) {
        throw new Error(`非法路径: ${path}`);
      }
      return value;
    });
}

export function findNode(root, path) {
  let indexes;
  try {
    indexes = parsePath(path);
  } catch (error) {
    return { error: error.message };
  }
  let parent = null;
  let node = root;
  let parentPath = [];
  for (let depth = 0; depth < indexes.length; depth += 1) {
    const index = indexes[depth];
    if (!node.children || index >= node.children.length) {
      return { error: `路径不存在: ${path ?? ""}` };
    }
    parent = node;
    parentPath = indexes.slice(0, depth);
    node = node.children[index];
  }
  return {
    node,
    parent,
    index: indexes.length ? indexes[indexes.length - 1] : -1,
    parentPath,
    indexes,
  };
}

export function listPaths(root) {
  const result = [];
  function walk(node, path) {
    if (path.length) result.push(path.join("."));
    for (let i = 0; i < (node.children?.length ?? 0); i += 1) {
      walk(node.children[i], [...path, i]);
    }
  }
  walk(root, []);
  return result;
}

export function readBlockTree(root, previewLength = 40) {
  const items = [];
  function walk(node, path) {
    if (path.length) {
      const text = node.text ?? "";
      items.push({
        path: path.join("."),
        id: node.id,
        type: node.type,
        attrs: node.attrs ?? {},
        preview: text.length > previewLength ? `${text.slice(0, previewLength)}…` : text,
        childrenCount: node.children?.length ?? 0,
      });
    }
    for (let i = 0; i < (node.children?.length ?? 0); i += 1) {
      walk(node.children[i], [...path, i]);
    }
  }
  walk(root, []);
  return items;
}

function collectIds(node, out = new Set()) {
  if (node.id) out.add(node.id);
  for (const child of node.children ?? []) collectIds(child, out);
  return out;
}

function isDescendantPath(path, ancestorPath) {
  const child = parsePath(path);
  const ancestor = parsePath(ancestorPath);
  if (child.length <= ancestor.length) return false;
  return ancestor.every((value, index) => child[index] === value);
}

function makeBlock(block, existingIds) {
  if (!block || typeof block !== "object") {
    throw new Error("块定义必须是对象");
  }
  if (!block.type) throw new Error("块缺少 type");
  const id = block.id || nextBlockId();
  if (existingIds.has(id)) throw new Error(`块标识重复: ${id}`);
  return {
    id,
    type: block.type,
    attrs: { ...(block.attrs ?? {}) },
    text: block.text ?? "",
    ...(block.children ? { children: structuredClone(block.children) } : {}),
  };
}

function preflightOp(root, op) {
  if (!op || typeof op !== "object") return "操作必须是对象";
  const { type } = op;
  const target = op.path !== undefined ? findNode(root, op.path) : null;
  if (op.path !== undefined && target?.error) return target.error;
  if (["replace", "delete", "setAttrs", "insertBefore", "insertAfter"].includes(type)) {
    if (!target || !target.node || target.parent === null) {
      return "根节点不支持该操作";
    }
    if (type !== "delete" && op.path === "") return "根节点不支持该操作";
  }
  switch (type) {
    case "replace":
      if (!op.block?.type) return "replace 需要 block.type";
      return null;
    case "insertBefore":
    case "insertAfter":
      if (!op.block?.type) return `${type} 需要 block.type`;
      return null;
    case "delete":
      return op.path === "" ? "不能删除根节点" : null;
    case "setAttrs":
      if (!op.attrs || typeof op.attrs !== "object") return "setAttrs 需要 attrs 对象";
      return null;
    case "append": {
      const blocks = op.blocks ?? (op.block ? [op.block] : []);
      if (!Array.isArray(blocks) || blocks.length === 0) return "append 需要至少一个块";
      const parent = op.parentPath !== undefined ? findNode(root, op.parentPath) : null;
      if (op.parentPath !== undefined && parent?.error) return parent.error;
      if (blocks.some((b) => !b?.type)) return "append 块缺少 type";
      return null;
    }
    case "move": {
      if (op.fromPath === undefined && op.path === undefined) return "move 需要 fromPath";
      const fromPath = op.fromPath ?? op.path;
      const from = findNode(root, fromPath);
      if (from.error) return from.error;
      if (fromPath === "") return "不能移动根节点";
      const destParentPath = op.toParentPath ?? "";
      const destParent = findNode(root, destParentPath);
      if (destParent.error) return destParent.error;
      if (isDescendantPath(destParentPath, fromPath)) return "不能移动到自身子节点";
      if (isDescendantPath(op.toParentPath ?? "", fromPath)) return "不能移动到自身子节点";
      return null;
    }
    default:
      return `未知操作: ${type}`;
  }
}

function applyUnsafe(root, op) {
  const target = op.path !== undefined ? findNode(root, op.path) : null;
  const existingIds = collectIds(root);
  switch (op.type) {
    case "replace": {
      target.parent.children[target.index] = {
        ...target.node,
        id: target.node.id,
        type: op.block.type,
        attrs: { ...(op.block.attrs ?? target.node.attrs ?? {}) },
        text: op.block.text !== undefined ? op.block.text : target.node.text,
        ...(op.block.children !== undefined
          ? { children: structuredClone(op.block.children) }
          : target.node.children
            ? { children: target.node.children }
            : {}),
      };
      return root;
    }
    case "insertBefore": {
      const block = makeBlock(op.block, existingIds);
      target.parent.children.splice(target.index, 0, block);
      return root;
    }
    case "insertAfter": {
      const block = makeBlock(op.block, existingIds);
      target.parent.children.splice(target.index + 1, 0, block);
      return root;
    }
    case "delete": {
      target.parent.children.splice(target.index, 1);
      return root;
    }
    case "setAttrs": {
      if (op.merge === false) {
        target.node.attrs = { ...op.attrs };
      } else {
        target.node.attrs = { ...(target.node.attrs ?? {}), ...op.attrs };
      }
      return root;
    }
    case "append": {
      const parent = op.parentPath !== undefined ? findNode(root, op.parentPath) : { node: root };
      if (!parent.node.children) parent.node.children = [];
      const blocks = op.blocks ?? [op.block];
      for (const block of blocks) {
        parent.node.children.push(makeBlock(block, existingIds));
        existingIds.add(parent.node.children.at(-1).id);
      }
      return root;
    }
    case "move": {
      const from = findNode(root, op.fromPath ?? op.path);
      const destParentPath = op.toParentPath ?? "";
      const destParent = findNode(root, destParentPath);
      const [node] = from.parent.children.splice(from.index, 1);
      if (!destParent.node.children) destParent.node.children = [];
      const insertAt = op.index === undefined ? destParent.node.children.length : op.index;
      if (!Number.isInteger(insertAt) || insertAt < 0 || insertAt > destParent.node.children.length) {
        throw new Error("移动目标序号越界");
      }
      destParent.node.children.splice(insertAt, 0, node);
      return root;
    }
    default:
      throw new Error(`未知操作: ${op.type}`);
  }
}

function preflightMoveIndex(root, op) {
  if (op.type !== "move" || op.index === undefined) return null;
  const destParentPath = op.toParentPath ?? "";
  const destParent = findNode(root, destParentPath);
  if (destParent.error) return destParent.error;
  const fromPath = op.fromPath ?? op.path;
  const sameParent = parsePath(fromPath).join(".") === parsePath(destParentPath).join(".");
  const length = (destParent.node.children?.length ?? 0) - (sameParent ? 1 : 0);
  if (!Number.isInteger(op.index) || op.index < 0 || op.index > length) {
    return `移动目标序号越界，合法范围 0..${length}`;
  }
  return null;
}

export function execute(doc, op) {
  const error = preflightOp(doc, op) ?? preflightMoveIndex(doc, op);
  if (error) {
    return { state: "not_applied", error, doc };
  }
  const next = cloneDoc(doc);
  try {
    applyUnsafe(next, op);
    return { state: "applied", doc: next };
  } catch (err) {
    return { state: "not_applied", error: err.message, doc };
  }
}

export function batchEdit(doc, ops) {
  if (!Array.isArray(ops) || ops.length === 0) {
    return { state: "not_applied", error: "批量操作不能为空", doc };
  }
  let working = cloneDoc(doc);
  for (let i = 0; i < ops.length; i += 1) {
    const result = execute(working, ops[i]);
    if (result.state !== "applied") {
      return {
        state: "not_applied",
        error: `第 ${i + 1} 个操作预检失败: ${result.error}`,
        doc,
      };
    }
    working = result.doc;
  }
  return { state: "applied", doc: working };
}

export function appendBlocks(doc, blocks) {
  return execute(doc, { type: "append", blocks });
}

export function findTextMatches(doc, oldText, previewLength = 40) {
  if (!oldText) return [];
  const matches = [];
  const entries = readBlockTree(doc, previewLength);
  function walk(node, path) {
    if (path.length && typeof node.text === "string" && node.text.includes(oldText)) {
      matches.push({
        path: path.join("."),
        id: node.id,
        type: node.type,
        preview: node.text.length > previewLength ? `${node.text.slice(0, previewLength)}…` : node.text,
        text: node.text,
      });
    }
    for (let i = 0; i < (node.children?.length ?? 0); i += 1) {
      walk(node.children[i], [...path, i]);
    }
  }
  walk(doc, []);
  return matches.length ? matches : entries.filter(() => false);
}

export function rewriteSection(doc, oldText, newText) {
  if (!oldText) return { state: "not_applied", error: "原文不能为空", doc };
  const matches = findTextMatches(doc, oldText);
  if (matches.length === 0) {
    return { state: "not_applied", error: "未找到匹配原文，文档未修改", doc };
  }
  if (matches.length > 1) {
    return {
      state: "not_applied",
      error: `原文命中 ${matches.length} 个块，无法唯一定位`,
      candidates: matches.map(({ path, preview }) => ({ path, preview })),
      doc,
    };
  }
  const match = matches[0];
  const next = cloneDoc(doc);
  const node = findNode(next, match.path).node;
  node.text = node.text.replace(oldText, newText);
  return { state: "applied", doc: next, path: match.path, blockId: node.id };
}

export function rewriteByPath(doc, path, oldText, newText) {
  const target = findNode(doc, path);
  if (target.error) {
    return {
      state: "not_applied",
      error: `${target.error}；候选路径: ${listPaths(doc).join(", ")}`,
      candidates: listPaths(doc),
      doc,
    };
  }
  if (path === "") {
    return { state: "not_applied", error: "不能改写根节点", candidates: listPaths(doc), doc };
  }
  const node = target.node;
  if (!node.text || !node.text.includes(oldText)) {
    return {
      state: "not_applied",
      error: "目标块未包含指定原文",
      candidates: listPaths(doc),
      doc,
    };
  }
  const next = cloneDoc(doc);
  const nextNode = findNode(next, path).node;
  nextNode.text = nextNode.text.replace(oldText, newText);
  return { state: "applied", doc: next, path: parsePath(path).join("."), blockId: node.id };
}

export function countBlockTypes(doc) {
  const counts = {};
  function walk(node) {
    if (node.type && node.type !== "doc") {
      counts[node.type] = (counts[node.type] ?? 0) + 1;
    }
    for (const child of node.children ?? []) walk(child);
  }
  walk(doc);
  return counts;
}

export function patchAttachmentPaths(doc) {
  const next = cloneDoc(doc);
  let patched = 0;
  function walk(node) {
    const attrs = node.attrs ?? {};
    if (attrs.src && typeof attrs.src === "string" && !attrs.src.startsWith("http")) {
      const raw = attrs.src.replace(/^\/+/, "");
      if (node.type === "drawio" || attrs.attachmentId) {
        if (!raw.startsWith("/api/") && !attrs.src.startsWith("/api/")) {
          const bare = raw.replace(/^api\/files\//, "");
          attrs.src = `/api/files/${bare}${bare.endsWith(".svg") ? "" : ".svg"}`;
          node.attrs = attrs;
          patched += 1;
        } else if (attrs.src.startsWith("/api/files/") && !attrs.src.endsWith(".svg")) {
          attrs.src = `${attrs.src}.svg`;
          node.attrs = attrs;
          patched += 1;
        }
      } else if (!attrs.src.startsWith("/api/") && !attrs.src.startsWith("/files/")) {
        attrs.src = `/api/files/${raw}`;
        node.attrs = attrs;
        patched += 1;
      }
    }
    for (const child of node.children ?? []) walk(child);
  }
  walk(next);
  return { doc: next, patched };
}

export function createDoc(blocks = []) {
  const ids = new Set();
  const root = { id: "root", type: "doc", attrs: {}, text: "", children: [] };
  for (const block of blocks) {
    root.children.push(makeBlock(block, ids));
    ids.add(root.children.at(-1).id);
  }
  return root;
}

export function splitIntoBatches(blocks, size = 3) {
  const batches = [];
  for (let i = 0; i < blocks.length; i += size) {
    batches.push(blocks.slice(i, i + size));
  }
  return batches;
}
