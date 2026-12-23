from dataclasses import dataclass, field


@dataclass(frozen=True)
class PageDoc:
    id: str
    title: str
    content: str
    workspace_id: str = ""
    space_id: str = ""
    url: str = ""
    updated_at: float = 0.0


@dataclass(frozen=True)
class Chunk:
    page_id: str
    title: str
    section_path: str
    text: str
    chunk_index: int
    workspace_id: str = ""
    space_id: str = ""
    url: str = ""
    updated_at: float = 0.0

    @property
    def bookmark_path(self) -> str:
        return self.section_path or self.title


@dataclass(frozen=True)
class SearchHit:
    page_id: str
    title: str
    section_path: str
    url: str
    text: str
    score: float
    source: str = "local"
    workspace_id: str = ""
    space_id: str = ""

    def to_source(self) -> dict:
        return {
            "page_id": self.page_id,
            "title": self.title,
            "section_path": self.section_path,
            "url": self.url,
        }


@dataclass
class IndexHealth:
    ready: bool = False
    last_success_at: float = 0.0
    last_error: str | None = None
    page_count: int = 0
    chunk_count: int = 0
    extra: dict = field(default_factory=dict)
