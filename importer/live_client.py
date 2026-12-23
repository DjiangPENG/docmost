from pathlib import Path

import httpx


class LiveDocmostClient:
    """Docmost HTTP adapter for DocmostImporter live imports."""

    def __init__(self, base_url: str, base_dir: str = "."):
        self.base_url = base_url.rstrip("/")
        self.base_dir = Path(base_dir)
        self.token = ""
        self.login_calls = 0

    def login(self, email: str, password: str) -> None:
        response = httpx.post(
            f"{self.base_url}/api/auth/login",
            json={"email": email, "password": password},
            timeout=30,
        )
        response.raise_for_status()
        body = response.json()
        data = body.get("data", body)
        token = data.get("token") or response.cookies.get("authToken")
        if not token:
            for header in response.headers.get_list("set-cookie"):
                if "authToken=" in header:
                    token = header.split("authToken=", 1)[1].split(";", 1)[0]
                    break
        if not token:
            raise RuntimeError("Docmost login did not return authToken")
        self.token = token
        self.login_calls += 1

    def has_valid_session(self) -> bool:
        return bool(self.token)

    def _headers(self):
        return {
            "accept": "application/json",
            "authorization": f"Bearer {self.token}",
            "cookie": f"authToken={self.token}",
        }

    def read_local_file(self, path: str) -> bytes:
        candidate = (self.base_dir / path).resolve()
        base = self.base_dir.resolve()
        if base not in candidate.parents and candidate != base:
            raise ValueError(f"图片路径越界: {path}")
        return candidate.read_bytes()

    def upload_attachment(self, filename: str, content: bytes, mime: str, page_id: str = "") -> dict:
        fields = {"pageId": page_id} if page_id else {}
        response = httpx.post(
            f"{self.base_url}/api/files/upload",
            headers=self._headers(),
            data=fields,
            files={"file": (filename, content, mime)},
            timeout=120,
        )
        response.raise_for_status()
        body = response.json()
        return body.get("data", body)

    def create_empty_page(self, space_id: str, title: str) -> dict:
        response = httpx.post(
            f"{self.base_url}/api/pages/create",
            headers=self._headers(),
            json={"spaceId": space_id, "title": title, "content": ""},
            timeout=30,
        )
        response.raise_for_status()
        body = response.json()
        return body.get("data", body)

    def update_page_markdown(self, page_id: str, markdown: str) -> dict:
        response = httpx.post(
            f"{self.base_url}/api/pages/update",
            headers=self._headers(),
            json={
                "pageId": page_id,
                "content": markdown,
                "format": "markdown",
                "operation": "replace",
            },
            timeout=60,
        )
        response.raise_for_status()
        body = response.json()
        return body.get("data", body)

    def get_page(self, page_id: str) -> dict:
        response = httpx.post(
            f"{self.base_url}/api/pages/info",
            headers=self._headers(),
            json={"pageId": page_id, "format": "markdown"},
            timeout=30,
        )
        response.raise_for_status()
        body = response.json()
        return body.get("data", body)

    def get_page_tree(self, page_id: str) -> dict:
        response = httpx.post(
            f"{self.base_url}/api/pages/info",
            headers=self._headers(),
            json={"pageId": page_id},
            timeout=30,
        )
        response.raise_for_status()
        body = response.json()
        page = body.get("data", body)
        return page.get("content", {})
