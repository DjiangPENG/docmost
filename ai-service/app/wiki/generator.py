import hashlib
import json
import re
from typing import Any

from .errors import BudgetExhaustedError, DraftGenerationError, DraftValidationError
from .rules import parse_draft_payload
from .sources import SourcePage
from .store import WikiPage

DRAFT_JSON_SCHEMA = """{
  "title": "string",
  "slug": "string",
  "page_type": "source_summary|entity|concept|comparison|synthesis",
  "summary": "string",
  "items": [{"id": "string", "section": "string", "text": "string", "side": "left|right|optional", "conflict_group": "optional"}],
  "citations": [{"item_id": "string", "source_page_id": "string", "section": "string", "quote": "string"}],
  "links": [{"kind": "wiki|source", "target_slug": "optional", "target_page_id": "optional", "label": "optional"}],
  "meta": {}
}"""

TOPIC_DISCOVERY_JSON_SCHEMA = """{
  "topics": [
    {
      "title": "string",
      "topic_type": "entity|concept|comparison",
      "aliases": ["string"],
      "source_page_ids": ["string"]
    }
  ]
}"""


class GenerationBudget:
    def __init__(self, max_calls: int, max_tokens: int):
        self.max_calls = max(0, int(max_calls))
        self.max_tokens = max(0, int(max_tokens))
        self.used_calls = 0
        self.used_tokens = 0
        self._reserved_calls = 0

    def before_call(self) -> None:
        if self.used_calls >= self.max_calls:
            raise BudgetExhaustedError(
                f"生成预算已耗尽: 调用次数已达到上限 {self.max_calls}"
            )
        if self.used_tokens >= self.max_tokens:
            raise BudgetExhaustedError(
                f"生成预算已耗尽: token 数已达到上限 {self.max_tokens}"
            )
        self.used_calls += 1
        self._reserved_calls += 1

    def record_response(self, response: dict, *, request_text: str = "") -> int:
        if self._reserved_calls > 0:
            self._reserved_calls -= 1
        else:
            self.used_calls += 1
        usage = response.get("usage") if isinstance(response, dict) else None
        tokens = 0
        if isinstance(usage, dict):
            for key in ("total_tokens",):
                try:
                    tokens = int(usage.get(key) or 0)
                except Exception:
                    tokens = 0
                if tokens > 0:
                    break
            if tokens <= 0:
                try:
                    tokens = int(usage.get("prompt_tokens") or 0) + int(
                        usage.get("completion_tokens") or 0
                    )
                except Exception:
                    tokens = 0
        if tokens <= 0:
            content = ""
            if isinstance(response, dict):
                content = str(response.get("content") or "")
            tokens = max(1, (len(request_text) + len(content)) // 4)
        self.used_tokens += tokens
        return tokens

    @property
    def exhausted(self) -> bool:
        return self.used_calls >= self.max_calls or self.used_tokens >= self.max_tokens


def _source_prompt_block(source: SourcePage) -> str:
    sections = source.sections
    lines = [
        f"来源 page_id={source.id} slug_id={source.slug_id} 标题={source.title}",
    ]
    for name, text in sections.items():
        lines.append(f"[{name}]\n{text}")
    return "\n".join(lines)


def _generation_system_prompt(prompt_version: str) -> str:
    return (
        "你是 Docmost 的 LLM Wiki 结构化编辑器。"
        f"提示词版本: {prompt_version}。"
        "只输出符合以下结构的 JSON 对象，不要输出 Markdown 代码块或解释：\n"
        f"{DRAFT_JSON_SCHEMA}\n"
        "规则：citations 必须逐字引用来源声明小节中的原文（至少 8 个字符），"
        "每条 items 的事实条目至少一条引用；不得编造来源；"
        "source_summary 使用唯一来源且包含 Key Takeaways 末尾小节；"
        "entity/concept/comparison/synthesis 至少引用 2 个不同规范来源；"
        "comparison 只能使用固定维度（定义与定位、核心机制、适用场景、优点、局限与风险、选型建议），"
        "条目 side 为 left 或 right；禁止输出任何密钥或口令。"
        "严格规则：citations.section 必须逐字等于对应来源块方括号内的小节名"
        "（例如来源块 [本周完成] 对应的 section 只能是“本周完成”）。"
        "正文中的 callout 标题、加粗小标题或自拟标题都不是合法 section，禁止用于 citations.section。"
    )


def build_generation_messages(
    *,
    mode: str,
    prompt_version: str,
    source_pages: list[SourcePage],
    topic: str = "",
    page_type: str = "synthesis",
    source_page_id: str = "",
) -> list[dict]:
    system = _generation_system_prompt(prompt_version)
    if mode == "source_summary":
        source = next(
            (item for item in source_pages if item.id == source_page_id),
            None,
        )
        user = (
            "请为以下来源页生成 source_summary 草稿。page_type 必须为 source_summary，"
            "citations 只能引用该来源页；如需多个条目请用相同来源页不同原文。\n"
            f"{_source_prompt_block(source) if source is not None else source_page_id}"
        )
    else:
        blocks = "\n\n".join(_source_prompt_block(source) for source in source_pages)
        user = (
            f"请围绕主题「{topic}」生成 {page_type} 页面草稿。"
            f"page_type 必须为 {page_type}，只能引用下列规范来源页的 page_id。\n\n{blocks}"
        )
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": user},
    ]


