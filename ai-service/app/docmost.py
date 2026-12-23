import httpx


class DocmostApiError(RuntimeError):
    def __init__(self, message: str, status_code: int = 502):
        super().__init__(message)
        self.status_code = status_code


def _headers(token: str) -> dict:
    return {
        "accept": "application/json",
        "authorization": f"Bearer {token}",
        "cookie": f"authToken={token}",
    }


def _unwrap(response: httpx.Response):
    if response.status_code in (401, 403):
        raise DocmostApiError(
            f"Docmost permission denied (HTTP {response.status_code})",
            response.status_code,
        )
    if response.status_code == 404:
        raise DocmostApiError("Docmost page not found", 404)
    if response.status_code >= 400:
        raise DocmostApiError(
            f"Docmost API error HTTP {response.status_code}: {response.text[:200]}",
            response.status_code,
        )
    data = response.json()
    return data.get("data", data)


def read_page(
    base_url: str,
    token: str,
    page_id: str,
    format: str = "markdown",
    timeout: float = 20.0,
) -> dict:
    payload = {"pageId": page_id}
    if format:
        payload["format"] = format
    response = httpx.post(
        f"{base_url.rstrip('/')}/api/pages/info",
        headers=_headers(token),
        json=payload,
        timeout=timeout,
    )
    return _unwrap(response)


def update_page(
    base_url: str,
    token: str,
    page_id: str,
    content: str,
    operation: str = "replace",
    title: str | None = None,
    timeout: float = 60.0,
) -> dict:
    payload = {
        "pageId": page_id,
        "content": content,
        "format": "markdown",
        "operation": operation,
    }
    if title is not None:
        payload["title"] = title
    response = httpx.post(
        f"{base_url.rstrip('/')}/api/pages/update",
        headers=_headers(token),
        json=payload,
        timeout=timeout,
    )
    return _unwrap(response)


def upload_attachment(
    base_url: str,
    token: str,
    filename: str,
    data: bytes,
    page_id: str = "",
    timeout: float = 120.0,
    attachment_type: str = "",
) -> dict:
    form = {}
    if page_id:
        form["pageId"] = page_id
    if attachment_type:
        form["type"] = attachment_type
    response = httpx.post(
        f"{base_url.rstrip('/')}/api/files/upload",
        headers=_headers(token),
        data=form,
        files={"file": (filename, data)},
        timeout=timeout,
    )
    return _unwrap(response)
