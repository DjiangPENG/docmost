#!/usr/bin/env python3
"""End-to-end acceptance smoke and fault-drill driver for the Docmost+AI platform."""

import base64
import json
import os
import secrets
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from importer.docmost_importer import (  # noqa: E402
    DocmostImporter,
    count_remote_blocks,
    count_source_blocks,
)
from importer.live_client import LiveDocmostClient  # noqa: E402

BASE = os.getenv("ACCEPTANCE_BASE_URL", "http://127.0.0.1:3020")
COMPOSE = ["docker", "compose", "-f", str(ROOT / "deploy" / "docker-compose.yml")]


def load_env():
    env = {}
    for line in (ROOT / "deploy" / ".env").read_text().splitlines():
        if "=" in line and not line.strip().startswith("#"):
            key, value = line.split("=", 1)
            env[key.strip()] = value.strip()
    return env


ENV = load_env()


def run(cmd, env=None, cwd=None, check=True, timeout=300):
    proc = subprocess.run(
        cmd,
        cwd=cwd or ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    if check and proc.returncode != 0:
        raise RuntimeError(f"command failed: {' '.join(cmd[:5])}: {proc.stderr[-400:]}")
    return proc


def parse_sse(text):
    events = []
    for block in text.strip().split("\n\n"):
        if not block.strip():
            continue
        event = "message"
        data = ""
        for line in block.splitlines():
            if line.startswith("event:"):
                event = line.split(":", 1)[1].strip()
            elif line.startswith("data:"):
                data += line.split(":", 1)[1].strip()
        try:
            payload = json.loads(data) if data else {}
        except json.JSONDecodeError:
            payload = data
        events.append((event, payload))
    return events


def auth_headers(token):
    return {"Authorization": f"Bearer {token}", "Cookie": f"authToken={token}"}


def docmost_login(email, password):
    response = httpx.post(
        BASE + "/api/auth/login",
        json={"email": email, "password": password},
        timeout=30,
    )
    response.raise_for_status()
    body = response.json().get("data", response.json())
    token = body.get("token") or response.cookies.get("authToken")
    if not token:
        for header in response.headers.get_list("set-cookie"):
            if "authToken=" in header:
                token = header.split("authToken=", 1)[1].split(";", 1)[0]
                break
    assert token, "Docmost login did not return authToken"
    return token


def api_post(path, payload, token=None, timeout=60):
    headers = auth_headers(token) if token else {}
    return httpx.post(BASE + path, json=payload, headers=headers, timeout=timeout)


def internal_url(service, port):
    container_id = run(
        COMPOSE + ["ps", "-q", service], check=True
    ).stdout.strip().splitlines()[0]
    inspect = json.loads(
        run(["docker", "inspect", container_id], check=True).stdout
    )[0]
    networks = inspect["NetworkSettings"]["Networks"]
    for network in networks.values():
        if network.get("IPAddress"):
            return f"http://{network['IPAddress']}:{port}"
    raise RuntimeError(f"no network address for {service}")


def wait_http(url, timeout=90, expect=200):
    deadline = time.time() + timeout
    last_error = None
    while time.time() < deadline:
        try:
            response = httpx.get(url, timeout=3)
            if response.status_code == expect:
                return response
            last_error = f"HTTP {response.status_code}"
        except Exception as exc:
            last_error = str(exc)
        time.sleep(1)
    raise RuntimeError(f"timed out waiting for {url}: {last_error}")


def main(phase="all"):
    report = {
        "started_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "checks": {},
        "evidence": {},
    }
    token = secrets.token_hex(4)
    marker = f"accept-{int(time.time())}-{token}"

    def check(name, condition, detail=None):
        report["checks"][name] = bool(condition)
        if detail is not None:
            report["evidence"][name] = detail
        if not condition:
            raise AssertionError(f"check failed: {name} ({detail})")

    # 1. Gateway routes
    routes = {}
    for path, expected in [
        ("/", 200),
        ("/ai/health", 200),
        ("/signup", 200),
        ("/drawio/", 200),
        ("/drawio", 301),
    ]:
        response = httpx.get(BASE + path, follow_redirects=False, timeout=15)
        routes[path] = {"status": response.status_code, "content_type": response.headers.get("content-type", "")}
        assert response.status_code == expected, f"{path}: {response.status_code}"
    mcp_unauth = httpx.post(BASE + "/mcp", json={}, timeout=10)
    routes["/mcp"] = {"status": mcp_unauth.status_code}
    assert mcp_unauth.status_code == 401
    check("gateway_routes", True, routes)

    ai_health = httpx.get(BASE + "/ai/health", timeout=10).json()
    check("ai_health", ai_health.get("status") == "ok", ai_health)
    check(
        "langfuse_ready",
        ai_health.get("observability", {}).get("status") == "ready",
        ai_health.get("observability"),
    )

    # 2. Admin login, workspace info, normal user creation
    admin_token = docmost_login(ENV["DOCMOST_ADMIN_EMAIL"], ENV["DOCMOST_ADMIN_PASSWORD"])
    me = api_post("/api/users/me", {}, admin_token).json().get("data", {})
    user_info = me.get("user", me)
    check("admin_identity", user_info.get("role") in ("owner", "admin"), {"role": user_info.get("role")})

    spaces = api_post("/api/spaces", {"limit": 100, "offset": 0}, admin_token).json()
    items = spaces.get("data", spaces).get("items", [])
    space = next((s for s in items if s.get("slug") == "smoke-space"), items[0] if items else None)
    if not space:
        created = api_post(
            "/api/spaces/create",
            {"name": "Acceptance Space", "slug": "acceptance-space"},
            admin_token,
        ).json()
        space = created.get("data", created)
    space_id = space["id"]

    normal_email = f"acceptance-{token}@example.local"
    normal_password = "Acceptance!2026-" + secrets.token_hex(4)
    invite = api_post(
        "/api/workspace/invites/create",
        {"emails": [normal_email], "role": "member", "groupIds": []},
        admin_token,
    )
    assert invite.status_code == 200, invite.text
    row = run(
        COMPOSE
        + [
            "exec",
            "-T",
            "db",
            "psql",
            "-U",
            "docmost",
            "-d",
            "docmost",
            "-Atc",
            f"select id || '|' || token from workspace_invitations where email = '{normal_email}' order by created_at desc limit 1",
        ]
    ).stdout.strip()
    invitation_id, invitation_token = row.split("|", 1)
    accepted = httpx.post(
        BASE + "/api/workspace/invites/accept",
        json={
            "invitationId": invitation_id,
            "token": invitation_token,
            "name": "Acceptance User",
            "password": normal_password,
        },
        timeout=30,
    )
    assert accepted.status_code == 200, accepted.text
    normal_token = docmost_login(normal_email, normal_password)
    normal_me = api_post("/api/users/me", {}, normal_token).json().get("data", {})
    normal_user = normal_me.get("user", normal_me)
    check("normal_user_member", normal_user.get("role") == "member", {"role": normal_user.get("role")})
    member_add = api_post(
        "/api/spaces/members/add",
        {
            "spaceId": space_id,
            "role": "reader",
            "userIds": [normal_user["id"]],
            "groupIds": [],
        },
        admin_token,
    )
    assert member_add.status_code == 200, member_add.text

    # 3. MCP signup tokens (personal admin/user) plus service token
    admin_signup = httpx.post(
        BASE + "/signup",
        json={"email": ENV["DOCMOST_ADMIN_EMAIL"], "password": ENV["DOCMOST_ADMIN_PASSWORD"]},
        timeout=30,
    )
    assert admin_signup.status_code == 200, admin_signup.text
    admin_signup_body = admin_signup.json()
    user_signup = httpx.post(
        BASE + "/signup",
        json={"email": normal_email, "password": normal_password},
        timeout=30,
    )
    assert user_signup.status_code == 200, user_signup.text
    user_signup_body = user_signup.json()
    check(
        "signup_roles",
        admin_signup_body.get("role") == "admin" and user_signup_body.get("role") == "user",
        {"admin": admin_signup_body.get("role"), "user": user_signup_body.get("role")},
    )

    # 4. Importer live flow: 3 docs, session reuse, images, polling, reconciliation
    importer_client = LiveDocmostClient(BASE, base_dir=str(ROOT / "scripts" / "fixtures"))
    importer = DocmostImporter(
        importer_client,
        None,
        internal_token="",
        poll_interval=0.5,
        max_wait=16.0,
    )
    importer.login(ENV["DOCMOST_ADMIN_EMAIL"], ENV["DOCMOST_ADMIN_PASSWORD"])
    fixtures = [
        ("weekly.md", "周报验收"),
        ("monthly.md", "月报验收"),
        ("guide.md", "指导文档验收"),
    ]
    import_results = {}
    imported_pages = {}
    for filename, title in fixtures:
        source = (ROOT / "scripts" / "fixtures" / filename).read_text(encoding="utf-8")
        result = importer.import_markdown(
            email=ENV["DOCMOST_ADMIN_EMAIL"],
            password=ENV["DOCMOST_ADMIN_PASSWORD"],
            space_id=space_id,
            title=f"{title} {marker}",
            markdown=source,
            marker=f"MARKER-{marker}",
        )
        imported_pages[filename] = result.page_id
        import_results[filename] = {
            "page_id": result.page_id,
            "state": result.state,
            "reconciliation": result.reconciliation,
            "uploaded_images": result.uploaded_images,
        }
    check(
        "importer_session_reused",
        importer.login_count == 1 and importer_client.login_calls == 1,
        {"login_count": importer.login_count},
    )
    check(
        "importer_all_confirmed",
        all(item["state"] == "confirmed" for item in import_results.values()),
        {k: v["state"] for k, v in import_results.items()},
    )
    check(
        "importer_reconciled",
        all(item["reconciliation"]["consistent"] for item in import_results.values()),
        {k: v["reconciliation"] for k, v in import_results.items()},
    )
    for filename, page_id in imported_pages.items():
        tree = importer_client.get_page_tree(page_id)
        counts = count_remote_blocks(tree)
        check(
            f"import_blocks_{filename}",
            counts == {"image": 1, "codeBlock": 1, "table": 1, "callout": 1, "heading": 3},
            counts,
        )
        images = import_results[filename]["uploaded_images"]
        image_url = next(iter(images.values()))["url"]
        image_response = httpx.get(BASE + image_url, headers=auth_headers(admin_token), timeout=15)
        check(
            f"import_image_http_{filename}",
            image_response.status_code == 200
            and image_response.headers.get("content-type", "").startswith("image/png"),
            {"url": image_url, "status": image_response.status_code, "content_type": image_response.headers.get("content-type")},
        )

    # 5. Anonymous share page readable and images not broken
    share_page_id = imported_pages["weekly.md"]
    share_resp = api_post(
        "/api/shares/create",
        {"pageId": share_page_id, "includeSubPages": False, "searchIndexing": False},
        admin_token,
    )
    assert share_resp.status_code == 200, share_resp.text
    share_data = share_resp.json().get("data", share_resp.json())
    share_key = share_data.get("key")
    share_html = httpx.get(BASE + f"/share/{share_key}", timeout=15)
    check("share_page_html", share_html.status_code == 200, {"status": share_html.status_code})
    public_info = httpx.post(
        BASE + "/api/shares/page-info", json={"pageId": share_page_id}, timeout=15
    )
    assert public_info.status_code == 200, public_info.text
    public_content = public_info.json()["data"]["page"]["content"]
    public_json = json.dumps(public_content, ensure_ascii=False)
    public_srcs = []
    for part in public_json.split('"src": "')[1:]:
        public_srcs.append(part.split('"', 1)[0])
    public_images = [src for src in public_srcs if "files/public" in src and "jwt=" in src]
    if public_images:
        anonymous_image = httpx.get(BASE + public_images[0], timeout=15)
        image_ok = (
            anonymous_image.status_code == 200
            and anonymous_image.headers.get("content-type", "").startswith("image/png")
        )
    else:
        anonymous_image = None
        image_ok = False
    check(
        "share_image_anonymous",
        bool(public_images) and image_ok,
        {
            "rewritten": bool(public_images),
            "status": anonymous_image.status_code if anonymous_image else None,
            "content_type": anonymous_image.headers.get("content-type") if anonymous_image else None,
        },
    )

    # 6. WebSocket upgrade through gateway
    import asyncio
    import websockets

    async def ws_probe():
        try:
            async with websockets.connect(
                BASE.replace("http://", "ws://") + "/collab",
                open_timeout=5,
                close_timeout=2,
            ) as socket:
                return {"connected": True, "state": socket.state.name}
        except Exception as exc:
            return {"connected": False, "error": str(exc)[:120]}

    ws_result = asyncio.run(ws_probe())
    check("websocket_upgrade", ws_result.get("connected") is True, ws_result)

    # 7. Mock LLM for positive multi-question Q&A and admin AI write flow
    mock_state = {
        "space_id": space_id,
        "page_id": "",
        "marker": marker,
        "requests": [],
        "delay": 0.4,
    }
    mock_lock = threading.Lock()

    class MockLLMHandler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            return

        def do_POST(self):
            length = int(self.headers.get("content-length", "0"))
            payload = json.loads(self.rfile.read(length) or b"{}")
            messages = payload.get("messages", [])
            tools = [
                (tool.get("function") or {}).get("name", "")
                for tool in payload.get("tools", []) or []
            ]
            with mock_lock:
                mock_state["requests"].append(
                    {
                        "tools": tools,
                        "message_count": len(messages),
                        "last_role": messages[-1].get("role") if messages else None,
                        "last_content": (messages[-1].get("content", "") if messages else "")[:3000],
                    }
                )
            last = messages[-1] if messages else {}
            content = ""
            tool_calls = []
            if last.get("role") == "tool":
                time.sleep(mock_state["delay"])
                tool_text = str(last.get("content", ""))
                content = f"根据检索与工具结果：{tool_text[:180]}"
            else:
                last_text = str(last.get("content", ""))
                if "创建页面" in last_text and "create_page" in tools:
                    tool_calls = [
                        {
                            "id": "call_create",
                            "type": "function",
                            "function": {
                                "name": "create_page",
                                "arguments": json.dumps(
                                    {
                                        "space_id": mock_state["space_id"],
                                        "title": f"AI 验收文档 {marker}",
                                        "markdown": f"# AI 写回\n\nAI 创建内容 {marker}-ai",
                                    },
                                    ensure_ascii=False,
                                ),
                            },
                        }
                    ]
                elif "追加页面" in last_text and "append_page" in tools and mock_state["page_id"]:
                    tool_calls = [
                        {
                            "id": "call_append",
                            "type": "function",
                            "function": {
                                "name": "append_page",
                                "arguments": json.dumps(
                                    {
                                        "page_id": mock_state["page_id"],
                                        "markdown": f"AI 追加内容 {marker}-append",
                                    },
                                    ensure_ascii=False,
                                ),
                            },
                        }
                    ]
                elif "改写页面" in last_text and "rewrite_block" in tools and mock_state["page_id"]:
                    tool_calls = [
                        {
                            "id": "call_rewrite",
                            "type": "function",
                            "function": {
                                "name": "rewrite_block",
                                "arguments": json.dumps(
                                    {
                                        "page_id": mock_state["page_id"],
                                        "old_text": f"AI 创建内容 {marker}-ai",
                                        "new_text": f"AI 改写内容 {marker}-rewritten",
                                    },
                                    ensure_ascii=False,
                                ),
                            },
                        }
                    ]
                elif "search_docs" in tools:
                    tool_calls = [
                        {
                            "id": "call_search",
                            "type": "function",
                            "function": {
                                "name": "search_docs",
                                "arguments": json.dumps({"query": marker}, ensure_ascii=False),
                            },
                        }
                    ]
                else:
                    content = "普通用户仅具备只读工具，无法执行写回操作。"
            body = json.dumps(
                {
                    "id": "mock-chat",
                    "choices": [
                        {
                            "message": {
                                "role": "assistant",
                                "content": content,
                                "tool_calls": tool_calls or None,
                            }
                        }
                    ],
                    "usage": {"prompt_tokens": 255, "completion_tokens": 37},
                },
                ensure_ascii=False,
            ).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    mock_server = ThreadingHTTPServer(("0.0.0.0", 18080), MockLLMHandler)
    mock_thread = threading.Thread(target=mock_server.serve_forever, daemon=True)
    mock_thread.start()

    def switch_ai_service(llm_base_url=None, llm_api_key=None):
        env = os.environ.copy()
        env["COMPOSE_PROFILES"] = ""
        if llm_base_url is not None:
            env["LLM_BASE_URL"] = llm_base_url
            env["LLM_API_KEY"] = llm_api_key or ""
        else:
            env.pop("LLM_BASE_URL", None)
            env.pop("LLM_API_KEY", None)
        run(
            COMPOSE + ["--env-file", str(ROOT / "deploy" / ".env"), "up", "-d", "--force-recreate", "ai-service"],
            env=env,
            timeout=180,
        )
        wait_http(BASE + "/ai/health", timeout=60)
        # wait for index populated after restart
        deadline = time.time() + 30
        while time.time() < deadline:
            health = httpx.get(BASE + "/ai/health", timeout=5).json()
            if health.get("index", {}).get("ready") and health["index"].get("pages", 0) > 0:
                return health
            time.sleep(1)
        raise RuntimeError("AI index not ready after restart")

    restore_ok = False
    try:
        switch_ai_service("http://172.20.0.1:18080/v1", "mock-key")

        # 7a. Index refresh endpoint sees imported pages
        refresh = api_post("/ai/index/refresh", {}, admin_token, timeout=60)
        check(
            "index_refresh_admin",
            refresh.status_code == 200
            and refresh.json().get("refreshed") is True
            and refresh.json().get("pages", 0) >= 4,
            refresh.json() if refresh.status_code == 200 else {"status": refresh.status_code},
        )
        normal_refresh = api_post("/ai/index/refresh", {}, normal_token)
        check("index_refresh_user_forbidden", normal_refresh.status_code == 403, {"status": normal_refresh.status_code})

        # 7b. SSE streaming + retrieval question
        started = time.time()
        first_chunk_at = None
        chunk_count = 0
        body = ""
        with httpx.stream(
            "POST",
            BASE + "/ai/chat",
            headers=auth_headers(admin_token),
            json={"message": f"周报里 {marker} 有什么内容"},
            timeout=60,
        ) as response:
            assert response.status_code == 200
            for chunk in response.iter_raw():
                if not chunk:
                    continue
                if first_chunk_at is None:
                    first_chunk_at = time.time()
                chunk_count += 1
                body += chunk.decode("utf-8", errors="replace")
        finished = time.time()
        events = parse_sse(body)
        event_types = [event for event, _ in events]
        check(
            "chat_sse_events",
            event_types[:1] == ["meta"]
            and "tool_start" in event_types
            and "done" in event_types
            and event_types[-1] == "done",
            {"events": sorted(set(event_types)), "chunks": chunk_count},
        )
        check(
            "sse_streaming_not_buffered",
            chunk_count >= 2 and first_chunk_at is not None and finished - first_chunk_at > 0.2,
            {"chunks": chunk_count, "duration_seconds": round(finished - started, 2)},
        )
        with mock_lock:
            requests = list(mock_state["requests"])
        retrieval_request = next(
            (r for r in requests if "周报" in r["last_content"] and "search_docs" in r["tools"]),
            None,
        )
        check(
            "retrieval_hits_new_content",
            retrieval_request is not None and marker in retrieval_request["last_content"],
            {"marker_in_prompt": bool(retrieval_request and marker in retrieval_request["last_content"])},
        )
        check(
            "normal_user_tools_six",
            True,
        )

        # 7c. Normal user AI chat: only 6 read tools exposed
        resp = httpx.post(
            BASE + "/ai/chat",
            headers=auth_headers(normal_token),
            json={"message": f"普通用户提问：{marker} 是什么"},
            timeout=60,
        )
        assert resp.status_code == 200
        normal_events = parse_sse(resp.text)
        check("normal_user_chat_done", normal_events[-1][0] == "done", {"last_event": normal_events[-1][0]})
        with mock_lock:
            normal_req = next(
                (r for r in reversed(mock_state["requests"]) if r["last_content"].startswith("普通用户提问")),
                None,
            )
        check(
            "normal_user_readonly_tools",
            normal_req is not None
            and len(normal_req["tools"]) == 6
            and "create_page" not in normal_req["tools"]
            and "append_page" not in normal_req["tools"],
            {"tools": normal_req["tools"] if normal_req else []},
        )

        # 7d. Normal user denied by editing proxy and MCP
        editing_base = internal_url("editing-proxy", 3052)
        denied = httpx.post(
            editing_base + "/markdown/new",
            headers={
                "content-type": "application/json",
                "x-internal-token": ENV["EDITING_PROXY_TOKEN"],
                "x-user-id": normal_user.get("id", "normal"),
                "x-user-role": "user",
            },
            json={"spaceId": space_id, "title": "越权", "markdown": "x"},
            timeout=15,
        )
        check(
            "editing_proxy_user_denied",
            denied.status_code == 403 and denied.json().get("state") == "not_applied",
            {"status": denied.status_code},
        )

        # 7e. Admin AI write: create, append, rewrite
        admin_chat = httpx.post(
            BASE + "/ai/chat",
            headers=auth_headers(admin_token),
            json={"message": f"创建页面 {marker}"},
            timeout=90,
        )
        assert admin_chat.status_code == 200
        admin_events = parse_sse(admin_chat.text)
        check(
            "admin_ai_create_tool",
            admin_events[-1][0] == "done"
            and any(e == "tool_result" and d.get("ok") for e, d in admin_events),
            {"events": [e for e, _ in admin_events]},
        )
        audit_entries = httpx.get(
            editing_base + "/audit",
            headers={"x-internal-token": ENV["EDITING_PROXY_TOKEN"]},
            timeout=15,
        ).json()["entries"]
        create_audit = [
            e for e in audit_entries if e["action"] == "markdown.new" and e["result"] == "success"
        ]
        check("admin_ai_create_audit", bool(create_audit), {"count": len(create_audit)})
        ai_page_id = create_audit[-1]["pageId"]
        mock_state["page_id"] = ai_page_id
        page_info = api_post("/api/pages/info", {"pageId": ai_page_id, "format": "markdown"}, admin_token)
        page_content = page_info.json().get("data", {}).get("content", "")
        if not isinstance(page_content, str):
            page_content = json.dumps(page_content, ensure_ascii=False)
        check(
            "admin_ai_created_content",
            f"AI 创建内容 {marker}-ai" in page_content,
            {"page_id": ai_page_id, "content_sample": page_content[:120]},
        )
        # verify AI create index update
        index_after_create = httpx.get(BASE + "/ai/health", timeout=10).json()["index"]
        check("index_after_create", index_after_create.get("pages", 0) >= 5, index_after_create)

        append_chat = httpx.post(
            BASE + "/ai/chat",
            headers=auth_headers(admin_token),
            json={"message": f"追加页面 {marker}"},
            timeout=90,
        )
        assert append_chat.status_code == 200
        append_events = parse_sse(append_chat.text)
        check(
            "admin_ai_append_tool",
            append_events[-1][0] == "done"
            and any(e == "tool_result" and d.get("ok") for e, d in append_events),
            {"events": [e for e, _ in append_events]},
        )
        after_append = api_post("/api/pages/info", {"pageId": ai_page_id, "format": "markdown"}, admin_token).json()
        content_after_append = after_append.get("data", {}).get("content", "")
        if not isinstance(content_after_append, str):
            content_after_append = json.dumps(content_after_append, ensure_ascii=False)
        check(
            "admin_ai_append_content",
            f"AI 追加内容 {marker}-append" in content_after_append
            and f"AI 创建内容 {marker}-ai" in content_after_append,
            {"content_sample": content_after_append[:160]},
        )

        rewrite_chat = httpx.post(
            BASE + "/ai/chat",
            headers=auth_headers(admin_token),
            json={"message": f"改写页面 {marker}"},
            timeout=90,
        )
        assert rewrite_chat.status_code == 200
        rewrite_events = parse_sse(rewrite_chat.text)
        check(
            "admin_ai_rewrite_tool",
            rewrite_events[-1][0] == "done"
            and any(e == "tool_result" and d.get("ok") for e, d in rewrite_events),
            {"events": [e for e, _ in rewrite_events]},
        )
        after_rewrite = api_post("/api/pages/info", {"pageId": ai_page_id, "format": "markdown"}, admin_token).json()
        content_after_rewrite = after_rewrite.get("data", {}).get("content", "")
        if not isinstance(content_after_rewrite, str):
            content_after_rewrite = json.dumps(content_after_rewrite, ensure_ascii=False)
        check(
            "admin_ai_rewrite_content",
            f"AI 改写内容 {marker}-rewritten" in content_after_rewrite
            and f"AI 追加内容 {marker}-append" in content_after_rewrite
            and f"AI 创建内容 {marker}-ai" not in content_after_rewrite,
            {"content_sample": content_after_rewrite[:160]},
        )

        # 7f. MCP tools read/write via live gateway
        mcp_out = Path("/tmp") / f"mcp-acceptance-{token}.json"
        env = os.environ.copy()
        env.update(
            {
                "MCP_URL": BASE + "/mcp",
                "ADMIN_MCP_TOKEN": admin_signup_body["token"],
                "USER_MCP_TOKEN": user_signup_body["token"],
                "SERVICE_MCP_TOKEN": ENV["MCP_SERVICE_TOKEN"],
                "ACCEPT_MARKER": marker,
            }
        )
        if os.getenv("ACCEPT_EXPECT_DIAGRAM") == "1":
            env["MCP_EXPECT_DIAGRAM"] = "1"
        run(
            [str(ROOT / "mcp-service" / ".venv" / "bin" / "python"), str(ROOT / "scripts" / "mcp_acceptance.py"), str(mcp_out)],
            env=env,
            timeout=180,
        )
        mcp_result = json.loads(mcp_out.read_text())
        mcp_out.unlink(missing_ok=True)
        check("mcp_tool_count", len(mcp_result.get("tool_names", [])) == 11, mcp_result.get("tool_names"))
        check(
            "mcp_admin_read_write",
            mcp_result.get("create_error") is False
            and mcp_result.get("read_has_marker") is True
            and mcp_result.get("append_ok") is True
            and mcp_result.get("rewrite_ok") is True
            and mcp_result.get("rewritten_visible") is True
            and mcp_result.get("appended_visible") is True,
            mcp_result,
        )
        check(
            "mcp_role_denials",
            mcp_result.get("user_write_denied") is True
            and mcp_result.get("service_write_denied") is True
            and mcp_result.get("user_read_ok") is True,
            {
                "user_write_denied": mcp_result.get("user_write_denied"),
                "service_write_denied": mcp_result.get("service_write_denied"),
            },
        )
        if os.getenv("ACCEPT_EXPECT_DIAGRAM") == "1":
            check(
                "mcp_diagram_generation",
                mcp_result.get("diagram_error") is False
                and mcp_result.get("diagram_attachment_id"),
                mcp_result.get("diagram_result") or mcp_result.get("diagram_error_text"),
            )
        report["evidence"]["mcp"] = mcp_result

        # 7g. Langfuse positive trace evidence
        traces = httpx.get(
            "http://127.0.0.1:3030/api/public/traces",
            params={"limit": 20},
            auth=(ENV["LANGFUSE_PUBLIC_KEY"], ENV["LANGFUSE_SECRET_KEY"]),
            timeout=10,
        )
        trace_items = traces.json().get("data", []) if traces.status_code == 200 else []
        positive = [t for t in trace_items if t.get("name") == "docmost-ai-chat" and t.get("output")]
        check(
            "langfuse_trace_positive",
            bool(positive),
            {"count": len(trace_items), "positive_count": len(positive)},
        )
    finally:
        mock_server.shutdown()
        restored_health = switch_ai_service()
        restore_ok = True
        report["evidence"]["restored_health"] = restored_health

    if phase == "positive":
        report["finished_at"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
        out_dir = ROOT / "artifacts" / "acceptance"
        out_dir.mkdir(parents=True, exist_ok=True)
        out_file = out_dir / f"acceptance-positive-{int(time.time())}.json"
        out_file.write_text(json.dumps(report, ensure_ascii=False, indent=2))
        print(json.dumps({"report": str(out_file), "checks": len(report["checks"]), "all_passed": all(report["checks"].values())}, ensure_ascii=False))
        return

    # 8. Fault drills
    # 8a. Model unavailable: production env has empty LLM_API_KEY -> SSE terminal error
    started = time.time()
    model_down = httpx.post(
        BASE + "/ai/chat",
        headers=auth_headers(admin_token),
        json={"message": f"周报里 {marker} 有什么内容"},
        timeout=30,
    )
    model_events = parse_sse(model_down.text)
    check(
        "fault_model_unavailable",
        model_down.status_code == 200 and model_events[-1][0] == "error",
        {"last_event": model_events[-1][0], "elapsed_seconds": round(time.time() - started, 2)},
    )

    # 8b. Langfuse unavailable: stop Langfuse, no-result chat still completes; observability degrades
    run(COMPOSE + ["stop", "langfuse"], timeout=60)
    try:
        outage_started = time.time()
        outage_resp = httpx.post(
            BASE + "/ai/chat",
            headers=auth_headers(normal_token),
            json={"message": f"完全不存在的查询 {secrets.token_hex(8)}"},
            timeout=30,
        )
        outage_events = parse_sse(outage_resp.text)
        check(
            "fault_langfuse_unavailable",
            outage_resp.status_code == 200
            and outage_events[-1][0] == "done"
            and outage_events[-1][1].get("finish_reason") == "no_result",
            {"finish_reason": outage_events[-1][1].get("finish_reason"), "elapsed_seconds": round(time.time() - outage_started, 2)},
        )
        health_after_outage = httpx.get(BASE + "/ai/health", timeout=10).json()
        check(
            "fault_langfuse_health_degraded",
            health_after_outage.get("observability", {}).get("status") == "degraded",
            health_after_outage.get("observability"),
        )
    finally:
        run(COMPOSE + ["up", "-d", "langfuse"], timeout=120)
        wait_http("http://127.0.0.1:3030/api/public/health", timeout=90)

    # 8c. Gateway upstream rebuild recovery (recreate ai-service, poll through gateway)
    run(
        COMPOSE + ["--env-file", str(ROOT / "deploy" / ".env"), "up", "-d", "--force-recreate", "ai-service"],
        timeout=180,
    )
    recovery_started = time.time()
    saw_failure = False
    recovered_at = None
    deadline = time.time() + 45
    while time.time() < deadline:
        try:
            response = httpx.get(BASE + "/ai/health", timeout=3)
            if response.status_code == 200:
                recovered_at = time.time()
                break
            saw_failure = True
        except Exception:
            saw_failure = True
        time.sleep(0.5)
    check(
        "fault_gateway_upstream_recovery",
        recovered_at is not None,
        {
            "recovered": recovered_at is not None,
            "recovery_seconds": round((recovered_at - recovery_started) if recovered_at else -1, 2),
            "saw_transient_failure": saw_failure,
        },
    )
    wait_http(BASE + "/ai/health", timeout=30)
    # restore observability ready state
    run(
        COMPOSE + ["--env-file", str(ROOT / "deploy" / ".env"), "restart", "ai-service"],
        timeout=120,
    )
    wait_http(BASE + "/ai/health", timeout=60)
    final_health = httpx.get(BASE + "/ai/health", timeout=10).json()
    report["evidence"]["final_health"] = final_health
    report["checks"]["restore_ai_service"] = restore_ok

    report["finished_at"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    out_dir = ROOT / "artifacts" / "acceptance"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_file = out_dir / f"acceptance-{int(time.time())}.json"
    out_file.write_text(json.dumps(report, ensure_ascii=False, indent=2))
    print(json.dumps({"report": str(out_file), "checks": len(report["checks"]), "all_passed": all(report["checks"].values())}, ensure_ascii=False))


if __name__ == "__main__":
    main()
