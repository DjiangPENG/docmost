import json
import os
from dataclasses import dataclass, field
from pathlib import Path

DECISION_LISTS = ("canonical", "archived", "pending_cleanup")
DEFAULT_CANONICAL_PATH = Path(__file__).resolve().parent / "data" / "canonical-decisions.json"


@dataclass
class CanonicalDecisions:
    space: str = "general"
    confirmed_at: str | None = None
    canonical: list[str] = field(default_factory=list)
    archived: list[str] = field(default_factory=list)
    pending_cleanup: list[str] = field(default_factory=list)
    loaded: bool = False
    error: str | None = None
    path: str = ""

    @property
    def counts(self) -> dict[str, int]:
        return {name: len(getattr(self, name)) for name in DECISION_LISTS}

    def to_health_dict(self) -> dict:
        return {
            "loaded": self.loaded,
            "space": self.space,
            "confirmed_at": self.confirmed_at,
            "counts": self.counts,
            "path": self.path,
            "error": self.error,
        }


def resolve_canonical_path(path: str | os.PathLike | None = None) -> Path:
    if path:
        return Path(path)
    env_path = os.getenv("LLM_WIKI_CANONICAL_FILE", "").strip()
    if env_path:
        return Path(env_path)
    return DEFAULT_CANONICAL_PATH


def load_canonical_decisions(path=None) -> CanonicalDecisions:
    resolved = resolve_canonical_path(path)
    result = CanonicalDecisions(path=str(resolved))
    if not resolved.exists():
        result.error = "missing"
        return result
    try:
        payload = json.loads(resolved.read_text(encoding="utf-8"))
    except Exception as exc:
        result.error = f"invalid: {exc}"
        return result
    if not isinstance(payload, dict):
        result.error = "invalid: expected object"
        return result

    space = payload.get("space")
    if space is not None and not isinstance(space, str):
        result.error = "invalid: space must be a string"
        return result

    for name in DECISION_LISTS:
        values = payload.get(name, [])
        if not isinstance(values, list) or not all(isinstance(value, str) for value in values):
            result.error = f"invalid: {name} must be a list of strings"
            return result

    confirmed_at = payload.get("confirmed_at")
    if confirmed_at is not None and not isinstance(confirmed_at, str):
        confirmed_at = str(confirmed_at)

    result.space = space or "general"
    result.confirmed_at = confirmed_at
    result.canonical = list(payload.get("canonical", []))
    result.archived = list(payload.get("archived", []))
    result.pending_cleanup = list(payload.get("pending_cleanup", []))
    result.loaded = True
    return result
