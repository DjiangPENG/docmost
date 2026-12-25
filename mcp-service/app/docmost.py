import json
import re
from dataclasses import dataclass
from urllib.parse import unquote, urlparse

import httpx


class DocmostError(Exception):
    def __init__(self, message: str, status_code: int = 502):
        super().__init__(message)
        self.status_code = status_code


class PermissionDeniedError(DocmostError):
    pass


class AttachmentTooLargeError(ValueError):
    pass


MAX_DIRECT_ATTACHMENT_BYTES = 15 * 1024 * 1024

_PAGE_PATH_RE = re.compile(r"/p/([^/?#]+)")
_KIND_ORDER = {
    "hierarchy": 0,
    "mention": 1,
    "link_internal": 2,
    "unknown": 3,
    "link_plain": 4,
}
DEFAULT_LINK_LIMIT = 50


def extract_page_slug_id(href: str) -> str:
    if not href:
        return ""
    parsed = urlparse(href)
    path = (
        parsed.path
        if (parsed.scheme or parsed.netloc)
        else href.split("?", 1)[0].split("#", 1)[0]
    )
    match = _PAGE_PATH_RE.search(path)
    if not match:
        return ""
    slug = unquote(match.group(1))
    parts = slug.split("-")
    return parts[-1] if len(parts) > 1 else slug


def parse_prosemirror_content(content) -> object | None:
    if content is None:
        return None
    if isinstance(content, (dict, list)):
        return content
    if isinstance(content, (bytes, bytearray)):
        content = content.decode("utf-8", errors="replace")
    if isinstance(content, str):
        text = content.strip()
        if not text:
            return None
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            return None
    return None


def collect_page_links(content) -> dict:
    result: dict = {
        "mention_ids": set(),
        "mention_slugs": set(),
        "link_slugs": set(),
        "plain_links": {},
    }
    parsed = parse_prosemirror_content(content)

    def walk(node) -> None:
        if isinstance(node, list):
            for item in node:
                walk(item)
            return
        if not isinstance(node, dict):
            return
        node_type = node.get("type")
        raw_attrs = node.get("attrs")
        attrs = raw_attrs if isinstance(raw_attrs, dict) else {}
        if node_type == "mention" and attrs.get("entityType") == "page":
            entity_id = attrs.get("entityId")
            slug_id = attrs.get("slugId")
            if entity_id:
                result["mention_ids"].add(str(entity_id))
            if slug_id:
                result["mention_slugs"].add(str(slug_id))
        if node_type == "text":
            text = node.get("text") if isinstance(node.get("text"), str) else ""
            for mark in node.get("marks") or []:
                if not isinstance(mark, dict) or mark.get("type") != "link":
                    continue
                raw_mark_attrs = mark.get("attrs")
                mark_attrs = (
                    raw_mark_attrs if isinstance(raw_mark_attrs, dict) else {}
                )
                href = mark_attrs.get("href")
                if not isinstance(href, str) or not href.strip():
                    continue
                href = href.strip()
                slug_id = extract_page_slug_id(href)
                if slug_id:
                    result["link_slugs"].add(slug_id)
                else:
                    result["plain_links"].setdefault(
                        href, (text or "").strip() or href
                    )
        for child in node.get("content") or []:
            walk(child)

    walk(parsed)
    return result


def build_page_url(slug_id: str, space_slug: str = "") -> str:
    if space_slug and slug_id:
        return f"/s/{space_slug}/p/{slug_id}"
    if slug_id:
        return f"/p/{slug_id}"
    return ""


@dataclass
class DocmostPage:
    id: str
    title: str
    space_id: str
    content: str = ""


