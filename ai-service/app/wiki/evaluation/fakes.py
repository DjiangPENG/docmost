from __future__ import annotations

import json
import re
from typing import Any

from .judge import (
    ANSWER_DATA_END,
    ANSWER_DATA_START,
    EVIDENCE_DATA_END,
    EVIDENCE_DATA_START,
    JUDGE_PAYLOAD_END,
    JUDGE_PAYLOAD_START,
)
from .metrics import normalize_text
from .schemas import JUDGE_PROMPT_VERSION, RUBRIC_VERSION

_ENTRY_RE = re.compile(
    r"^\[(?:W\d+|D\d+|\d+)\]\s+(.+?)\s+\(([^()]*)\)\s*\n(.*?)(?=\n\[(?:W\d+|D\d+|\d+)\]\s|\n\n|\Z)",
    re.MULTILINE | re.DOTALL,
)


def _estimate_tokens(text: str) -> int:
    return max(1, (len(text) + 3) // 4)


def _fake_usage(messages: list[dict], content: str) -> dict:
    prompt_text = json.dumps(messages, ensure_ascii=False, default=str)
    prompt_tokens = _estimate_tokens(prompt_text)
    completion_tokens = _estimate_tokens(content)
    return {
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "total_tokens": prompt_tokens + completion_tokens,
    }


class FakeLLM:
    """Deterministic fixture-only answer model; performs no network calls."""

    kind = "fake"

    def __init__(self, *, max_entries: int = 8, snippet_chars: int = 300):
        self.max_entries = max_entries
        self.snippet_chars = snippet_chars
        self.calls = 0
        self.prompt_tokens = 0
        self.completion_tokens = 0

    def __call__(self, messages: list[dict]) -> dict:
        self.calls += 1
        user_content = ""
        for message in reversed(messages or []):
            if message.get("role") == "user":
                user_content = str(message.get("content") or "")
                break
        entries = []
        for match in _ENTRY_RE.finditer(user_content):
            section = match.group(1).strip()
            url = match.group(2).strip()
            text = re.sub(r"\s+", " ", match.group(3)).strip()
            if not text:
                continue
            if url:
                entries.append(f"[{section}]({url})\n{text[: self.snippet_chars]}")
            else:
                entries.append(f"{section}\n{text[: self.snippet_chars]}")
            if len(entries) >= self.max_entries:
                break
        content = "\n\n".join(entries)
        usage = _fake_usage(messages, content)
        self.prompt_tokens += usage["prompt_tokens"]
        self.completion_tokens += usage["completion_tokens"]
        return {"content": content, "usage": usage}


class FakeJudge:
    """Deterministic fixture-only provisional judge; no network calls."""

    kind = "fake"

    def __init__(self):
        self.calls = 0
        self.prompt_tokens = 0
        self.completion_tokens = 0

    def __call__(self, messages: list[dict]) -> dict:
        self.calls += 1
        user_content = ""
        for message in reversed(messages or []):
            if message.get("role") == "user":
                user_content = str(message.get("content") or "")
                break
        data = self._extract_json(
            user_content, JUDGE_PAYLOAD_START, JUDGE_PAYLOAD_END, {}
        )
        answer = self._extract_json(
            user_content, ANSWER_DATA_START, ANSWER_DATA_END, ""
        )
        evidence = self._extract_json(
            user_content, EVIDENCE_DATA_START, EVIDENCE_DATA_END, []
        )
        if not isinstance(answer, str):
            answer = str(answer or "")
        points = [
            str(point)
            for point in (data.get("gold_points") or [])
            if str(point).strip()
        ]
        if not points:
            gold_answer = str(data.get("gold_answer") or "").strip()
            if gold_answer:
                points = [gold_answer]
        normalized_answer = normalize_text(answer)
        success = bool(normalized_answer) and all(
            normalize_text(point) in normalized_answer for point in points
        )
        evidence_urls = {
            str(item.get("url") or "").strip()
            for item in (evidence if isinstance(evidence, list) else [])
            if isinstance(item, dict) and item.get("url")
        }
        link_urls = re.findall(r"\[[^\]]+\]\(([^)]+)\)", answer)
        mapped_urls = [url.strip() for url in link_urls if url.strip() in evidence_urls]
        if not answer.strip():
            failure_codes = ["empty_answer"]
        else:
            failure_codes = []
            if not success:
                failure_codes.append("missing_gold_point")
        if not link_urls:
            failure_codes.append("missing_citation")
            citation_supported = False
        elif not mapped_urls:
            failure_codes.append("unmapped_citation")
            citation_supported = False
        else:
            citation_supported = bool(success)
            if not citation_supported and "missing_gold_point" not in failure_codes:
                failure_codes.append("unsupported_claim")
        payload = {
            "correct": bool(success),
            "citation_supported": citation_supported,
            "failure_codes": failure_codes,
            "provisional": True,
            "judge_prompt_version": str(
                data.get("judge_prompt_version") or JUDGE_PROMPT_VERSION
            ),
            "rubric_version": str(data.get("rubric_version") or RUBRIC_VERSION),
        }
        content = json.dumps(payload, ensure_ascii=False, sort_keys=True)
        usage = _fake_usage(messages, content)
        self.prompt_tokens += usage["prompt_tokens"]
        self.completion_tokens += usage["completion_tokens"]
        return {"content": content, "usage": usage}

    @staticmethod
    def _extract_json(text: str, start: str, end: str, default: Any) -> Any:
        pattern = re.compile(
            re.escape(start) + r"\s*(.*?)\s*" + re.escape(end),
            re.DOTALL,
        )
        match = pattern.search(text)
        if not match:
            return default
        try:
            return json.loads(match.group(1))
        except (TypeError, ValueError):
            return default


__all__ = ["FakeJudge", "FakeLLM"]
