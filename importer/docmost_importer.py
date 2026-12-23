import hashlib
import json
import mimetypes
import re
import time
from dataclasses import dataclass, field
from typing import Callable


@dataclass
class ImportResult:
    page_id: str
    state: str
    uploaded_images: dict = field(default_factory=dict)
    reconciliation: dict = field(default_factory=dict)


class ImportErrorEx(Exception):
    pass


class DocmostImporter:
    """Import markdown documents with session reuse, attachment IDs, collab writes and polling."""

    def __init__(
        self,
        client,
        collab_client,
        *,
        internal_token: str = "",
        user: dict | None = None,
        sleep: Callable[[float], None] = time.sleep,
        now: Callable[[], float] = time.monotonic,
        poll_interval: float = 0.5,
        max_wait: float = 16.0,
    ):
        self.client = client
        self.collab = collab_client
        self.internal_token = internal_token
        self.user = user or {"id": "importer", "role": "admin"}
        self.sleep = sleep
        self.now = now
        self.poll_interval = poll_interval
        self.max_wait = max_wait
        self._logged_in = False
        self.login_count = 0

    def login(self, email: str, password: str) -> None:
        self.client.login(email, password)
        self._logged_in = True
        self.login_count += 1

    def ensure_session(self, email: str, password: str) -> None:
        if not self._logged_in or not self.client.has_valid_session():
            self.login(email, password)

    def _rewrite_images(self, markdown: str, page_id: str = "") -> tuple[str, dict]:
        uploaded = {}
        pattern = re.compile(r"!\[([^\]]*)\]\(([^)]+)\)")
        supports_page_id = False
        if page_id:
            import inspect

            try:
                signature = inspect.signature(self.client.upload_attachment)
                supports_page_id = "page_id" in signature.parameters
            except (TypeError, ValueError):
                supports_page_id = False

        def replace(match: re.Match) -> str:
            alt, src = match.group(1), match.group(2)
            if src.startswith("/api/files/") or src.startswith("http://") or src.startswith("https://"):
                return match.group(0)
            content = self.client.read_local_file(src)
            filename = src.rsplit("/", 1)[-1]
            mime = mimetypes.guess_type(filename)[0] or "application/octet-stream"
            if supports_page_id:
                attachment = self.client.upload_attachment(filename, content, mime, page_id=page_id)
            else:
                attachment = self.client.upload_attachment(filename, content, mime)
            attachment_id = attachment.get("id") or attachment.get("attachmentId")
            url = f"/api/files/{attachment_id}/{filename}"
            uploaded[src] = {"id": attachment_id, "url": url, "mime": mime}
            escaped_alt = alt.replace("&", "&amp;").replace('"', "&quot;").replace("<", "&lt;").replace(">", "&gt;")
            return f'<img src="{url}" data-attachment-id="{attachment_id}" alt="{escaped_alt}" />'

        return pattern.sub(replace, markdown), uploaded

    def import_markdown(
        self,
        *,
        email: str,
        password: str,
        space_id: str,
        title: str,
        markdown: str,
        marker: str | None = None,
    ) -> ImportResult:
        self.ensure_session(email, password)
        if hasattr(self.client, "create_empty_page"):
            created = self.client.create_empty_page(space_id, title)
            page_id = created.get("id") or created.get("pageId")
            if not page_id:
                raise ImportErrorEx("创建空页未返回页面编号")
            resolved_markdown, uploaded = self._rewrite_images(markdown, page_id=page_id)
            write_marker = marker or hashlib.sha256(resolved_markdown.encode()).hexdigest()[:12]
            markdown_with_marker = resolved_markdown
            if marker:
                markdown_with_marker = resolved_markdown + f"\n\n{marker}"
            self.client.update_page_markdown(page_id, markdown_with_marker)
        else:
            resolved_markdown, uploaded = self._rewrite_images(markdown)
            write_marker = marker or hashlib.sha256(resolved_markdown.encode()).hexdigest()[:12]
            markdown_with_marker = resolved_markdown
            if marker:
                markdown_with_marker = resolved_markdown + f"\n\n{marker}"
            created = self.collab.create_page_markdown(
                token=self.internal_token,
                user=self.user,
                space_id=space_id,
                title=title,
                markdown=markdown_with_marker,
            )
            page_id = created["page_id"]
        confirmed = self.wait_until_persisted(page_id, write_marker)
        reconciliation = self.reconcile(markdown, page_id)
        return ImportResult(
            page_id=page_id,
            state=confirmed,
            uploaded_images=uploaded,
            reconciliation=reconciliation,
        )

    def wait_until_persisted(self, page_id: str, marker: str) -> str:
        started = self.now()
        while True:
            page = self.client.get_page(page_id)
            content = page.get("content") or ""
            if not isinstance(content, str):
                content = json.dumps(content, ensure_ascii=False)
            if marker in content:
                return "confirmed"
            elapsed = self.now() - started
            if elapsed >= self.max_wait:
                return "result_unknown"
            self.sleep(min(self.poll_interval, self.max_wait - elapsed))

    def reconcile(self, source_markdown: str, page_id: str) -> dict:
        source_counts = count_source_blocks(source_markdown)
        remote_tree = self.client.get_page_tree(page_id)
        remote_counts = count_remote_blocks(remote_tree)
        diffs = {}
        for key in sorted(set(source_counts) | set(remote_counts)):
            if source_counts.get(key, 0) != remote_counts.get(key, 0):
                diffs[key] = {"source": source_counts.get(key, 0), "remote": remote_counts.get(key, 0)}
        return {"consistent": not diffs, "source": source_counts, "remote": remote_counts, "diffs": diffs}


