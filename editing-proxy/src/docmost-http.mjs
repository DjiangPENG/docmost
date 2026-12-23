export class DocmostHttpClient {
  constructor({ baseUrl = "http://docmost:3000", email = "", password = "", sessionToken = "" } = {}) {
    this.baseUrl = baseUrl.replace(/\/+$/, "");
    this.email = email;
    this.password = password;
    this.sessionToken = sessionToken;
  }

  async ensureSession() {
    if (this.sessionToken) return this.sessionToken;
    if (!this.email || !this.password) {
      throw new Error("Docmost session token or admin credentials are required");
    }
    const response = await fetch(`${this.baseUrl}/api/auth/login`, {
      method: "POST",
      headers: { "content-type": "application/json", accept: "application/json" },
      body: JSON.stringify({ email: this.email, password: this.password }),
    });
    if (!response.ok) throw new Error(`Docmost login failed: HTTP ${response.status}`);
    const data = await response.json();
    const body = data.data ?? data;
    const cookieHeaders = response.headers.getSetCookie
      ? response.headers.getSetCookie()
      : [response.headers.get("set-cookie") || ""];
    const authCookie = cookieHeaders
      .map((header) => header.match(/authToken=([^;]+)/))
      .find(Boolean);
    this.sessionToken = body.token || (authCookie ? authCookie[1] : "");
    if (!this.sessionToken) throw new Error("Docmost login did not return authToken");
    return this.sessionToken;
  }

  async _headers() {
    const token = await this.ensureSession();
    return {
      accept: "application/json",
      "content-type": "application/json",
      authorization: `Bearer ${token}`,
      cookie: `authToken=${token}`,
    };
  }

  async _post(path, payload) {
    const response = await fetch(`${this.baseUrl}${path}`, {
      method: "POST",
      headers: await this._headers(),
      body: JSON.stringify(payload),
    });
    if (response.status === 401 || response.status === 403) {
      const error = new Error(`Docmost permission denied (HTTP ${response.status})`);
      error.status = response.status;
      throw error;
    }
    if (!response.ok) {
      const detail = await response.text().catch(() => "");
      throw new Error(`Docmost API error: HTTP ${response.status} ${detail.slice(0, 200)}`);
    }
    const data = await response.json();
    return data.data ?? data;
  }

  async createEmptyPage({ spaceId, title, parentPageId = "" }) {
    const payload = { spaceId, title, content: "" };
    if (parentPageId) payload.parentPageId = parentPageId;
    return this._post("/api/pages/create", payload);
  }

  async updatePageMarkdown(pageId, markdown) {
    return this._post("/api/pages/update", {
      pageId,
      content: markdown,
      format: "markdown",
      operation: "replace",
    });
  }

  async appendPageMarkdown(pageId, markdown) {
    // Server-side Markdown parser appends to the existing page content.
    return this._post("/api/pages/update", {
      pageId,
      content: markdown,
      format: "markdown",
      operation: "append",
    });
  }

  async deletePage(pageId) {
    return this._post("/api/pages/delete", { pageId });
  }

  async uploadImage({ filename, data, pageId = "" }) {
    const token = await this.ensureSession();
    const form = new FormData();
    if (pageId) form.append("pageId", pageId);
    form.append("file", new Blob([data]), filename);
    const response = await fetch(`${this.baseUrl}/api/files/upload`, {
      method: "POST",
      headers: {
        accept: "application/json",
        authorization: `Bearer ${token}`,
        cookie: `authToken=${token}`,
      },
      body: form,
    });
    if (!response.ok) throw new Error(`Docmost upload failed: HTTP ${response.status}`);
    const dataJson = await response.json();
    return dataJson.data ?? dataJson;
  }

  async readPage(pageId, format = "markdown") {
    const response = await fetch(`${this.baseUrl}/api/pages/info`, {
      method: "POST",
      headers: await this._headers(),
      body: JSON.stringify({ pageId, ...(format ? { format } : {}) }),
    });
    if (!response.ok) throw new Error(`Docmost page info failed: HTTP ${response.status}`);
    const data = await response.json();
    return data.data ?? data;
  }
}
