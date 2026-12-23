import { appendFileSync } from "node:fs";

export class AuditLog {
  constructor(filePath = "") {
    this.filePath = filePath;
    this.entries = [];
  }

  record({ operator, action, pageId, result, state, error = null }) {
    const entry = {
      operator: operator || "unknown",
      action,
      pageId: pageId || "",
      timestamp: new Date().toISOString(),
      result,
      state,
      error,
    };
    this.entries.push(entry);
    if (this.filePath) {
      try {
        appendFileSync(this.filePath, JSON.stringify(entry) + "\n");
      } catch {
        // auditing persistence must not break write response
      }
    }
    return entry;
  }

  list(pageId = "") {
    return pageId ? this.entries.filter((e) => e.pageId === pageId) : [...this.entries];
  }
}
