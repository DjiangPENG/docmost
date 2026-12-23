import base64
import hashlib
import json
import os
import secrets
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken

SERVICE = "service"
TEAM_READONLY = "team_readonly"
PERSONAL = "personal"

TEAM_READONLY_TTL = 180 * 86400
PERSONAL_TTL = 30 * 86400


class TokenError(Exception):
    pass


class McpConfigError(TokenError):
    pass


@dataclass
class TokenRecord:
    token_id: str
    name: str
    kind: str
    expires_at: float | None
    created_at: float
    user_id: str = ""
    email: str = ""
    role: str = "user"
    credentials_enc: str = ""
    session_enc: str = ""
    revoked: bool = False

    def public_dict(self) -> dict:
        return {
            "id": self.token_id,
            "name": self.name,
            "kind": self.kind,
            "expires_at": self.expires_at,
            "role": self.role,
            "email": self.email,
            "revoked": self.revoked,
        }


def token_hash(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def token_id_for(raw_token: str) -> str:
    return token_hash(raw_token)[:8]


class TokenStore:
    def __init__(self, path: str | Path, secret: str = ""):
        self.path = Path(path)
        self.secret = secret
        self._records: dict[str, dict] = {}
        if self.path.exists():
            data = json.loads(self.path.read_text() or "{}")
            self._records = data.get("tokens", {})

    def _fernet(self) -> Fernet:
        if not self.secret:
            raise TokenError("MCP_TOKEN_SECRET is required to encrypt credentials")
        key = base64.urlsafe_b64encode(hashlib.sha256(self.secret.encode()).digest())
        return Fernet(key)

    def _encrypt(self, value: str) -> str:
        if not value:
            return ""
        return self._fernet().encrypt(value.encode("utf-8")).decode("ascii")

    def _decrypt(self, value: str) -> str:
        if not value:
            return ""
        try:
            return self._fernet().decrypt(value.encode("ascii")).decode("utf-8")
        except InvalidToken as exc:
            raise TokenError("Unable to decrypt stored credentials") from exc

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(self.path.suffix + ".tmp")
        tmp.write_text(json.dumps({"tokens": self._records}, ensure_ascii=False, indent=2))
        os.chmod(tmp, 0o600)
        tmp.replace(self.path)

    def _hash_index(self, raw_token: str) -> str | None:
        digest = token_hash(raw_token)
        for stored_hash in self._records:
            if secrets.compare_digest(stored_hash, digest):
                return stored_hash
        return None

    def add_token(
        self,
        name: str,
        kind: str,
        raw_token: str | None = None,
        ttl: float | None = None,
        user_id: str = "",
        email: str = "",
        role: str = "user",
        credentials: dict | None = None,
        now: float | None = None,
    ) -> tuple[TokenRecord, str]:
        if kind not in (SERVICE, TEAM_READONLY, PERSONAL):
            raise TokenError(f"Unknown token kind: {kind}")
        current = time.time() if now is None else now
        if ttl is None:
            ttl = {SERVICE: None, TEAM_READONLY: TEAM_READONLY_TTL, PERSONAL: PERSONAL_TTL}[kind]
        raw = raw_token or secrets.token_urlsafe(32)
        stored_hash = token_hash(raw)
        token_id = stored_hash[:8]
        record = TokenRecord(
            token_id=token_id,
            name=name,
            kind=kind,
            expires_at=current + ttl if ttl else None,
            created_at=current,
            user_id=user_id,
            email=email,
            role="service" if kind == SERVICE else role,
            credentials_enc=self._encrypt(json.dumps(credentials or {}, ensure_ascii=False))
            if credentials
            else "",
        )
        self._records[stored_hash] = asdict(record)
        self._save()
        return record, raw

    def ensure_service_token(self, raw_token: str) -> TokenRecord:
        if not raw_token:
            raise McpConfigError(
                "MCP_SERVICE_TOKEN is required; refuse to start without service token"
            )
        stored_hash = self._hash_index(raw_token)
        if stored_hash:
            record = self._record(stored_hash)
            if record.revoked:
                raise McpConfigError("Configured MCP_SERVICE_TOKEN has been revoked")
            return record
        record, _ = self.add_token("service", SERVICE, raw_token=raw_token)
        return record

    def _record(self, stored_hash: str) -> TokenRecord:
        data = dict(self._records[stored_hash])
        data.pop("hash", None)
        return TokenRecord(**data)

    def authenticate(self, raw_token: str | None, now: float | None = None) -> TokenRecord | None:
        if not raw_token:
            return None
        stored_hash = self._hash_index(raw_token)
        if not stored_hash:
            return None
        record = self._record(stored_hash)
        if record.revoked:
            return None
        current = time.time() if now is None else now
        if record.expires_at is not None and record.expires_at <= current:
            return None
        if record.kind == PERSONAL:
            record.expires_at = current + PERSONAL_TTL
            self._records[stored_hash]["expires_at"] = record.expires_at
            self._save()
        return record

    def credentials(self, record: TokenRecord) -> dict:
        raw = self._decrypt(record.credentials_enc)
        return json.loads(raw) if raw else {}

    def set_session_token(self, record: TokenRecord, session_token: str) -> None:
        stored_hash = self._hash_index_for_id(record.token_id)
        if stored_hash:
            self._records[stored_hash]["session_enc"] = self._encrypt(session_token)
            self._save()

    def session_token(self, record: TokenRecord) -> str:
        stored_hash = self._hash_index_for_id(record.token_id)
        if not stored_hash:
            return ""
        return self._decrypt(self._records[stored_hash].get("session_enc", ""))

    def _hash_index_for_id(self, token_id: str) -> str | None:
        for stored_hash in self._records:
            if stored_hash[:8] == token_id:
                return stored_hash
        return None

    def list_public(self) -> list[dict]:
        return [
            self._record(h).public_dict()
            for h in sorted(self._records, key=lambda x: self._records[x].get("name", ""))
        ]

    def revoke(self, identifier: str) -> bool:
        stored_hash = self._hash_index_for_id(identifier)
        if not stored_hash:
            for h, data in self._records.items():
                if data.get("name") == identifier:
                    stored_hash = h
                    break
        if not stored_hash:
            return False
        self._records[stored_hash]["revoked"] = True
        self._save()
        return True


def issue_login_token(
    store: TokenStore,
    email: str,
    password: str,
    user_id: str,
    role: str,
    now: float | None = None,
) -> tuple[TokenRecord, str]:
    return store.add_token(
        name=f"personal:{email}",
        kind=PERSONAL,
        user_id=user_id,
        email=email,
        role=role,
        credentials={"email": email, "password": password},
        now=now,
    )
