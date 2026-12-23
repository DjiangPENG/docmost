import time

import jwt
import pytest
from fastapi.testclient import TestClient

from app.auth import AuthError, authenticate_token, map_docmost_role
from app.agent.tools import (
    READ_TOOL_NAMES,
    ToolPermissionError,
    ToolRegistry,
    tools_for_role,
)
from app.config import Settings
from app.main import create_app

SECRET = "test-secret-with-at-least-32-characters"


def make_token(sub="u1", workspace_id="w1", email="u1@example.com", type_="access"):
    now = int(time.time())
    payload = {
        "sub": sub,
        "email": email,
        "workspaceId": workspace_id,
        "type": type_,
        "iss": "Docmost",
        "iat": now,
        "exp": now + 3600,
    }
    return jwt.encode(payload, SECRET, algorithm="HS256")


def test_role_mapping():
    assert map_docmost_role("owner") == "admin"
    assert map_docmost_role("admin") == "admin"
    assert map_docmost_role("member") == "user"
    with pytest.raises(AuthError):
        map_docmost_role("guest")


def test_authenticate_token_roles():
    token = make_token()
    admin = authenticate_token(
        token, SECRET, role_resolver=lambda uid, wid: "owner"
    )
    assert admin.role == "admin" and admin.is_admin
    user = authenticate_token(
        token, SECRET, role_resolver=lambda uid, wid: "member"
    )
    assert user.role == "user" and not user.is_admin


def test_non_workspace_member_rejected():
    token = make_token(workspace_id="other")

    def resolver(uid, wid):
        raise AuthError("User is not a member of the workspace")

    with pytest.raises(AuthError):
        authenticate_token(token, SECRET, role_resolver=resolver)


def test_tool_assembly_by_role():
    assert tools_for_role("user") == list(READ_TOOL_NAMES)
    assert len(tools_for_role("user")) == 6
    admin_tools = tools_for_role("admin")
    assert len(admin_tools) == 10
    assert set(READ_TOOL_NAMES).issubset(admin_tools)
    with pytest.raises(ToolPermissionError):
        tools_for_role("guest")


def test_tool_registry_blocks_write_for_user():
    registry = ToolRegistry(
        "user",
        handlers={"search_docs": lambda: "ok", "create_page": lambda: "created"},
    )
    assert registry.execute("search_docs") == "ok"
    assert len(registry.specs()) == 6
    with pytest.raises(ToolPermissionError):
        registry.execute("create_page")


def test_health_and_auth_endpoints():
    app = create_app(
        settings=Settings(app_secret=SECRET, database_url=""),
        role_resolver=lambda uid, wid: "member" if wid == "w1" else "missing",
    )
    client = TestClient(app)
    resp = client.get("/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert "index" in body

    assert client.get("/ai/me").status_code == 401

    token = make_token()
    resp = client.get("/ai/me", cookies={"authToken": token})
    assert resp.status_code == 200
    assert resp.json()["role"] == "user"

    resp = client.get("/ai/me", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 200
