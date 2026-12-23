import re

from .models import Chunk, PageDoc

MAX_CHARS = 600
_SENTENCE_END = re.compile(r"(?<=[。！？!?.;；])")


def _split_long_text(text: str, max_chars: int) -> list[str]:
    text = text.strip()
    if not text:
        return []
    if len(text) <= max_chars:
        return [text]

    parts: list[str] = []
    sentences = [s for s in _SENTENCE_END.split(text) if s]
    current = ""
    for sentence in sentences:
        if len(sentence) > max_chars:
            if current:
                parts.append(current.strip())
                current = ""
            for i in range(0, len(sentence), max_chars):
                parts.append(sentence[i : i + max_chars].strip())
            continue
        if len(current) + len(sentence) > max_chars:
            if current:
                parts.append(current.strip())
            current = sentence
        else:
            current += sentence
    if current.strip():
        parts.append(current.strip())
    return [p for p in parts if p]


def _section_path(title: str, headings: list[str]) -> str:
    parts = [title] + [h for h in headings if h]
    return " › ".join(parts)


def chunk_page(page: PageDoc, max_chars: int = MAX_CHARS) -> list[Chunk]:
    """Chunk markdown-like content by heading hierarchy with bookmark paths."""
    lines = page.content.replace("\r\n", "\n").split("\n")
    headings: list[tuple[int, str]] = []
    section_blocks: list[tuple[list[str], list[str]]] = [([], [])]
    current_headings: list[str] = []
    current_lines: list[str] = []

    def flush() -> None:
        nonlocal current_lines, current_headings
        if any(line.strip() for line in current_lines):
            section_blocks.append((current_headings, current_lines))
        current_lines = []

    for line in lines:
        match = re.match(r"^(#{1,6})\s+(.*)$", line.strip())
        if match:
            flush()
            level = len(match.group(1))
            heading_text = match.group(2).strip()
            headings = [(l, t) for l, t in headings if l < level]
            headings.append((level, heading_text))
            current_headings = [t for _, t in headings]
        else:
            current_lines.append(line)
    flush()

    chunks: list[Chunk] = []
    # Ensure pages with no body still produce one chunk if they have a title.
    if len(section_blocks) == 0 or all(not blocks for _, blocks in section_blocks):
        section_blocks = [([], lines)]

    seen = set()
    for path_headings, block_lines in section_blocks:
        raw_text = "\n".join(block_lines).strip()
        if not raw_text and not path_headings:
            continue
        section_path = _section_path(page.title, path_headings)
        pieces = _split_long_text(raw_text, max_chars) if raw_text else [""]
        for piece in pieces:
            key = (section_path, piece)
            if key in seen:
                continue
            seen.add(key)
            chunks.append(
                Chunk(
                    page_id=page.id,
                    title=page.title,
                    section_path=section_path,
                    text=piece,
                    chunk_index=len(chunks),
                    workspace_id=page.workspace_id,
                    space_id=page.space_id,
                    url=page.url,
                    updated_at=page.updated_at,
                )
            )

    if not chunks:
        chunks.append(
            Chunk(
                page_id=page.id,
                title=page.title,
                section_path=page.title,
                text="",
                chunk_index=0,
                workspace_id=page.workspace_id,
                space_id=page.space_id,
                url=page.url,
                updated_at=page.updated_at,
            )
        )
    return chunks