def count_source_blocks(markdown: str) -> dict:
    counts = {"image": 0, "codeBlock": 0, "table": 0, "callout": 0, "heading": 0}
    lines = markdown.splitlines()
    in_fence = False
    fence_char = ""
    for index, line in enumerate(lines):
        stripped = line.strip()
        if in_fence:
            if stripped.startswith(fence_char * 3):
                in_fence = False
            continue
        fence_match = re.match(r"^(```+|~~~+)", stripped)
        if fence_match:
            counts["codeBlock"] += 1
            in_fence = True
            fence_char = fence_match.group(1)[0]
            continue
        if re.match(r"^#{1,6}\s+", stripped):
            counts["heading"] += 1
        if re.match(r"^>\s*\[!(NOTE|TIP|WARNING|IMPORTANT|CAUTION)\]", line, re.IGNORECASE):
            counts["callout"] += 1
        if re.match(r"^:::(info|success|warning|danger)\s+", line):
            counts["callout"] += 1
        counts["image"] += len(re.findall(r"!\[[^\]]*\]\([^)]+\)", line))
        if index + 1 < len(lines):
            next_line = lines[index + 1].strip()
            if "|" in stripped and re.match(r"^\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)+\|?$", next_line):
                counts["table"] += 1
    return counts


def count_remote_blocks(node) -> dict:
    counts = {"image": 0, "codeBlock": 0, "table": 0, "callout": 0, "heading": 0}
    if isinstance(node, str):
        try:
            node = json.loads(node)
        except json.JSONDecodeError:
            return counts

    def walk(item):
        if not isinstance(item, dict):
            return
        node_type = item.get("type", "")
        if node_type in ("image", "drawio"):
            if node_type == "image":
                counts["image"] += 1
        elif node_type in ("codeBlock", "code_block", "code"):
            if "inline" not in item.get("marks", []) and node_type != "code":
                counts["codeBlock"] += 1
        elif node_type == "table":
            counts["table"] += 1
        elif node_type == "callout":
            counts["callout"] += 1
        elif node_type == "heading":
            counts["heading"] += 1
        for child in item.get("content") or []:
            walk(child)

    if isinstance(node, dict) and "type" in node:
        walk(node)
    elif isinstance(node, dict):
        walk(node.get("content", {}))
    return counts
