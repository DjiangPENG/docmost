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


@dataclass
class AnswerResult:
    answer: str
    sources: list[dict] = field(default_factory=list)
    status: str = "answered"


def build_context_block(hits: list[SearchHit], page_context: str | None = None) -> str:
    parts = []
    if page_context:
        parts.append("当前页面内容:\n" + page_context)
    if hits:
        lines = ["检索到的文档片段:"]
        for index, hit in enumerate(hits, start=1):
            lines.append(
                f"[{index}] {hit.section_path} ({hit.url})\n{hit.text}"
            )
        parts.append("\n".join(lines))
    return "\n\n".join(parts)


def build_messages(
    query: str,
    hits: list[SearchHit],
    page_context: str | None = None,
    history: list[dict] | None = None,
) -> list[dict]:
    messages = [{"role": "system", "content": SYSTEM_PROMPT}]
    if history:
        messages.extend(
            {"role": m["role"], "content": m.get("content", "")}
            for m in history
            if m.get("role") in ("user", "assistant")
        )
    context = build_context_block(hits, page_context)
    user_content = query if not context else f"{query}\n\n{context}"
    messages.append({"role": "user", "content": user_content})
    return messages


def compose_answer(
    query: str,
    hits: list[SearchHit],
    generate,
    page_context: str | None = None,
    history: list[dict] | None = None,
) -> AnswerResult:
    if not hits:
        return AnswerResult(answer=NO_RESULT_REPLY, sources=[], status="no_result")
    messages = build_messages(query, hits, page_context, history)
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
