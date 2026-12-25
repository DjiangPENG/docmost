from dataclasses import dataclass, field

from ..rag.models import SearchHit

NO_RESULT_REPLY = "未在团队文档中找到与该问题相关的资料，无法基于知识库回答。"
INSUFFICIENT_REPLY = "检索到的资料不足以回答这个问题，请补充更多背景或指定具体文档。"

SYSTEM_PROMPT = (
    "你是 Docmost 团队文档平台的 AI 助教。先检索团队文档再回答，"
    "优先依据检索结果生成答案；回答长度控制在 300 到 500 字之间。"
    "引用文档时必须给出小节书签路径与可跳转页面链接，格式如 "
    "[页面标题 › 小节路径](链接)。检索结果为空时直接说明未找到相关资料；"
    "资料不足时明确说明资料不足，不要编造无依据的结论。"
    "如果提供了当前页面上下文，可结合当前页面内容回答。"
)

WIKI_MODE_PROMPTS = {
    "prefer": (
        "\n本次上下文包含 Wiki 整理内容与原始文档片段：优先参考 Wiki 整理内容，"
        "引用时明确区分 Wiki 页面与原始文档来源，原始文档片段需给出原文依据。"
    ),
    "fallback": (
        "\n本次上下文可能来自 Wiki 整理内容或原始文档片段：引用时明确区分来源类型，"
        "若使用原始文档片段需给出原文依据。"
    ),
    "wiki_only": (
        "\n当前为 wiki_only 实验对照模式：仅提供 Wiki 整理内容，"
        "请仅依据这些 Wiki 内容回答并标明来源，不要引用未提供的原始文档。"
    ),
}


def system_prompt_for_mode(query_mode: str = "off") -> str:
    if not query_mode or query_mode == "off":
        return SYSTEM_PROMPT
    note = WIKI_MODE_PROMPTS.get(query_mode, "")
    if not note:
        return SYSTEM_PROMPT
    return SYSTEM_PROMPT + note


@dataclass
class AnswerResult:
    answer: str
    sources: list[dict] = field(default_factory=list)
    status: str = "answered"


def _related_line(hit: SearchHit) -> str:
    related_parts = []
    for item in hit.related:
        title = item.get("title") or item.get("page_id", "")
        url = item.get("url", "")
        if title or url:
            related_parts.append(f"{title} ({url})")
    if related_parts:
        return "\n相关页面：" + "、".join(related_parts)
    return ""


def _format_entry(hit: SearchHit, marker: str) -> str:
    line = f"{marker} {hit.section_path} ({hit.url})\n{hit.text}"
    if hit.source == "wiki":
        meta = []
        if hit.page_type:
            meta.append(f"type={hit.page_type}")
        if hit.wiki_page_id:
            meta.append(f"wiki_page_id={hit.wiki_page_id}")
        if meta:
            line += "\nWiki 元数据：" + "，".join(meta)
    line += _related_line(hit)
    return line


def build_context_block(
    hits: list[SearchHit],
    page_context: str | None = None,
    query_mode: str = "off",
) -> str:
    parts = []
    if page_context:
        parts.append("当前页面内容:\n" + page_context)
    if hits:
        if not query_mode or query_mode == "off":
            lines = ["检索到的文档片段:"]
            for index, hit in enumerate(hits, start=1):
                lines.append(_format_entry(hit, f"[{index}]"))
            parts.append("\n".join(lines))
        else:
            wiki_hits = [hit for hit in hits if hit.source == "wiki"]
            source_hits = [hit for hit in hits if hit.source != "wiki"]
            if wiki_hits:
                lines = ["Wiki 整理内容（优先参考）:"]
                for index, hit in enumerate(wiki_hits, start=1):
                    lines.append(_format_entry(hit, f"[W{index}]"))
                parts.append("\n".join(lines))
            if source_hits:
                lines = ["原始文档片段:"]
                for index, hit in enumerate(source_hits, start=1):
                    lines.append(_format_entry(hit, f"[D{index}]"))
                parts.append("\n".join(lines))
    return "\n\n".join(parts)


def build_messages(
    query: str,
    hits: list[SearchHit],
    page_context: str | None = None,
    history: list[dict] | None = None,
    query_mode: str = "off",
) -> list[dict]:
    messages = [{"role": "system", "content": system_prompt_for_mode(query_mode)}]
    if history:
        messages.extend(
            {"role": m["role"], "content": m.get("content", "")}
            for m in history
            if m.get("role") in ("user", "assistant")
        )
    context = build_context_block(hits, page_context, query_mode=query_mode)
    user_content = query if not context else f"{query}\n\n{context}"
    messages.append({"role": "user", "content": user_content})
    return messages


def compose_answer(
    query: str,
    hits: list[SearchHit],
    generate,
    page_context: str | None = None,
    history: list[dict] | None = None,
    query_mode: str = "off",
) -> AnswerResult:
    if not hits:
        return AnswerResult(answer=NO_RESULT_REPLY, sources=[], status="no_result")
    messages = build_messages(query, hits, page_context, history, query_mode=query_mode)
    raw = generate(messages)
    content = (raw or "").strip()
    if not content:
        return AnswerResult(
            answer=INSUFFICIENT_REPLY,
            sources=[h.to_source() for h in hits],
            status="insufficient",
        )
    if len(content) > 500:
        content = content[:499] + "…"
    return AnswerResult(
        answer=content,
        sources=[h.to_source() for h in hits],
        status="answered",
    )
