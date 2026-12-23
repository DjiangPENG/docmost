import * as Y from "yjs";
import { createDoc, execute, readBlockTree } from "./block-engine.mjs";

export class CollabHub {
  constructor() {
    this.rooms = new Map();
  }

  getRoom(pageId) {
    let room = this.rooms.get(pageId);
    if (!room) {
      const ydoc = new Y.Doc();
      const blocks = ydoc.getArray("blocks");
      room = { ydoc, blocks, listeners: new Set() };
      ydoc.on("update", (update) => {
        for (const listener of room.listeners) {
          try {
            listener(update);
          } catch {
            // listener failures must not break collaborators
          }
        }
      });
      this.rooms.set(pageId, room);
    }
    return room;
  }

  loadDoc(pageId) {
    const room = this.getRoom(pageId);
    return createDoc(room.blocks.toArray());
  }

  replaceDoc(pageId, doc) {
    const room = this.getRoom(pageId);
    const next = structuredClone(doc.children ?? []);
    room.ydoc.transact(() => {
      const length = room.blocks.length;
      if (length > 0) room.blocks.delete(0, length);
      if (next.length > 0) room.blocks.insert(0, next);
    });
  }

  applyOp(pageId, op) {
    const current = this.loadDoc(pageId);
    const result = execute(current, op);
    if (result.state !== "applied") {
      return { ...result, doc: current };
    }
    if (op.type === "append" && op.parentPath === undefined) {
      const newBlocks = structuredClone(result.doc.children.slice(current.children.length));
      const room = this.getRoom(pageId);
      if (newBlocks.length > 0) {
        room.ydoc.transact(() => room.blocks.push(newBlocks));
      }
      return { ...result, doc: this.loadDoc(pageId) };
    }
    this.replaceDoc(pageId, result.doc);
    return { ...result, doc: this.loadDoc(pageId) };
  }

  applyMutation(pageId, mutator) {
    const current = this.loadDoc(pageId);
    const result = mutator(current);
    if (result.state === "applied") {
      this.replaceDoc(pageId, result.doc);
      return { ...result, doc: this.loadDoc(pageId) };
    }
    return result;
  }

  readTree(pageId) {
    return readBlockTree(this.loadDoc(pageId));
  }

  subscribe(pageId, listener) {
    const room = this.getRoom(pageId);
    room.listeners.add(listener);
    return () => room.listeners.delete(listener);
  }

  snapshot(pageId) {
    return Y.encodeStateAsUpdate(this.getRoom(pageId).ydoc);
  }
}

export function createYjsClient(pageId, hub) {
  const ydoc = new Y.Doc();
  const blocks = ydoc.getArray("blocks");
  Y.applyUpdate(ydoc, hub.snapshot(pageId));
  const unsubscribe = hub.subscribe(pageId, (update) => {
    Y.applyUpdate(ydoc, update);
  });
  return {
    ydoc,
    getDoc: () => createDoc(blocks.toArray()),
    setDoc: (doc) => {
      ydoc.transact(() => {
        const length = blocks.length;
        if (length > 0) blocks.delete(0, length);
        if ((doc.children ?? []).length > 0) blocks.insert(0, structuredClone(doc.children));
      });
    },
    close: unsubscribe,
  };
}
