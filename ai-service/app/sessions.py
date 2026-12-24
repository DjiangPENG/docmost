import json
import time
import uuid
from dataclasses import dataclass, field
from typing import Protocol

import psycopg

from .agent.tools import WRITE_TOOL_NAMES

MAX_TURNS = 20
RETENTION_DAYS = 90


class SessionNotFound(Exception):
    pass


class SessionAccessError(Exception):
    pass


class SessionConflictError(Exception):
    pass


def prune_messages(messages: list[dict], max_turns: int = MAX_TURNS) -> list[dict]:
    """Keep last N user turns without splitting tool calls from results."""
    user_indices = [i for i, m in enumerate(messages) if m.get("role") == "user"]
    if len(user_indices) <= max_turns:
        return list(messages)
    keep_from = user_indices[-max_turns]
    return list(messages[keep_from:])


def round_contains_write(messages: list[dict]) -> bool:
    """True when the latest user round contains a write tool call."""
    last_user = -1
    for i, message in enumerate(messages):
        if message.get("role") == "user":
            last_user = i
    for message in messages[last_user + 1 :]:
        for call in message.get("tool_calls") or []:
            name = call.get("name") or call.get("function", {}).get("name", "")
            if name in WRITE_TOOL_NAMES:
                return True
    return False


@dataclass
class StoredMessage:
    id: str
    session_id: str
    role: str
    content: str
    reasoning_content: str | None = None
    tool_calls: list = field(default_factory=list)
    tool_call_id: str | None = None
    name: str | None = None
    created_at: float = 0.0

    def to_llm_message(self, include_meta: bool = False) -> dict:
        msg: dict = {"role": self.role, "content": self.content}
        if include_meta:
            msg["id"] = self.id
        if self.reasoning_content:
            msg["reasoning_content"] = self.reasoning_content
        if self.tool_calls:
            msg["tool_calls"] = self.tool_calls
        if self.tool_call_id:
            msg["tool_call_id"] = self.tool_call_id
        if self.name:
            msg["name"] = self.name
        return msg


class SessionLockManager:
    """Rejects concurrent generations for the same session with 409 semantics."""

    def __init__(self):
        self._active: set[str] = set()

    def acquire(self, session_id: str) -> None:
        if session_id in self._active:
            raise SessionConflictError("Session is already generating a response")
        self._active.add(session_id)

    def release(self, session_id: str) -> None:
        self._active.discard(session_id)

    def is_active(self, session_id: str) -> bool:
        return session_id in self._active


@dataclass
class SessionRecord:
    id: str
    user_id: str
    workspace_id: str
    title: str
    created_at: float
    updated_at: float


class SessionStore(Protocol):
    def create_session(self, user_id: str, workspace_id: str, title: str = "") -> SessionRecord: ...
    def list_sessions(self, user_id: str) -> list[SessionRecord]: ...
    def get_session(self, session_id: str, user_id: str) -> SessionRecord: ...
    def add_message(self, session_id: str, message: dict) -> StoredMessage: ...
    def get_messages(self, session_id: str, user_id: str, include_meta: bool = False) -> list[dict]: ...
    def set_feedback(self, user_id: str, message_id: str, value: str) -> None: ...
    def get_feedback(self, user_id: str, message_id: str) -> str | None: ...
    def cleanup_expired(self, days: int = RETENTION_DAYS, now: float | None = None) -> int: ...
    def save_turn(self, session_id: str, messages: list[dict]) -> None: ...


