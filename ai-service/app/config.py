import os
from dataclasses import dataclass


def _env_bool(name: str, default: bool = False) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in ("1", "true", "yes", "on")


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
    llm_wiki_enabled: bool = False
    llm_wiki_query_mode: str = "off"
    llm_wiki_space: str = "general"
    llm_wiki_root_title: str = "Wiki 知识库"
    llm_wiki_auto_maintenance: bool = False
    llm_wiki_auto_publish: bool = False
    llm_wiki_organizer_enabled: bool = False
    llm_wiki_auto_backfill_chapters: bool = False
    llm_wiki_auto_topic_discovery: bool = False
    llm_wiki_comments_enabled: bool = False
    llm_wiki_scan_interval: int = 900
    llm_wiki_debounce_seconds: int = 120
    llm_wiki_lint_interval: int = 86400
    llm_wiki_dream_interval: int = 86400
    llm_wiki_job_stale_seconds: int = 1800
    llm_wiki_max_attempts: int = 3
    llm_wiki_max_jobs: int = 10
    llm_wiki_prompt_version: str = "llm-wiki-v1"
    llm_wiki_max_calls: int = 10
    llm_wiki_max_tokens: int = 60000
    llm_wiki_eval_enabled: bool = False
    llm_wiki_eval_max_calls: int = 0
    llm_wiki_eval_max_tokens: int = 0
    llm_wiki_eval_judge_prompt_version: str = "llm-wiki-eval-judge-v1"
    llm_wiki_eval_judge_model: str = ""
    llm_wiki_eval_data_dir: str = "artifacts/evaluation/datasets"
    llm_wiki_eval_output_dir: str = "artifacts/evaluation"
    docmost_wiki_email: str = ""
    docmost_wiki_password: str = ""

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
            llm_wiki_enabled=_env_bool("LLM_WIKI_ENABLED"),
            llm_wiki_query_mode=os.getenv("LLM_WIKI_QUERY_MODE", "off"),
            llm_wiki_space=os.getenv("LLM_WIKI_SPACE", "general"),
            llm_wiki_root_title=os.getenv("LLM_WIKI_ROOT_TITLE", "Wiki 知识库"),
            llm_wiki_auto_maintenance=_env_bool("LLM_WIKI_AUTO_MAINTENANCE"),
            llm_wiki_auto_publish=_env_bool("LLM_WIKI_AUTO_PUBLISH"),
            llm_wiki_organizer_enabled=_env_bool("LLM_WIKI_ORGANIZER_ENABLED"),
            llm_wiki_auto_backfill_chapters=_env_bool(
                "LLM_WIKI_AUTO_BACKFILL_CHAPTERS"
            ),
            llm_wiki_auto_topic_discovery=_env_bool("LLM_WIKI_AUTO_TOPIC_DISCOVERY"),
            llm_wiki_comments_enabled=_env_bool("LLM_WIKI_COMMENTS_ENABLED"),
            llm_wiki_scan_interval=int(os.getenv("LLM_WIKI_SCAN_INTERVAL", "900")),
            llm_wiki_debounce_seconds=int(
                os.getenv("LLM_WIKI_DEBOUNCE_SECONDS", "120")
            ),
            llm_wiki_lint_interval=int(os.getenv("LLM_WIKI_LINT_INTERVAL", "86400")),
            llm_wiki_dream_interval=int(os.getenv("LLM_WIKI_DREAM_INTERVAL", "86400")),
            llm_wiki_job_stale_seconds=int(
                os.getenv("LLM_WIKI_JOB_STALE_SECONDS", "1800")
            ),
            llm_wiki_max_attempts=int(os.getenv("LLM_WIKI_MAX_ATTEMPTS", "3")),
            llm_wiki_max_jobs=int(os.getenv("LLM_WIKI_MAX_JOBS", "10")),
            llm_wiki_prompt_version=os.getenv(
                "LLM_WIKI_PROMPT_VERSION", "llm-wiki-v1"
            ),
            llm_wiki_max_calls=int(os.getenv("LLM_WIKI_MAX_CALLS", "10")),
            llm_wiki_max_tokens=int(os.getenv("LLM_WIKI_MAX_TOKENS", "60000")),
            llm_wiki_eval_enabled=_env_bool("LLM_WIKI_EVAL_ENABLED"),
            llm_wiki_eval_max_calls=int(os.getenv("LLM_WIKI_EVAL_MAX_CALLS", "0")),
            llm_wiki_eval_max_tokens=int(os.getenv("LLM_WIKI_EVAL_MAX_TOKENS", "0")),
            llm_wiki_eval_judge_prompt_version=os.getenv(
                "LLM_WIKI_EVAL_JUDGE_PROMPT_VERSION", "llm-wiki-eval-judge-v1"
            ),
            llm_wiki_eval_judge_model=os.getenv("LLM_WIKI_EVAL_JUDGE_MODEL", ""),
            llm_wiki_eval_data_dir=os.getenv(
                "LLM_WIKI_EVAL_DATA_DIR", "artifacts/evaluation/datasets"
            ),
            llm_wiki_eval_output_dir=os.getenv(
                "LLM_WIKI_EVAL_OUTPUT_DIR", "artifacts/evaluation"
            ),
            docmost_wiki_email=os.getenv("DOCMOST_WIKI_EMAIL", ""),
            docmost_wiki_password=os.getenv("DOCMOST_WIKI_PASSWORD", ""),
        )
