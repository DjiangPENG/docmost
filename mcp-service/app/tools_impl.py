import base64
from typing import Any
from urllib.parse import quote

from .docmost import (
    DocmostClient,
    DocmostError,
    MAX_DIRECT_ATTACHMENT_BYTES,
    PermissionDeniedError,
)
from .tokens import PERSONAL, TokenRecord, TokenStore

READ_TOOL_NAMES = (
    "whoami",
    "list_spaces",
    "list_pages",
    "read_page",
    "search_pages",
    "get_page_links",
)
WRITE_TOOL_NAMES = (
    "create_page",
    "update_page",
    "append_to_page",
    "rewrite_page_section",
    "upload_attachment",
    "generate_diagram",
)


class ToolAccessError(PermissionError):
    def __init__(self, message: str, status_code: int = 403):
        super().__init__(message)
        self.status_code = status_code


class McpTools:
    def __init__(
        self,
        store: TokenStore,
        docmost: DocmostClient,
        diagram_service: Any | None = None,
    ):
        self.store = store
        self.docmost = docmost
        self.diagram_service = diagram_service

    def _require_write(self, record: TokenRecord | None) -> TokenRecord:
        if record is None:
            raise ToolAccessError(
                "401 Unauthorized: personal token required; login at /signup", 401
            )
        if record.kind != PERSONAL:
            raise ToolAccessError(
                "401 Unauthorized: readonly token cannot write; login at /signup for a personal token",
                401,
            )
        if record.role != "admin":
            raise ToolAccessError("无权限：写工具仅管理员个人令牌可用", 403)
        return record

    def _session(self, record: TokenRecord, retry_auth: bool = True) -> str:
        if record.kind != PERSONAL:
            return ""
        token = self.store.session_token(record)
        if token:
            return token
        credentials = self.store.credentials(record)
        if not credentials.get("email") or not credentials.get("password"):
            return ""
        try:
            token, _ = self.docmost.login(credentials["email"], credentials["password"])
        except DocmostError as exc:
            if exc.status_code == 401 and retry_auth:
                raise ToolAccessError("登录凭据已失效，请重新登录 /signup", 401) from exc
            raise
        if token:
            self.store.set_session_token(record, token)
        return token

    def _call_read(self, record: TokenRecord | None, operation):
        if record is None:
            raise ToolAccessError("401 Unauthorized: login at /signup", 401)
        session = self._session(record)
        try:
            return operation(session)
        except DocmostError as exc:
            if exc.status_code == 401 and record.kind == PERSONAL:
                # Platform session expired; relogin once with encrypted credentials.
                stored_hash = self.store._hash_index_for_id(record.token_id)
                if stored_hash:
                    self.store._records[stored_hash]["session_enc"] = ""
                    self.store._save()
                session = self._session(record)
                return operation(session)
            raise

    def _call_write(self, record: TokenRecord | None, operation):
        record = self._require_write(record)
        session = self._session(record)
        try:
            return operation(session)
        except PermissionDeniedError:
            raise
        except DocmostError as exc:
            if exc.status_code == 401 and record.kind == PERSONAL:
                stored_hash = self.store._hash_index_for_id(record.token_id)
                if stored_hash:
                    self.store._records[stored_hash]["session_enc"] = ""
                    self.store._save()
                session = self._session(record)
                return operation(session)
            raise

    # Read tools
    def whoami(self, record: TokenRecord | None) -> dict:
        if record is None:
            raise ToolAccessError("401 Unauthorized: login at /signup", 401)
        identity = self._call_read(record, lambda s: self.docmost.get_identity(s))
        return {"token_id": record.token_id, "kind": record.kind, "role": record.role, "identity": identity}

    def list_spaces(self, record: TokenRecord | None) -> list[dict]:
        return self._call_read(record, lambda s: self.docmost.list_spaces(s))

    def list_pages(self, record: TokenRecord | None, space_id: str = "") -> list[dict]:
        return self._call_read(record, lambda s: self.docmost.list_pages(space_id, s))

    def read_page(self, record: TokenRecord | None, page_id: str) -> dict:
        return self._call_read(record, lambda s: self.docmost.read_page(page_id, s))

    def search_pages(self, record: TokenRecord | None, query: str) -> list[dict]:
        return self._call_read(record, lambda s: self.docmost.search_pages(query, s))

    def get_page_links(self, record: TokenRecord | None, page_id: str) -> dict:
        return self._call_read(
            record, lambda s: self.docmost.get_page_links(page_id, s)
        )

    # Write tools
    def create_page(
        self,
        record: TokenRecord | None,
        title: str,
        space_id: str,
        content: str = "",
        parent_page_id: str = "",
    ) -> dict:
        return self._call_write(
            record,
            lambda s: self.docmost.create_page(
                space_id, title, content, session_token=s, parent_page_id=parent_page_id
            ),
        )

    def update_page(
        self,
        record: TokenRecord | None,
        page_id: str,
        content: str,
        title: str | None = None,
    ) -> dict:
        return self._call_write(
            record,
            lambda s: self.docmost.update_page(page_id, content, session_token=s, title=title),
        )

    def append_to_page(self, record: TokenRecord | None, page_id: str, content: str) -> dict:
        return self._call_write(
            record,
            lambda session: self.docmost.append_page(page_id, content, session_token=session),
        )

    def rewrite_page_section(
        self,
        record: TokenRecord | None,
        page_id: str,
        old_text: str,
        new_text: str,
    ) -> dict:
        def op(session: str) -> dict:
            page = self.docmost.read_page(page_id, session)
            content = page.get("content") or ""
            if not isinstance(content, str):
                import json

                content = json.dumps(content, ensure_ascii=False)
            hits = content.count(old_text)
            if hits == 0:
                raise ValueError("未找到匹配原文，文档未修改")
            if hits > 1:
                previews = []
                start = 0
                while True:
                    idx = content.find(old_text, start)
                    if idx == -1:
                        break
                    previews.append(content[max(0, idx - 20) : idx + len(old_text) + 20])
                    start = idx + 1
                raise ValueError(
                    f"原文命中 {hits} 处，无法唯一定位，请补充上下文。候选预览: {previews}"
                )
            updated = content.replace(old_text, new_text, 1)
            return self.docmost.update_page(page_id, updated, session_token=session)

        return self._call_write(record, op)

    def upload_attachment(
        self,
        record: TokenRecord | None,
        filename: str,
        content_base64: str,
    ) -> dict:
        data = base64.b64decode(content_base64)
        if len(data) > MAX_DIRECT_ATTACHMENT_BYTES:
            raise ValueError(
                "文件超过 15MB，请登录换取令牌后使用表单上传"
            )
        return self._call_write(
            record,
            lambda s: self.docmost.upload_attachment(filename, data, session_token=s),
        )

    def generate_diagram(
        self,
        record: TokenRecord | None,
        title: str,
        source: str,
        diagram_type: str = "xml",
        page_id: str = "",
        anchor_text: str = "",
        position: str = "",
        index: int | None = None,
    ) -> dict:
        if anchor_text and index is not None:
            raise ValueError("anchor_text 与 index 不能同时指定")
        if position and not anchor_text:
            raise ValueError("position 仅能与 anchor_text 一起使用")
        if position and position not in ("before", "after"):
            raise ValueError("position 只能是 before 或 after")
        if diagram_type not in ("xml", "mermaid"):
            raise ValueError("diagram_type 只能是 xml 或 mermaid")

        def op(session: str) -> dict:
            if self.diagram_service is None:
                raise RuntimeError("图表渲染服务未配置")
            result = self.diagram_service.generate(
                title=title,
                source=source,
                diagram_type=diagram_type,
            )
            attachment_id = result.get("attachment_id")
            svg = result.get("svg") or result.get("content") or ""
            if not page_id:
                raise ValueError("page_id 必填：图表需要挂载到页面后上传附件")
            filename = result.get("filename", "diagram.svg")
            upload = self.docmost.upload_attachment(
                filename,
                svg.encode("utf-8") if isinstance(svg, str) else svg,
                session_token=session,
                page_id=page_id,
                attachment_type="drawio",
            )
            attachment_id = upload.get("id") or upload.get("attachmentId") or attachment_id
            node = (
                f'<div data-type="drawio" data-attachment-id="{attachment_id}" '
                f'data-src="/api/files/{attachment_id}/{quote(filename)}" data-title="{title}"></div>'
            )
            if page_id:
                page = self.docmost.read_page(page_id, session)
                content = page.get("content") or ""
                blocks = [b for b in str(content).split("\n\n") if b.strip()]
                if anchor_text:
                    matches = [
                        i for i, b in enumerate(blocks) if anchor_text in b
                    ]
                    if len(matches) == 0:
                        raise ValueError("未找到匹配的文本锚点")
                    if len(matches) > 1:
                        raise ValueError(f"文本锚点匹配到 {len(matches)} 个块，请提供更精确的锚点")
                    insert_at = matches[0] + (1 if position == "after" else 0)
                    blocks.insert(insert_at, node)
                elif index is not None:
                    if index < 0 or index > len(blocks):
                        raise ValueError(f"序号越界，合法范围 0..{len(blocks)}")
                    blocks.insert(index, node)
                else:
                    blocks.append(node)
                self.docmost.update_page(page_id, "\n\n".join(blocks), session_token=session)
            return {
                "attachment_id": attachment_id,
                "url": f"/api/files/{attachment_id}/{quote(filename)}",
                "inserted": bool(page_id),
            }

        return self._call_write(record, op)
