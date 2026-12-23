import base64
import hashlib
import hmac
import time
from collections import defaultdict, deque

RATE_LIMIT = 20
RATE_WINDOW_SECONDS = 600
IP_MULTIPLIER = 15


class InvalidIdentityError(Exception):
    pass


class IdentitySigner:
    """Signs rate-limit identities so clients cannot reset quotas by forging ids."""

    def __init__(self, secret: str):
        self._secret = secret.encode("utf-8")

    def sign(self, identity: str) -> str:
        signature = hmac.new(
            self._secret, identity.encode("utf-8"), hashlib.sha256
        ).digest()
        encoded = base64.urlsafe_b64encode(signature).decode("ascii").rstrip("=")
        return f"{identity}.{encoded}"

    def verify(self, token: str) -> str:
        if "." not in token:
            raise InvalidIdentityError("Malformed identity credential")
        identity, signature = token.rsplit(".", 1)
        expected = self.sign(identity).rsplit(".", 1)[1]
        if not hmac.compare_digest(signature, expected):
            raise InvalidIdentityError("Invalid identity signature")
        return identity


class RateLimiter:
    def __init__(
        self,
        limit: int = RATE_LIMIT,
        window: int = RATE_WINDOW_SECONDS,
        ip_multiplier: int = IP_MULTIPLIER,
    ):
        self.limit = limit
        self.window = window
        self.ip_multiplier = ip_multiplier
        self._requests: dict[str, deque[float]] = defaultdict(deque)

    def allow(self, key: str, is_ip: bool = False, now: float | None = None) -> bool:
        current = time.time() if now is None else now
        bucket = self._requests[key]
        while bucket and current - bucket[0] >= self.window:
            bucket.popleft()
        max_requests = self.limit * self.ip_multiplier if is_ip else self.limit
        if len(bucket) >= max_requests:
            return False
        bucket.append(current)
        return True

    def remaining(self, key: str, is_ip: bool = False, now: float | None = None) -> int:
        current = time.time() if now is None else now
        bucket = self._requests[key]
        while bucket and current - bucket[0] >= self.window:
            bucket.popleft()
        max_requests = self.limit * self.ip_multiplier if is_ip else self.limit
        return max(0, max_requests - len(bucket))
