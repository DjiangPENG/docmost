import DOMPurify from "dompurify";
import { markdownToHtml } from "@docmost/editor-ext";

const DOC_PATH_RE = /\/(?:s|share)\/[^/?#]+\/p\/[^/?#]+(?:#[^\s]*)?/;
const INTERNAL_PREFIXES = ["/s/", "/share/", "/p/"];

function isInternalDocPath(href: string): boolean {
  if (!href || href.startsWith("//")) return false;
  return INTERNAL_PREFIXES.some((prefix) => href.startsWith(prefix));
}

const sanitizer = DOMPurify();
sanitizer.addHook("afterSanitizeAttributes", (node) => {
  if (node.tagName !== "A") return;
  const href = node.getAttribute("href") || "";

  const docMatch = href.match(DOC_PATH_RE);
  if (docMatch) {
    node.setAttribute("href", docMatch[0]);
    node.removeAttribute("target");
    node.removeAttribute("rel");
    return;
  }

  if (isInternalDocPath(href)) {
    node.removeAttribute("target");
    node.removeAttribute("rel");
    return;
  }

  if (href.startsWith("http://") || href.startsWith("https://")) {
    node.setAttribute("target", "_blank");
    node.setAttribute("rel", "noopener noreferrer");
  }
});

export function renderAssistantMarkdown(markdown: string): string {
  if (!markdown) return "";
  const raw = markdownToHtml(markdown);
  if (typeof raw !== "string") return "";
  return sanitizer.sanitize(raw, { ADD_ATTR: ["target", "rel"] });
}

export function markdownToPlainText(markdown: string): string {
  if (!markdown) return "";
  if (typeof document === "undefined") {
    return markdown.replace(/\[([^\]]+)\]\([^)]+\)/g, "$1").replace(/[`*_#>]/g, "");
  }
  const container = document.createElement("div");
  container.innerHTML = renderAssistantMarkdown(markdown);
  return container.textContent || "";
}

export function isInternalAssistantLink(href: string): boolean {
  if (!href) return false;
  return DOC_PATH_RE.test(href) || isInternalDocPath(href);
}