class MemorySessionStore:
    def __init__(self):
        self.sessions: dict[str, SessionRecord] = {}
        self.messages: dict[str, list[StoredMessage]] = {}
        self.feedback: dict[tuple[str, str], str] = {}

    def create_session(self, user_id: str, workspace_id: str, title: str = "") -> SessionRecord:
        now = time.time()
        record = SessionRecord(
            id=str(uuid.uuid4()),
            user_id=user_id,
            workspace_id=workspace_id,
            title=title,
            created_at=now,
            updated_at=now,
        )
        self.sessions[record.id] = record
        self.messages[record.id] = []
        return record

    def list_sessions(self, user_id: str) -> list[SessionRecord]:
        return sorted(
            (s for s in self.sessions.values() if s.user_id == user_id),
            key=lambda s: s.updated_at,
            reverse=True,
        )

    def get_session(self, session_id: str, user_id: str) -> SessionRecord:
        record = self.sessions.get(session_id)
        if not record:
            raise SessionNotFound(session_id)
        if record.user_id != user_id:
            raise SessionAccessError(session_id)
        return record

    def add_message(self, session_id: str, message: dict) -> StoredMessage:
        stored = StoredMessage(
            id=str(uuid.uuid4()),
            session_id=session_id,
            role=message.get("role", "user"),
            content=message.get("content", ""),
            reasoning_content=message.get("reasoning_content"),
            tool_calls=message.get("tool_calls") or [],
            tool_call_id=message.get("tool_call_id"),
            name=message.get("name"),
            created_at=time.time(),
        )
        self.messages.setdefault(session_id, []).append(stored)
        if session_id in self.sessions:
            self.sessions[session_id].updated_at = stored.created_at
        return stored

    def get_messages(
        self, session_id: str, user_id: str, include_meta: bool = False
    ) -> list[dict]:
        self.get_session(session_id, user_id)
        stored = self.messages.get(session_id, [])
        pruned = prune_messages(
            [m.to_llm_message(include_meta=include_meta) for m in stored]
        )
        return pruned

    def save_turn(self, session_id: str, messages: list[dict]) -> None:
        for message in messages:
            self.add_message(session_id, message)

    def set_feedback(self, user_id: str, message_id: str, value: str) -> None:
        self.feedback[(user_id, message_id)] = value

    def get_feedback(self, user_id: str, message_id: str) -> str | None:
        return self.feedback.get((user_id, message_id))

    def cleanup_expired(self, days: int = RETENTION_DAYS, now: float | None = None) -> int:
        current = time.time() if now is None else now
        cutoff = current - days * 86400
        removed = 0
        for session_id, messages in list(self.messages.items()):
            kept = [m for m in messages if m.created_at >= cutoff]
            removed += len(messages) - len(kept)
            self.messages[session_id] = kept
        return removed


