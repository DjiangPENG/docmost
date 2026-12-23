import secrets
import time


class InviteError(Exception):
    pass


class InviteStore:
    """One-time invite codes for controlled workspace invitations."""

    def __init__(self, ttl_seconds: float = 86400):
        self.ttl_seconds = ttl_seconds
        self._codes: dict[str, float] = {}

    def issue(self, now: float | None = None) -> str:
        current = time.time() if now is None else now
        code = secrets.token_urlsafe(12)
        self._codes[code] = current + self.ttl_seconds
        return code

    def redeem(self, code: str, now: float | None = None) -> None:
        current = time.time() if now is None else now
        expires = self._codes.get(code)
        if expires is None:
            raise InviteError("Invalid or already used invite code")
        if expires <= current:
            self._codes.pop(code, None)
            raise InviteError("Invite code expired")
        self._codes.pop(code, None)
