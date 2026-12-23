from typing import Callable


def resolve_page_context(
    page_id: str | None,
    user: dict,
    page_reader: Callable[[str], dict | None],
    permission_checker: Callable[[str, dict], bool] | None = None,
    max_chars: int = 8000,
) -> str | None:
    """Resolve current page context; ignore missing/forbidden pages silently."""
    if not page_id:
        return None
    try:
        page = page_reader(page_id)
    except Exception:
        return None
    if not page:
        return None
    if permission_checker is not None and not permission_checker(page_id, user):
        return None
    content = page.get("content") or page.get("text") or ""
    if not isinstance(content, str):
        import json

        content = json.dumps(content, ensure_ascii=False)
    return content[:max_chars] if content else None
