import { describe, expect, it } from "vitest";
import { renderAssistantMarkdown } from "./ai-markdown";

describe("renderAssistantMarkdown", () => {
  it("renders markdown links and keeps internal doc links in-app", () => {
    const html = renderAssistantMarkdown(
      "参考 [页面标题 › 小节](/s/docs/p/abc123#section)。",
    );
    expect(html).toContain('href="/s/docs/p/abc123#section"');
    expect(html).not.toContain("target=");
  });

  it("adds safe attributes to external links", () => {
    const html = renderAssistantMarkdown("[官网](https://example.com/page)");
    expect(html).toContain('target="_blank"');
    expect(html).toContain('rel="noopener noreferrer"');
  });

  it("strips scripts, event handlers and javascript urls", () => {
    const html = renderAssistantMarkdown(
      '<script>alert(1)</script><img src="x" onerror="alert(2)"><a href="javascript:alert(3)">bad</a>',
    );
    expect(html).not.toContain("<script");
    expect(html).not.toContain("onerror");
    expect(html).not.toContain("javascript:");
  });
});
