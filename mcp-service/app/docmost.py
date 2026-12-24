from dataclasses import dataclass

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
