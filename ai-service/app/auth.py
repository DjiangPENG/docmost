from dataclasses import dataclass
from typing import Callable

import jwt
import psycopg
from fastapi import HTTPException, Request, status

ADMIN_ROLES = {"owner", "admin"}


@dataclass(frozen=True)
class AuthUser:
    user_id: str
    email: str
    workspace_id: str
    role: str

    @property
    def is_admin(self) -> bool:
        return self.role == "admin"


class AuthError(Exception):
    pass


def map_docmost_role(role: str | None) -> str:
    if role in ADMIN_ROLES:
        return "admin"
    if role == "member":
        return "user"
    raise AuthError(f"Unsupported workspace role: {role}")


def decode_access_token(token: str, secret: str) -> dict:
    if not secret:
        raise AuthError("APP_SECRET is not configured")
    try:
        payload = jwt.decode(
            token,
            secret,
            algorithms=["HS256"],
            issuer="Docmost",
            options={"require": ["sub", "workspaceId", "type"]},
        )
    except jwt.PyJWTError as exc:
        raise AuthError(str(exc)) from exc
    if payload.get("type") != "access":
        raise AuthError("Invalid token type")
    return payload


def resolve_role_from_db(
    user_id: str, workspace_id: str, database_url: str
) -> str:
    if not database_url:
        raise AuthError("DATABASE_URL is not configured")
    with psycopg.connect(database_url) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT role FROM users WHERE id = %s AND workspace_id = %s",
                (user_id, workspace_id),
            )
            row = cur.fetchone()
    if not row:
        raise AuthError("User is not a member of the workspace")
    return map_docmost_role(row[0])


def authenticate_token(
    token: str,
    secret: str,
    database_url: str = "",
    role_resolver: Callable[[str, str], str] | None = None,
) -> AuthUser:
    payload = decode_access_token(token, secret)
    user_id = payload["sub"]
    workspace_id = payload["workspaceId"]
    if role_resolver is not None:
        role = map_docmost_role(role_resolver(user_id, workspace_id))
    else:
        role = resolve_role_from_db(user_id, workspace_id, database_url)
    return AuthUser(
        user_id=user_id,
        email=payload.get("email", ""),
        workspace_id=workspace_id,
        role=role,
    )


def extract_token_from_request(request: Request) -> str | None:
    cookie_token = request.cookies.get("authToken")
    if cookie_token:
        return cookie_token
    header = request.headers.get("authorization", "")
    if header.lower().startswith("bearer "):
        return header[7:].strip()
    return None


async def get_current_user(request: Request) -> AuthUser:
    token = extract_token_from_request(request)
    if not token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required",
        )
    settings = request.app.state.settings
    resolver = getattr(request.app.state, "role_resolver", None)
    try:
        return authenticate_token(
            token,
            secret=settings.app_secret,
            database_url=settings.database_url,
            role_resolver=resolver,
        )
    except AuthError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=str(exc),
        ) from exc
