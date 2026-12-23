import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Settings:
    app_secret: str = ""
    docmost_url: str = "http://docmost:3000"
    database_url: str = ""
    llm_base_url: str = ""
    llm_api_key: str = ""
    llm_model: str = "deepseek-flash"
    max_output_tokens: int = 8192
    index_cache_ttl: float = 120.0
    editing_proxy_url: str = ""
    editing_proxy_token: str = ""
    drawio_render_url: str = ""

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            app_secret=os.getenv("APP_SECRET", ""),
            docmost_url=os.getenv("DOCMOST_URL", "http://docmost:3000"),
            database_url=os.getenv("DATABASE_URL", ""),
            llm_base_url=os.getenv("LLM_BASE_URL", ""),
            llm_api_key=os.getenv("LLM_API_KEY", ""),
            llm_model=os.getenv("LLM_MODEL", "deepseek-flash"),
            max_output_tokens=int(os.getenv("MAX_OUTPUT_TOKENS", "8192")),
            index_cache_ttl=float(os.getenv("INDEX_CACHE_TTL", "120")),
            editing_proxy_url=os.getenv("EDITING_PROXY_URL", "http://editing-proxy:3052"),
            editing_proxy_token=os.getenv("EDITING_PROXY_TOKEN", ""),
            drawio_render_url=os.getenv("DRAWIO_RENDER_URL", ""),
        )