class PostgresSessionStore:
    """PostgreSQL-backed session/message/feedback store."""

    def __init__(self, database_url: str):
        self.database_url = database_url

    def _connect(self):
        return psycopg.connect(self.database_url)

    def ensure_schema(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS ai_sessions (
                    id uuid PRIMARY KEY,
                    user_id text NOT NULL,
                    workspace_id text NOT NULL,
                    title text NOT NULL DEFAULT '',
                    created_at double precision NOT NULL,
                    updated_at double precision NOT NULL
                );
                CREATE TABLE IF NOT EXISTS ai_messages (
                    id uuid PRIMARY KEY,
                    session_id uuid NOT NULL REFERENCES ai_sessions(id) ON DELETE CASCADE,
                    role text NOT NULL,
                    content text NOT NULL DEFAULT '',
                    reasoning_content text,
                    tool_calls jsonb NOT NULL DEFAULT '[]'::jsonb,
                    tool_call_id text,
                    name text,
                    created_at double precision NOT NULL
                );
                CREATE TABLE IF NOT EXISTS ai_feedback (
                    user_id text NOT NULL,
                    message_id uuid NOT NULL,
                    value text NOT NULL,
                    updated_at double precision NOT NULL,
                    PRIMARY KEY (user_id, message_id)
                );
                """
            )
            conn.commit()

    def create_session(self, user_id: str, workspace_id: str, title: str = "") -> SessionRecord:
        now = time.time()
        record = SessionRecord(str(uuid.uuid4()), user_id, workspace_id, title, now, now)
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO ai_sessions (id, user_id, workspace_id, title, created_at, updated_at) VALUES (%s,%s,%s,%s,%s,%s)",
                (record.id, record.user_id, record.workspace_id, record.title, now, now),
            )
            conn.commit()
        return record

    def list_sessions(self, user_id: str) -> list[SessionRecord]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT id, user_id, workspace_id, title, created_at, updated_at FROM ai_sessions WHERE user_id=%s ORDER BY updated_at DESC",
                (user_id,),
            ).fetchall()
        return [SessionRecord(str(r[0]), r[1], r[2], r[3], r[4], r[5]) for r in rows]

    def get_session(self, session_id: str, user_id: str) -> SessionRecord:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT id, user_id, workspace_id, title, created_at, updated_at FROM ai_sessions WHERE id=%s",
                (session_id,),
            ).fetchone()
        if not row:
            raise SessionNotFound(session_id)
        record = SessionRecord(str(row[0]), row[1], row[2], row[3], row[4], row[5])
        if record.user_id != user_id:
            raise SessionAccessError(session_id)
        return record

    def add_message(self, session_id: str, message: dict) -> StoredMessage:
        stored = StoredMessage(
            id=str(uuid.uuid4()),
            session_id=session_id,
            role=message.get("role", "user"),
            content=message.get("content", ""),
            reasoning_content=message.get("reasoning_content"),
            tool_calls=message.get("tool_calls") or [],
            tool_call_id=message.get("tool_call_id"),
            name=message.get("name"),
            created_at=time.time(),
        )
        with self._connect() as conn:
            conn.execute(
                """INSERT INTO ai_messages (id, session_id, role, content, reasoning_content, tool_calls, tool_call_id, name, created_at)
                   VALUES (%s,%s,%s,%s,%s,%s::jsonb,%s,%s,%s)""",
                (
                    stored.id,
                    session_id,
                    stored.role,
                    stored.content,
                    stored.reasoning_content,
                    json.dumps(stored.tool_calls, ensure_ascii=False),
                    stored.tool_call_id,
                    stored.name,
                    stored.created_at,
                ),
            )
            conn.execute(
                "UPDATE ai_sessions SET updated_at=%s WHERE id=%s",
                (stored.created_at, session_id),
            )
            conn.commit()
        return stored

    def get_messages(
        self, session_id: str, user_id: str, include_meta: bool = False
    ) -> list[dict]:
        self.get_session(session_id, user_id)
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT role, content, reasoning_content, tool_calls, tool_call_id, name, id FROM ai_messages WHERE session_id=%s ORDER BY created_at, id",
                (session_id,),
            ).fetchall()
        messages = []
        for role, content, reasoning, tool_calls, tool_call_id, name, message_id in rows:
            msg = {"role": role, "content": content}
            if include_meta and message_id:
                msg["id"] = str(message_id)
            if reasoning:
                msg["reasoning_content"] = reasoning
            if tool_calls:
                msg["tool_calls"] = tool_calls
            if tool_call_id:
                msg["tool_call_id"] = tool_call_id
            if name:
                msg["name"] = name
            messages.append(msg)
        return prune_messages(messages)

    def save_turn(self, session_id: str, messages: list[dict]) -> None:
        for message in messages:
            self.add_message(session_id, message)

    def set_feedback(self, user_id: str, message_id: str, value: str) -> None:
        with self._connect() as conn:
            conn.execute(
                """INSERT INTO ai_feedback (user_id, message_id, value, updated_at) VALUES (%s,%s,%s,%s)
                   ON CONFLICT (user_id, message_id) DO UPDATE SET value=EXCLUDED.value, updated_at=EXCLUDED.updated_at""",
                (user_id, message_id, value, time.time()),
            )
            conn.commit()

    def get_feedback(self, user_id: str, message_id: str) -> str | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT value FROM ai_feedback WHERE user_id=%s AND message_id=%s",
                (user_id, message_id),
            ).fetchone()
        return row[0] if row else None

    def cleanup_expired(self, days: int = RETENTION_DAYS, now: float | None = None) -> int:
        current = time.time() if now is None else now
        cutoff = current - days * 86400
        with self._connect() as conn:
            result = conn.execute(
                "DELETE FROM ai_messages WHERE created_at < %s", (cutoff,)
            )
            conn.commit()
            return result.rowcount