class DocmostClient:
    """Thin Docmost API client used by MCP tools and tests."""

    def __init__(
        self,
        base_url: str = "http://docmost:3000",
        service_session_token: str = "",
        login_url: str = "/signup",
    ):
        self.base_url = base_url.rstrip("/")
        self.default_session_token = service_session_token
        self.login_url = login_url

    def _headers(self, session_token: str = "") -> dict:
        token = session_token or self.default_session_token
        headers = {"Accept": "application/json"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
            headers["Cookie"] = f"authToken={token}"
        return headers

    def _unwrap(self, response: httpx.Response):
        if response.status_code == 401:
            raise DocmostError("Docmost authentication expired", 401)
        if response.status_code == 403:
            raise PermissionDeniedError("Docmost denied permission for this operation", 403)
        if response.status_code >= 400:
            raise DocmostError(f"Docmost API error {response.status_code}", response.status_code)
        data = response.json()
        return data.get("data", data)

    def login(self, email: str, password: str) -> tuple[str, dict]:
        response = httpx.post(
            f"{self.base_url}/api/auth/login",
            json={"email": email, "password": password},
            timeout=30,
        )
        body = self._unwrap(response)
        token = body.get("token")
        if not token:
            cookie = response.cookies.get("authToken")
            token = cookie or ""
        return token, body.get("user") or {}

    def get_identity(self, session_token: str = "") -> dict:
        response = httpx.post(
            f"{self.base_url}/api/users/me",
            headers=self._headers(session_token),
            json={},
            timeout=30,
        )
        body = self._unwrap(response)
        if isinstance(body, dict) and isinstance(body.get("user"), dict):
            return body["user"]
        return body

    def list_spaces(self, session_token: str = "") -> list[dict]:
        response = httpx.post(
            f"{self.base_url}/api/spaces",
            headers=self._headers(session_token),
            json={"limit": 100, "offset": 0},
            timeout=30,
        )
        data = self._unwrap(response)
        if isinstance(data, dict):
            return data.get("items", [])
        return data

    def list_pages(self, space_id: str = "", session_token: str = "") -> list[dict]:
        if not space_id:
            raise ValueError("space_id is required to list pages")
        response = httpx.post(
            f"{self.base_url}/api/pages/sidebar-pages",
            headers=self._headers(session_token),
            json={"spaceId": space_id, "limit": 100},
            timeout=30,
        )
        data = self._unwrap(response)
        if isinstance(data, dict):
            return data.get("items", [])
        return data

    def read_page(self, page_id: str, session_token: str = "", format: str = "markdown") -> dict:
        payload = {"pageId": page_id}
        if format:
            payload["format"] = format
        response = httpx.post(
            f"{self.base_url}/api/pages/info",
            headers=self._headers(session_token),
            json=payload,
            timeout=30,
        )
        return self._unwrap(response)

    def search_pages(self, query: str, session_token: str = "") -> list[dict]:
        response = httpx.post(
            f"{self.base_url}/api/search",
            headers=self._headers(session_token),
            json={"query": query},
            timeout=30,
        )
        data = self._unwrap(response)
        return data.get("items", []) if isinstance(data, dict) else data

    def get_page_links(
        self,
        page_id: str,
        session_token: str = "",
        limit: int = DEFAULT_LINK_LIMIT,
    ) -> dict:
        if not page_id or not str(page_id).strip():
            raise ValueError("page_id is required")
        page_id = str(page_id).strip()
        limit = max(1, min(int(limit), 100))
        try:
            page = self.read_page(page_id, session_token, format="json")
        except DocmostError as exc:
            if exc.status_code == 404:
                raise DocmostError("Page not found", 404) from exc
            raise
        page = page if isinstance(page, dict) else {}
        title = str(page.get("title") or "")
        slug_id = str(page.get("slugId") or page.get("slug_id") or "")
        space_id = str(page.get("spaceId") or page.get("space_id") or "")
        raw_space = page.get("space")
        space: dict = raw_space if isinstance(raw_space, dict) else {}
        space_slug = str(space.get("slug") or page.get("spaceSlug") or "")
        parent_page_id = str(
            page.get("parentPageId") or page.get("parent_page_id") or ""
        )
        outgoing_refs = collect_page_links(page.get("content"))

        def fetch_backlinks(direction: str) -> list[dict]:
            response = httpx.post(
                f"{self.base_url}/api/pages/backlinks",
                headers=self._headers(session_token),
                json={"pageId": page_id, "direction": direction, "limit": limit},
                timeout=30,
            )
            data = self._unwrap(response)
            items = data.get("items", []) if isinstance(data, dict) else data
            return [item for item in (items or []) if isinstance(item, dict)]

        def item_space_slug(item: dict) -> str:
            raw_item_space = item.get("space")
            item_space: dict = (
                raw_item_space if isinstance(raw_item_space, dict) else {}
            )
            slug = item_space.get("slug") or item.get("spaceSlug")
            if slug:
                return str(slug)
            item_space_id = str(item.get("spaceId") or item.get("space_id") or "")
            if item_space_id and item_space_id == space_id:
                return space_slug
            return ""

        def make_entry(item: dict, kind: str) -> dict:
            entry_slug = str(item.get("slugId") or item.get("slug_id") or "")
            entry_id = str(item.get("id") or item.get("pageId") or item.get("page_id") or "")
            return {
                "page_id": entry_id,
                "title": str(item.get("title") or ""),
                "slug_id": entry_slug,
                "url": build_page_url(entry_slug, item_space_slug(item)),
                "kind": kind,
            }

        def dedupe_sort(entries: list[dict]) -> list[dict]:
            chosen: dict = {}
            for entry in entries:
                if not entry.get("page_id") and not entry.get("url"):
                    continue
                key = (
                    ("page", entry["page_id"])
                    if entry.get("page_id")
                    else ("url", entry.get("url", ""))
                )
                existing = chosen.get(key)
                if existing is None or _KIND_ORDER.get(
                    entry["kind"], 99
                ) < _KIND_ORDER.get(existing["kind"], 99):
                    chosen[key] = entry
            return sorted(
                chosen.values(),
                key=lambda entry: (
                    _KIND_ORDER.get(entry["kind"], 99),
                    entry["title"].casefold(),
                    entry["page_id"],
                    entry["url"],
                ),
            )

        def best_effort_page(target_id: str) -> dict | None:
            try:
                result = self.read_page(target_id, session_token, format="json")
            except PermissionDeniedError:
                return None
            except DocmostError as exc:
                if exc.status_code == 401:
                    raise
                return None
            except Exception:
                return None
            return result if isinstance(result, dict) else None

        incoming_items = fetch_backlinks("incoming")
        outgoing_items = fetch_backlinks("outgoing")

        outgoing: list[dict] = []
        for item in outgoing_items[:limit]:
            item_slug = str(item.get("slugId") or item.get("slug_id") or "")
            item_id = str(item.get("id") or item.get("pageId") or item.get("page_id") or "")
            if item_id and item_id == page_id:
                continue
            if (item_id and item_id in outgoing_refs["mention_ids"]) or (
                item_slug and item_slug in outgoing_refs["mention_slugs"]
            ):
                kind = "mention"
            elif item_slug and item_slug in outgoing_refs["link_slugs"]:
                kind = "link_internal"
            else:
                kind = "unknown"
            outgoing.append(make_entry(item, kind))

        for href, label in outgoing_refs["plain_links"].items():
            outgoing.append(
                {
                    "page_id": "",
                    "title": label,
                    "slug_id": "",
                    "url": href,
                    "kind": "link_plain",
                }
            )

        try:
            response = httpx.post(
                f"{self.base_url}/api/pages/sidebar-pages",
                headers=self._headers(session_token),
                json={"pageId": page_id, "limit": limit},
                timeout=30,
            )
            data = self._unwrap(response)
            child_items = data.get("items", []) if isinstance(data, dict) else data
            for child in (child_items or [])[:limit]:
                if not isinstance(child, dict):
                    continue
                child_parent = child.get("parentPageId")
                if child_parent and str(child_parent) != page_id:
                    continue
                child_id = str(child.get("id") or "")
                if not child_id or child_id == page_id:
                    continue
                child = dict(child)
                child["spaceId"] = child.get("spaceId") or space_id
                if not isinstance(child.get("space"), dict) and space_slug:
                    child["space"] = {"slug": space_slug}
                outgoing.append(make_entry(child, "hierarchy"))
        except DocmostError as exc:
            if exc.status_code == 401:
                raise

        incoming: list[dict] = []
        if parent_page_id and parent_page_id != page_id:
            parent = best_effort_page(parent_page_id)
            if parent is not None:
                incoming.append(make_entry(parent, "hierarchy"))

        for item in incoming_items[:limit]:
            item_id = str(item.get("id") or item.get("pageId") or item.get("page_id") or "")
            if item_id and item_id == page_id:
                continue
            kind = "unknown"
            source = best_effort_page(item_id) if item_id else None
            if source is not None:
                refs = collect_page_links(source.get("content"))
                if (item_id and item_id in refs["mention_ids"]) or (
                    slug_id and slug_id in refs["mention_slugs"]
                ):
                    kind = "mention"
                elif slug_id and slug_id in refs["link_slugs"]:
                    kind = "link_internal"
            incoming.append(make_entry(item, kind))

        return {
            "page_id": page_id,
            "title": title,
            "incoming": dedupe_sort(incoming)[:limit],
            "outgoing": dedupe_sort(outgoing)[:limit],
        }

    def create_page(self, space_id: str, title: str, content: str, session_token: str = "", parent_page_id: str = "") -> dict:
        payload = {"spaceId": space_id, "title": title, "content": content}
        if isinstance(content, str):
            payload["format"] = "markdown"
        if parent_page_id:
            payload["parentPageId"] = parent_page_id
        response = httpx.post(
            f"{self.base_url}/api/pages/create",
            headers=self._headers(session_token),
            json=payload,
            timeout=60,
        )
        return self._unwrap(response)

    def update_page(
        self,
        page_id: str,
        content: str,
        session_token: str = "",
        title: str | None = None,
        operation: str = "replace",
    ) -> dict:
        payload = {"pageId": page_id, "content": content, "operation": operation}
        if isinstance(content, str):
            payload["format"] = "markdown"
        if title is not None:
            payload["title"] = title
        response = httpx.post(
            f"{self.base_url}/api/pages/update",
            headers=self._headers(session_token),
            json=payload,
            timeout=60,
        )
        return self._unwrap(response)

    def append_page(self, page_id: str, content: str, session_token: str = "") -> dict:
        return self.update_page(page_id, content, session_token=session_token, operation="append")

    def upload_attachment(
        self,
        filename: str,
        data: bytes,
        session_token: str = "",
        page_id: str = "",
        attachment_type: str = "",
    ) -> dict:
        if len(data) > MAX_DIRECT_ATTACHMENT_BYTES:
            raise AttachmentTooLargeError(
                "File exceeds 15MB direct upload limit; login to exchange a token and use form upload"
            )
        fields = {}
        if page_id:
            fields["pageId"] = page_id
        if attachment_type:
            fields["type"] = attachment_type
        response = httpx.post(
            f"{self.base_url}/api/files/upload",
            headers=self._headers(session_token),
            data=fields,
            files={"file": (filename, data)},
            timeout=120,
        )
        return self._unwrap(response)

    def delete_page(self, page_id: str, session_token: str = "") -> dict:
        response = httpx.post(
            f"{self.base_url}/api/pages/delete",
            headers=self._headers(session_token),
            json={"pageId": page_id},
            timeout=30,
        )
        return self._unwrap(response)

    def find_member_by_email(self, email: str, session_token: str = "") -> dict | None:
        response = httpx.post(
            f"{self.base_url}/api/workspace/members",
            headers=self._headers(session_token),
            json={"query": email, "limit": 20},
            timeout=30,
        )
        data = self._unwrap(response)
        items = data.get("items", []) if isinstance(data, dict) else data
        target = email.strip().lower()
        for item in items or []:
            if isinstance(item, dict) and str(item.get("email", "")).strip().lower() == target:
                return item
        return None

    def invite_user(
        self,
        email: str,
        role: str = "member",
        group_ids: list[str] | None = None,
        session_token: str = "",
    ) -> dict:
        response = httpx.post(
            f"{self.base_url}/api/workspace/invites/create",
            headers=self._headers(session_token),
            json={"emails": [email], "role": role, "groupIds": group_ids or []},
            timeout=30,
        )
        return self._unwrap(response)

    def find_invitation_by_email(self, email: str, session_token: str = "") -> dict | None:
        response = httpx.post(
            f"{self.base_url}/api/workspace/invites",
            headers=self._headers(session_token),
            json={"query": email, "limit": 20},
            timeout=30,
        )
        data = self._unwrap(response)
        items = data.get("items", []) if isinstance(data, dict) else data
        target = email.strip().lower()
        for item in items or []:
            if isinstance(item, dict) and str(item.get("email", "")).strip().lower() == target:
                return item
        return None

    def get_invite_link(self, invitation_id: str, session_token: str = "") -> dict:
        response = httpx.post(
            f"{self.base_url}/api/workspace/invites/link",
            headers=self._headers(session_token),
            json={"invitationId": invitation_id},
            timeout=30,
        )
        return self._unwrap(response)

    def accept_invitation(
        self,
        invitation_id: str,
        name: str,
        password: str,
        token: str,
    ) -> dict:
        response = httpx.post(
            f"{self.base_url}/api/workspace/invites/accept",
            headers={"Accept": "application/json"},
            json={
                "invitationId": invitation_id,
                "name": name,
                "password": password,
                "token": token,
            },
            timeout=30,
        )
        return self._unwrap(response)

    def revoke_invitation(self, invitation_id: str, session_token: str = "") -> dict:
        response = httpx.post(
            f"{self.base_url}/api/workspace/invites/revoke",
            headers=self._headers(session_token),
            json={"invitationId": invitation_id},
            timeout=30,
        )
        return self._unwrap(response)