def _topic_discovery_system_prompt(prompt_version: str) -> str:
    return (
        "你是 Docmost 的 LLM Wiki 主题发现器。"
        f"提示词版本: {prompt_version}。"
        "只输出符合以下结构的 JSON 对象，不要输出 Markdown 代码块或解释：\n"
        f"{TOPIC_DISCOVERY_JSON_SCHEMA}\n"
        "规则：只从下列规范来源页中发现可独立成页的 entity、concept、comparison 主题；"
        "每个候选必须给出 2 个及以上不同规范来源页的 page_id；"
        "comparison 主题标题使用「A vs B」形式；"
        "aliases 提供常见别名或反向写法（如 B vs A）；"
        "不得引用未提供的来源页，不得输出任何密钥或口令。"
    )


def build_topic_discovery_messages(
    *,
    prompt_version: str,
    source_pages: list[SourcePage],
) -> list[dict]:
    blocks = "\n\n".join(_source_prompt_block(source) for source in source_pages)
    user = (
        "请从以下规范来源页中发现 entity、concept、comparison 主题候选，"
        "并只使用实际提供的 page_id。\n\n"
        f"{blocks}"
    )
    return [
        {"role": "system", "content": _topic_discovery_system_prompt(prompt_version)},
        {"role": "user", "content": user},
    ]


def prompt_template_hash(prompt_version: str, mode: str = "draft") -> str:
    if mode == "topic_discovery":
        parts = [
            prompt_version,
            _topic_discovery_system_prompt(prompt_version),
            TOPIC_DISCOVERY_JSON_SCHEMA,
            "请从以下规范来源页中发现 entity、concept、comparison 主题候选，并只使用实际提供的 page_id。",
        ]
    else:
        parts = [
            prompt_version,
            _generation_system_prompt(prompt_version),
            DRAFT_JSON_SCHEMA,
            "source_summary|topic",
        ]
    return hashlib.sha256("\n".join(parts).encode("utf-8")).hexdigest()


_FENCE_RE = re.compile(r"^\s*```(?:json)?\s*(.*?)\s*```\s*$", re.DOTALL | re.IGNORECASE)


def parse_llm_json(content: Any) -> dict:
    if not isinstance(content, str) or not content.strip():
        raise DraftGenerationError("模型未返回 JSON 内容")
    text = content.strip()
    match = _FENCE_RE.match(text)
    if match:
        text = match.group(1).strip()
    try:
        payload = json.loads(text)
    except Exception as exc:
        raise DraftGenerationError("模型返回内容不是有效 JSON") from exc
    if not isinstance(payload, dict):
        raise DraftGenerationError("模型返回的 JSON 必须是对象")
    return payload


def parse_generated_draft(content: Any) -> WikiPage:
    payload = parse_llm_json(content)
    try:
        return parse_draft_payload(payload)
    except DraftValidationError as exc:
        raise DraftGenerationError(str(exc)) from exc


def parse_topic_discovery_json(content: Any) -> list[dict]:
    payload = parse_llm_json(content)
    raw_topics = payload.get("topics")
    if not isinstance(raw_topics, list):
        raise DraftGenerationError("主题发现返回缺少 topics 数组")
    candidates: list[dict] = []
    for raw in raw_topics:
        if not isinstance(raw, dict):
            candidates.append(
                {
                    "title": "",
                    "topic_type": "",
                    "aliases": [],
                    "source_page_ids": [],
                }
            )
            continue
        title = raw.get("title")
        topic_type = raw.get("topic_type")
        aliases = raw.get("aliases", [])
        source_ids = raw.get("source_page_ids", [])
        candidates.append(
            {
                "title": title.strip() if isinstance(title, str) else "",
                "topic_type": topic_type.strip()
                if isinstance(topic_type, str)
                else "",
                "aliases": [
                    alias.strip()
                    for alias in (aliases if isinstance(aliases, list) else [])
                    if isinstance(alias, str) and alias.strip()
                ],
                "source_page_ids": sorted(
                    {
                        source_id.strip()
                        for source_id in (
                            source_ids if isinstance(source_ids, list) else []
                        )
                        if isinstance(source_id, str) and source_id.strip()
                    }
                ),
            }
        )
    return candidates


def finalize_generated_draft(
    draft: WikiPage,
    *,
    mode: str,
    prompt_version: str,
    requested_page_type: str,
    source_pages: list[SourcePage],
    source_page_id: str = "",
    selected_source_ids: list[str] | None = None,
) -> WikiPage:
    allowed_ids = {source.id for source in source_pages}
    if mode == "source_summary":
        if draft.page_type != "source_summary":
            raise DraftGenerationError("来源摘要生成返回的 page_type 必须为 source_summary")
        if source_page_id not in allowed_ids:
            raise DraftGenerationError("指定来源页不在当前规范来源集合中")
        for citation in draft.citations:
            if citation.source_page_id != source_page_id:
                raise DraftGenerationError("来源摘要只能引用指定来源页")
        draft.source_page_ids = [source_page_id]
    else:
        if requested_page_type not in (
            "entity",
            "concept",
            "comparison",
            "synthesis",
        ):
            raise DraftGenerationError(f"不支持的主题生成页面类型: {requested_page_type}")
        if draft.page_type != requested_page_type:
            raise DraftGenerationError(
                f"生成返回的 page_type {draft.page_type} 与请求的 {requested_page_type} 不一致"
            )
        for citation in draft.citations:
            if citation.source_page_id not in allowed_ids:
                raise DraftGenerationError("草稿引用了不在规范来源集合中的来源页")
        if selected_source_ids:
            invalid = [
                source_id
                for source_id in selected_source_ids
                if source_id not in allowed_ids
            ]
            if invalid:
                raise DraftGenerationError("所选来源页不在当前规范来源集合中")
            draft.source_page_ids = list(selected_source_ids)
        else:
            cited = [
                citation.source_page_id
                for citation in draft.citations
                if citation.source_page_id in allowed_ids
            ]
            draft.source_page_ids = sorted(set(cited))
    draft.prompt_version = prompt_version
    return draft
