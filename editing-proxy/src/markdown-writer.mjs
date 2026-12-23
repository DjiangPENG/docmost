import { splitIntoBatches } from "./block-engine.mjs";

export function extractImageSources(markdown) {
  const matches = [];
  const pattern = /!\[([^\]]*)\]\(([^)]+)\)/g;
  let match;
  while ((match = pattern.exec(markdown)) !== null) {
    matches.push({ alt: match[1], src: match[2] });
  }
  return matches;
}

function escapeHtmlAttr(value) {
  return String(value ?? "")
    .replace(/&/g, "&amp;")
    .replace(/"/g, "&quot;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;");
}

function imageTag(alt, url, attachmentId) {
  if (!attachmentId) {
    return `![${alt}](${url})`;
  }
  return `<img src="${escapeHtmlAttr(url)}" data-attachment-id="${escapeHtmlAttr(attachmentId)}" alt="${escapeHtmlAttr(alt)}" />`;
}

function attachmentIdFromUrl(src) {
  const match = String(src).match(/^\/api\/files\/([0-9a-fA-F-]{36})(?:\/|$)/);
  return match ? match[1] : "";
}

export function rewriteImagePaths(markdown, sourceToAttachment) {
  return markdown.replace(/!\[([^\]]*)\]\(([^)]+)\)/g, (full, alt, src) => {
    const mapped = sourceToAttachment[src];
    if (mapped) {
      if (typeof mapped === "string") {
        return imageTag(alt, mapped, attachmentIdFromUrl(mapped));
      }
      return imageTag(alt, mapped.url, mapped.id || attachmentIdFromUrl(mapped.url));
    }
    if (src.startsWith("/api/files/")) {
      const attachmentId = attachmentIdFromUrl(src);
      return attachmentId ? imageTag(alt, src, attachmentId) : full;
    }
    if (src.startsWith("http://") || src.startsWith("https://")) {
      return full;
    }
    throw new Error(`图片 ${src} 缺少附件编号，请先上传并补充附件映射`);
  });
}

export function prepareImages(markdown, images = {}) {
  const mapping = {};
  const uploads = [];
  for (const image of extractImageSources(markdown)) {
    if (image.src.startsWith("/api/files/") || /^https?:\/\//.test(image.src)) continue;
    const payload = images[image.src];
    if (payload?.attachmentId) {
      const fileName = payload.filename || image.src.split("/").pop() || "image.png";
      mapping[image.src] = {
        id: payload.attachmentId,
        url: `/api/files/${payload.attachmentId}/${encodeURIComponent(fileName)}`,
      };
    } else if (payload?.filename && payload?.contentBase64) {
      uploads.push({ src: image.src, ...payload });
    } else if (payload?.id) {
      const fileName = payload.filename || image.src.split("/").pop() || "image.png";
      mapping[image.src] = {
        id: payload.id,
        url: `/api/files/${payload.id}/${encodeURIComponent(fileName)}`,
      };
    }
  }
  return { mapping, uploads };
}

export class MarkdownWriter {
  constructor(client) {
    this.client = client;
  }

  async _resolveImages(markdown, images = {}, pageId = "") {
    const { mapping, uploads } = prepareImages(markdown, images);
    for (const upload of uploads) {
      const buffer = Buffer.from(upload.contentBase64, "base64");
      const result = await this.client.uploadImage({
        filename: upload.filename,
        data: buffer,
        pageId,
      });
      const id = result?.id || result?.attachmentId;
      if (!id) {
        throw new Error(`图片 ${upload.filename} 上传未返回附件编号`);
      }
      mapping[upload.src] = {
        id,
        url: `/api/files/${id}/${encodeURIComponent(upload.filename)}`,
      };
    }
    return rewriteImagePaths(markdown, mapping);
  }

  async createPageWithMarkdown({ spaceId, title, markdown, images = {}, parentPageId = "" }) {
    const page = await this.client.createEmptyPage({
      spaceId,
      title,
      ...(parentPageId ? { parentPageId } : {}),
    });
    const pageId = page.id || page.pageId;
    if (!pageId) throw new Error("创建空页未返回页面编号");
    try {
      const resolved = await this._resolveImages(markdown, images, pageId);
      await this.client.updatePageMarkdown(pageId, resolved);
      return { page: { ...page, id: pageId }, markdown: resolved };
    } catch (error) {
      try {
        await this.client.deletePage(pageId);
      } catch {
        // best effort cleanup; surface original error
      }
      throw error;
    }
  }

  async appendMarkdown(pageId, markdown, images = {}) {
    const resolved = await this._resolveImages(markdown, images, pageId);
    return this.client.appendPageMarkdown(pageId, resolved);
  }
}

export function splitComplexMarkdownBatches(markdown, batchSize = 3) {
  const blocks = markdown
    .split(/\n{2,}/)
    .map((block) => block.trim())
    .filter(Boolean);
  return splitIntoBatches(blocks, batchSize).map((batch) => batch.join("\n\n"));
}
