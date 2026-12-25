import re


class WikiError(RuntimeError):
    pass


class WikiDisabledError(WikiError):
    pass


class AutoMaintenanceDisabledError(WikiDisabledError):
    pass


class CycleRunningError(WikiError):
    pass


class ApprovalRequiredError(WikiError):
    pass


class SuggestionConflictError(WikiError):
    pass


class CanonicalSourceError(WikiError):
    pass


class DraftValidationError(WikiError):
    pass


class DraftGenerationError(WikiError):
    pass


class BudgetExhaustedError(WikiError):
    pass


class AuditBlockedError(WikiError):
    def __init__(self, message: str, errors: list[dict] | None = None):
        super().__init__(message)
        self.errors = errors or []


class PublishError(WikiError):
    pass


class ReadbackMismatchError(PublishError):
    pass


class HumanConflictError(PublishError):
    pass


class WikiCredentialsError(PublishError):
    pass


class DocmostWikiError(PublishError):
    pass


class WikiRootNotFoundError(DocmostWikiError):
    pass


class WikiNotFoundError(WikiError):
    pass


_DSN_PASSWORD_RE = re.compile(r"(://[^:/@\s]+:)[^@\s]+(@)")
_ASSIGNMENT_SECRET_RE = re.compile(
    r"(?i)\b(password|passwd|secret|token|api[_-]?key)(\s*[:=]\s*)[\"']?[^\s\"',;]+"
)
_GENERIC_SECRET_PATTERNS = (
    re.compile(r"\bsk-[A-Za-z0-9_-]{12,}\b"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\bghp_[A-Za-z0-9]{20,}\b"),
    re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}\b"),
    re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----"),
    re.compile(r"\bBearer\s+[A-Za-z0-9._~+/=-]{8,}", re.IGNORECASE),
)


def sanitize_error_text(value, secrets: tuple[str, ...] | list[str] = ()) -> str:
    text = str(value)
    for secret in secrets:
        if secret:
            text = text.replace(secret, "[REDACTED]")
    text = _DSN_PASSWORD_RE.sub(r"\1[REDACTED]\2", text)
    text = _ASSIGNMENT_SECRET_RE.sub(r"\1\2[REDACTED]", text)
    for pattern in _GENERIC_SECRET_PATTERNS:
        text = pattern.sub("[REDACTED]", text)
    if len(text) > 300:
        text = text[:297] + "..."
    return text
