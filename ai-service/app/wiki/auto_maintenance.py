import asyncio
import contextlib
import copy
import hashlib
import json
import re
import time
import unicodedata
import uuid
from dataclasses import dataclass
from typing import Awaitable, Callable

from ..config import Settings
from .errors import (
    ApprovalRequiredError,
    AuditBlockedError,
    AutoMaintenanceDisabledError,
    BudgetExhaustedError,
    CanonicalSourceError,
    CycleRunningError,
    DraftGenerationError,
    DraftValidationError,
    HumanConflictError,
    PublishError,
    SuggestionConflictError,
    WikiCredentialsError,
    WikiDisabledError,
    WikiError,
    WikiNotFoundError,
    sanitize_error_text,
)
from .generator import (
    GenerationBudget,
    build_generation_messages,
    build_topic_discovery_messages,
    finalize_generated_draft,
    parse_llm_json,
    parse_topic_discovery_json,
    prompt_template_hash,
)
from .rules import (
    draft_content_hash,
    parse_draft_payload,
)
from .service import WikiService
from .sources import (
    classify_page,
    content_fingerprint,
    source_in_target_space,
)
from .store import (
    AutoMaintenanceJob,
    PendingChange,
    SourceRecord,
    StaleJobLeaseError,
    WikiCycleRecord,
    WikiPage,
    WikiTopic,
)

COMMENTS_SOFT_EDGE_STATUS = "not_implemented"
CHAPTER_TITLE_RE = re.compile(r"^第\s*(?:\d+|[零〇一二三四五六七八九十百两]+)\s*章")
TOPIC_TYPES = ("entity", "concept", "comparison")
PAUSE_REASONS = (
    "human_conflict",
    "human_edited",
    "source_removed",
    "awaiting_manual_review",
)


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _sha256_json(value) -> str:
    encoded = json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str
    )
    return _sha256_text(encoded)


def chapter_title_matches(title: str) -> bool:
    return bool(CHAPTER_TITLE_RE.match((title or "").strip()))


def normalize_topic_text(value: str) -> str:
    text = unicodedata.normalize("NFKC", value or "").casefold().strip()
    text = re.sub(r"\s+", " ", text)
    return text.strip(" \t\r\n.,;:!?，。；：！？\"'“”‘’()（）[]【】{}")


_COMPARISON_SPLIT_RE = re.compile(
    r"\s*(?<![a-z])(?:vs\.?|versus)(?![a-z])\s*|\s*对比\s*",
    re.IGNORECASE,
)


def _comparison_pair(value: str) -> tuple[str, str] | None:
    parts = [part.strip() for part in _COMPARISON_SPLIT_RE.split(value or "")]
    parts = [normalize_topic_text(part) for part in parts if part.strip()]
    if len(parts) != 2 or not parts[0] or not parts[1]:
        return None
    a, b = sorted(parts)
    return a, b


def topic_identity(title: str, aliases: list[str], topic_type: str) -> dict:
    normalized = normalize_topic_text(title)
    normalized_aliases = sorted(
        {
            normalize_topic_text(alias)
            for alias in (aliases or [])
            if normalize_topic_text(alias)
        }
    )
    keys: set[str] = set()
    titles: set[str] = set()
    if normalized:
        titles.add(normalized)
    for alias in normalized_aliases:
        titles.add(alias)
    for value in [title, *normalized_aliases]:
        norm = normalize_topic_text(value)
        if not norm:
            continue
        if topic_type == "comparison":
            pair = _comparison_pair(value)
            if pair is not None:
                keys.add(f"comparison:{pair[0]}|{pair[1]}")
            else:
                keys.add(f"comparison:title:{norm}")
        else:
            keys.add(f"{topic_type}:{norm}")
    if normalized:
        if topic_type == "comparison":
            pair = _comparison_pair(title)
            topic_key = (
                f"comparison:{pair[0]}|{pair[1]}"
                if pair is not None
                else f"comparison:title:{normalized}"
            )
        else:
            topic_key = f"{topic_type}:{normalized}"
    else:
        topic_key = f"{topic_type}:empty"
    return {
        "topic_key": topic_key,
        "normalized_title": normalized,
        "aliases": normalized_aliases,
        "keys": keys,
        "titles": titles,
    }


def _safe_slug_part(value: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9_-]+", "-", value or "").strip("-")
    return cleaned[:40] or "item"


@dataclass(frozen=True)
class AutoMaintenanceConfig:
    llm_wiki_enabled: bool
    auto_maintenance: bool
    auto_publish: bool
    organizer_enabled: bool
    backfill_chapters: bool
    topic_discovery: bool
    comments_enabled: bool
    scan_interval: int
    debounce_seconds: int
    lint_interval: int
    dream_interval: int
    stale_seconds: int
    max_attempts: int
    max_jobs: int
    prompt_version: str
    max_calls: int
    max_tokens: int
    diagnostics: tuple[str, ...] = ()

    @property
    def effective(self) -> bool:
        return bool(self.llm_wiki_enabled and self.auto_maintenance)

    @classmethod
    def from_settings(cls, settings: Settings) -> "AutoMaintenanceConfig":
        diagnostics: list[str] = []
        scan_interval = int(settings.llm_wiki_scan_interval or 0)
        if scan_interval <= 0:
            diagnostics.append("scan_interval_invalid_defaulted")
            scan_interval = 900
        debounce = max(0, int(settings.llm_wiki_debounce_seconds or 0))
        lint_interval = int(settings.llm_wiki_lint_interval or 0)
        if lint_interval <= 0:
            diagnostics.append("lint_interval_invalid_defaulted")
            lint_interval = 86400
        dream_interval = int(settings.llm_wiki_dream_interval or 0)
        if dream_interval <= 0:
            diagnostics.append("dream_interval_invalid_defaulted")
            dream_interval = 86400
        stale_seconds = int(settings.llm_wiki_job_stale_seconds or 0)
        if stale_seconds <= 0:
            diagnostics.append("stale_seconds_invalid_defaulted")
            stale_seconds = 1800
        max_attempts = int(settings.llm_wiki_max_attempts or 0)
        if max_attempts <= 0:
            diagnostics.append("max_attempts_invalid_defaulted")
            max_attempts = 3
        max_jobs = int(settings.llm_wiki_max_jobs or 0)
        if max_jobs <= 0:
            diagnostics.append("max_jobs_invalid_defaulted")
            max_jobs = 10
        max_calls = max(0, int(settings.llm_wiki_max_calls or 0))
        max_tokens = max(0, int(settings.llm_wiki_max_tokens or 0))
        if max_calls <= 0 or max_tokens <= 0:
            diagnostics.append("llm_budget_zero_llm_calls_disabled")
        return cls(
            llm_wiki_enabled=bool(settings.llm_wiki_enabled),
            auto_maintenance=bool(settings.llm_wiki_auto_maintenance),
            auto_publish=bool(settings.llm_wiki_auto_publish),
            organizer_enabled=bool(settings.llm_wiki_organizer_enabled),
            backfill_chapters=bool(settings.llm_wiki_auto_backfill_chapters),
            topic_discovery=bool(settings.llm_wiki_auto_topic_discovery),
            comments_enabled=bool(settings.llm_wiki_comments_enabled),
            scan_interval=scan_interval,
            debounce_seconds=debounce,
            lint_interval=lint_interval,
            dream_interval=dream_interval,
            stale_seconds=stale_seconds,
            max_attempts=max_attempts,
            max_jobs=max_jobs,
            prompt_version=str(settings.llm_wiki_prompt_version or "llm-wiki-v1"),
            max_calls=max_calls,
            max_tokens=max_tokens,
            diagnostics=tuple(diagnostics),
        )


class WikiAutoMaintenanceService:
    def __init__(
        self,
        settings: Settings,
        wiki_service: WikiService,
        *,
        clock: Callable[[], float] | None = None,
        on_publish: Callable[[], None] | None = None,
    ):
        self.settings = settings
        self.wiki = wiki_service
        self.store = wiki_service.store
        self.config = AutoMaintenanceConfig.from_settings(settings)
        self.clock = clock or time.time
        self.on_publish = on_publish
        self.schema_ready = bool(getattr(self.store, "auto_schema_ready", False))
        self.scheduler_running = False
        self.current_cycle: dict | None = None
        self.last_cycle_report: dict | None = None
        self.last_error = ""

    def _secrets(self) -> tuple[str, ...]:
        return (
            self.settings.docmost_wiki_password,
            self.settings.llm_api_key,
            self.settings.app_secret,
            self.settings.editing_proxy_token,
            self.settings.docmost_wiki_email,
        )

    def _safe(self, value) -> str:
        return sanitize_error_text(value, self._secrets())

    def record_error(self, exc) -> None:
        self.last_error = self._safe(exc)

    def ensure_schema(self) -> None:
        ensure = getattr(self.store, "ensure_auto_maintenance_schema", None)
        if ensure is None:
            raise WikiError("当前 Wiki store 不支持自动维护表初始化")
        ensure()
        self.schema_ready = True
        self.last_error = ""

    def _require_effective(self) -> None:
        if not self.config.effective:
            raise AutoMaintenanceDisabledError(
                "auto_maintenance_disabled: 自动维护未启用（需同时设置 LLM_WIKI_ENABLED=true 与 LLM_WIKI_AUTO_MAINTENANCE=true）"
            )

    def _add_error(
        self,
        report: dict,
        code: str,
        exc,
        *,
        job_id: int | None = None,
    ) -> None:
        message = self._safe(exc)
        report["errors"].append(
            {"code": code, "job_id": job_id, "message": message}
        )
        self.last_error = message

    def _new_report(self, cycle_id: str, trigger: str, now: float) -> dict:
        cfg = self.config
        return {
            "cycle_id": cycle_id,
            "trigger": trigger,
            "status": "running",
            "started_at": now,
            "finished_at": None,
            "flags": {
                "llm_wiki_enabled": cfg.llm_wiki_enabled,
                "auto_maintenance": cfg.auto_maintenance,
                "auto_publish": cfg.auto_publish,
                "backfill_chapters": cfg.backfill_chapters,
                "topic_discovery": cfg.topic_discovery,
                "organizer_enabled": cfg.organizer_enabled,
                "comments_enabled": cfg.comments_enabled,
            },
            "source_changes": {
                "added": 0,
                "content_changed": 0,
                "category_changed": 0,
                "removed": 0,
            },
            "jobs": {
                "claimed": 0,
                "done": 0,
                "failed": 0,
                "paused": 0,
                "deferred": 0,
                "retried": 0,
                "stale_recovered": 0,
            },
            "pause_reasons": {reason: 0 for reason in PAUSE_REASONS},
            "retries": 0,
            "timeouts": 0,
            "deferred": 0,
            "llm": {
                "calls": 0,
                "tokens": 0,
                "budget_max_calls": cfg.max_calls,
                "budget_max_tokens": cfg.max_tokens,
                "exhausted": False,
            },
            "drafts": {"created": 0, "reused": 0, "awaiting_review": 0},
            "topics": {
                "discovered": 0,
                "updated": 0,
                "deduped": 0,
                "invalid": 0,
                "drafts_created": 0,
            },
            "organizer": {
                "suggestions": 0,
                "by_type": {
                    "merge": 0,
                    "conflict": 0,
                    "redirect": 0,
                    "index_consistency": 0,
                },
                "applied": 0,
            },
            "auto_publish": {
                "enabled": cfg.auto_publish,
                "published": 0,
                "skipped": 0,
                "rolled_back": 0,
                "reasons": {
                    "validation_failed": 0,
                    "human_edited": 0,
                    "human_conflict": 0,
                    "auto_publish_disabled": 0,
                    "publish_failed": 0,
                },
            },
            "lint": {"findings": 0},
            "dream": {"findings": 0},
            "comments_soft_edge": COMMENTS_SOFT_EDGE_STATUS,
            "errors": [],
        }

    def _sync_llm_report(self, report: dict, budget: GenerationBudget) -> None:
        report["llm"]["calls"] = budget.used_calls
        report["llm"]["tokens"] = budget.used_tokens
        report["llm"]["budget_max_calls"] = budget.max_calls
        report["llm"]["budget_max_tokens"] = budget.max_tokens
        report["llm"]["exhausted"] = bool(budget.exhausted)

    def _mark_paused_in_report(
        self, report: dict, reason: str, *, count_job: bool = True
    ) -> None:
        if count_job:
            report["jobs"]["paused"] += 1
        report["pause_reasons"][reason] = report["pause_reasons"].get(reason, 0) + 1

    def run_cycle(
        self,
        *,
        trigger: str = "manual",
        actor: str = "",
        now: float | None = None,
        raise_if_busy: bool | None = None,
    ) -> dict:
        self._require_effective()
        if raise_if_busy is None:
            raise_if_busy = trigger in ("manual", "cli")
        current = float(self.clock() if now is None else now)
        if not self.schema_ready:
            try:
                self.ensure_schema()
            except Exception as exc:
                self.record_error(exc)
                report = self._new_report("", trigger, current)
                report["finished_at"] = current
                report["status"] = "failed"
                self._add_error(report, "auto_schema_failed", exc)
                return report
        owner = f"auto-{uuid.uuid4().hex[:12]}"
        try:
            acquired = self.store.acquire_cycle_lock(owner, current)
        except Exception as exc:
            self.record_error(exc)
            report = self._new_report("", trigger, current)
            report["finished_at"] = current
            report["status"] = "failed"
            self._add_error(report, "cycle_lock_failed", exc)
            return report
        if not acquired:
            if raise_if_busy:
                raise CycleRunningError("cycle_running: 自动维护周期已在运行")
            return {
                "cycle_id": "",
                "trigger": trigger,
                "status": "skipped_busy",
                "started_at": current,
                "finished_at": current,
                "comments_soft_edge": COMMENTS_SOFT_EDGE_STATUS,
            }
        cycle_id = f"cyc-{int(current)}-{uuid.uuid4().hex[:8]}"
        report = self._new_report(cycle_id, trigger, current)
        budget = GenerationBudget(self.config.max_calls, self.config.max_tokens)
        self.last_error = ""
        cycle_record = WikiCycleRecord(
            cycle_id=cycle_id,
            trigger=trigger,
            actor=actor,
            status="running",
            started_at=current,
            budget_max_calls=self.config.max_calls,
            budget_max_tokens=self.config.max_tokens,
            report=report,
        )
        try:
            self.store.create_cycle(cycle_record)
            self.current_cycle = {
                "cycle_id": cycle_id,
                "trigger": trigger,
                "started_at": current,
                "status": "running",
            }
            try:
                self._recover_stale_jobs(current, report)
                snapshot = self._collect_snapshot(current, report)
                self._prepare_jobs(current, cycle_id, snapshot, report)
                self._process_jobs(
                    current, cycle_id, owner, snapshot, budget, report
                )
            except Exception as exc:
                self._add_error(report, "cycle_failed", exc)
            finally:
                self._sync_llm_report(report, budget)
                report["finished_at"] = float(self.clock())
                report["status"] = self._cycle_status(report)
                cycle_record.status = report["status"]
                cycle_record.finished_at = report["finished_at"]
                cycle_record.llm_calls = report["llm"]["calls"]
                cycle_record.llm_tokens = report["llm"]["tokens"]
                cycle_record.budget_exhausted = report["llm"]["exhausted"]
                cycle_record.report = report
                if report["errors"]:
                    cycle_record.error = report["errors"][0]["message"]
                try:
                    self.store.update_cycle(cycle_record)
                except Exception as exc:
                    self.record_error(exc)
            self.last_cycle_report = report
            if report["errors"]:
                self.last_error = report["errors"][0]["message"]
            if report["auto_publish"]["published"] and self.on_publish is not None:
                try:
                    self.on_publish()
                except Exception as exc:
                    self.record_error(exc)
            return report
        except Exception as exc:
            self.record_error(exc)
            report["finished_at"] = float(self.clock())
            report["status"] = "failed"
            self._add_error(report, "cycle_failed", exc)
            self.last_cycle_report = report
            return report
        finally:
            self.current_cycle = None
            try:
                self.store.release_cycle_lock(owner)
            except Exception as exc:
                self.record_error(exc)

    def _cycle_status(self, report: dict) -> str:
        if report["errors"]:
            has_cycle_error = any(
                error.get("job_id") is None for error in report["errors"]
            )
            return "failed" if has_cycle_error else "partial"
        if (
            report["jobs"]["failed"]
            or report["deferred"]
            or report["jobs"]["deferred"]
        ):
            return "partial"
        return "succeeded"

    def _recover_stale_jobs(self, now: float, report: dict) -> None:
        recovered = self.store.recover_stale_jobs(
            now=now,
            stale_seconds=self.config.stale_seconds,
            max_attempts=self.config.max_attempts,
        )
        for job in recovered:
            report["timeouts"] += 1
            report["jobs"]["stale_recovered"] += 1
            if job.pending_change_id:
                self.store.update_pending_change(
                    job.pending_change_id,
                    status="pending" if job.status == "pending" else "failed",
                    last_error=job.last_error,
                    available_at=job.available_at,
                    updated_at=now,
                )
            if job.status == "pending":
                report["retries"] += 1
                report["jobs"]["retried"] += 1
            else:
                report["jobs"]["failed"] += 1
                self._add_error(
                    report,
                    "job_stale_failed",
                    job.last_error or "stale job failed",
                    job_id=job.id,
                )

    def _collect_snapshot(self, now: float, report: dict) -> dict:
        snapshot = {
            "pages": [],
            "records": [],
            "records_by_id": {},
            "canonical": {},
            "sources_by_id": {},
            "changes_by_source": {},
            "active_changes": [],
            "active_debounce_until": now,
        }
        try:
            decisions = self.wiki._decisions(require_canonical=False)
        except Exception as exc:
            self._add_error(report, "canonical_decisions_invalid", exc)
            return snapshot
        if not decisions.loaded:
            self._add_error(
                report,
                "canonical_decisions_invalid",
                decisions.error or "canonical decisions unavailable",
            )
            return snapshot
        try:
            all_pages = self.wiki._load_source_pages(decisions)
        except Exception as exc:
            self._add_error(report, "source_snapshot_failed", exc)
            return snapshot
        target_space = self.wiki._space_slug(decisions)
        pages = [
            page
            for page in all_pages
            if source_in_target_space(page, target_space)
        ]
        records: list[SourceRecord] = []
        for page in pages:
            category = classify_page(page, decisions)
            records.append(
                SourceRecord(
                    page_id=page.id,
                    workspace_id=page.workspace_id,
                    space_id=page.space_id,
                    space_slug=page.space_slug,
                    title=page.title,
                    slug_id=page.slug_id,
                    content_hash=content_fingerprint(page),
                    source_updated_at=page.updated_at,
                    category=category,
                    synced_at=now,
                    created_at=now,
                )
            )
        existing = [
            source
            for source in self.store.list_sources()
            if not source.space_slug or source.space_slug == target_space
        ]
        existing_by_id = {source.page_id: source for source in existing}
        all_changes = self.store.list_pending_changes()
        active_statuses = ("pending", "applying", "failed", "paused")
        active_changes = [
            change for change in all_changes if change.status in active_statuses
        ]
        latest_by_source: dict[str, PendingChange] = {}
        for change in sorted(all_changes, key=lambda item: item.id):
            latest_by_source[change.source_page_id] = change
        active_dedupe = {change.dedupe_key for change in active_changes}
        prompt_hash = prompt_template_hash(self.config.prompt_version, "draft")
        new_changes: list[PendingChange] = []
        current_ids = set()
        for source in records:
            current_ids.add(source.page_id)
            existing_source = existing_by_id.get(source.page_id)
            latest = latest_by_source.get(source.page_id)
            change_type = ""
            if existing_source is None:
                change_type = "added"
            elif existing_source.content_hash != source.content_hash:
                change_type = "content_changed"
            elif existing_source.category != source.category:
                change_type = "category_changed"
            elif latest is not None and latest.change_type == "removed":
                change_type = "added"
            if not change_type:
                continue
            fingerprint = _sha256_json(
                {
                    "prompt_version": self.config.prompt_version,
                    "prompt_hash": prompt_hash,
                    "change_type": change_type,
                    "source_page_id": source.page_id,
                    "content_hash": source.content_hash,
                    "category": source.category,
                }
            )
            dedupe_key = _sha256_json(
                {
                    "change": "pending",
                    "workspace_id": source.workspace_id,
                    "space_id": source.space_id,
                    "source_page_id": source.page_id,
                    "change_type": change_type,
                    "content_hash": source.content_hash,
                    "category": source.category,
                }
            )
            status = "pending"
            pause_reason = ""
            if change_type == "removed":
                status = "paused"
                pause_reason = "source_removed"
            elif source.category != "canonical":
                status = "paused"
                pause_reason = "awaiting_manual_review"
            new_changes.append(
                PendingChange(
                    workspace_id=source.workspace_id,
                    space_id=source.space_id,
                    source_page_id=source.page_id,
                    change_type=change_type,
                    source_title=source.title,
                    source_category=source.category,
                    content_hash=source.content_hash,
                    fingerprint=fingerprint,
                    dedupe_key=dedupe_key,
                    status=status,
                    pause_reason=pause_reason,
                    available_at=now + self.config.debounce_seconds,
                    created_at=now,
                    updated_at=now,
                )
            )
        for source in existing:
            if source.page_id in current_ids:
                continue
            latest = latest_by_source.get(source.page_id)
            if latest is not None and latest.change_type == "removed":
                continue
            fingerprint = _sha256_json(
                {
                    "prompt_version": self.config.prompt_version,
                    "prompt_hash": prompt_hash,
                    "change_type": "removed",
                    "source_page_id": source.page_id,
                    "content_hash": source.content_hash,
                    "category": source.category,
                }
            )
            dedupe_key = _sha256_json(
                {
                    "change": "pending",
                    "workspace_id": source.workspace_id,
                    "space_id": source.space_id,
                    "source_page_id": source.page_id,
                    "change_type": "removed",
                    "content_hash": source.content_hash,
                    "category": source.category,
                }
            )
            new_changes.append(
                PendingChange(
                    workspace_id=source.workspace_id,
                    space_id=source.space_id,
                    source_page_id=source.page_id,
                    change_type="removed",
                    source_title=source.title,
                    source_category=source.category,
                    content_hash=source.content_hash,
                    fingerprint=fingerprint,
                    dedupe_key=dedupe_key,
                    status="paused",
                    pause_reason="source_removed",
                    available_at=now + self.config.debounce_seconds,
                    created_at=now,
                    updated_at=now,
                )
            )
        try:
            accepted = self.store.apply_source_snapshot(records, new_changes)
        except Exception as exc:
            self._add_error(report, "source_snapshot_apply_failed", exc)
            accepted = []
        accepted_by_key = {change.dedupe_key: change for change in accepted}
        changes_by_source: dict[str, PendingChange] = {}
        for change in sorted(active_changes + accepted, key=lambda item: item.id or 0):
            if change.source_page_id:
                previous = changes_by_source.get(change.source_page_id)
                if previous is None or change.id >= previous.id:
                    changes_by_source[change.source_page_id] = change
        for change in new_changes:
            if change.dedupe_key in active_dedupe:
                continue
            stored = accepted_by_key.get(change.dedupe_key)
            if stored is None:
                continue
            report["source_changes"][change.change_type] += 1
            if stored.status == "paused" and stored.pause_reason:
                self._mark_paused_in_report(
                    report,
                    stored.pause_reason,
                    count_job=False,
                )
        active_debounce_until = now
        for change in active_changes + accepted:
            if change.source_page_id in current_ids:
                active_debounce_until = max(
                    active_debounce_until, float(change.available_at or now)
                )
        snapshot.update(
            {
                "pages": pages,
                "records": records,
                "records_by_id": {record.page_id: record for record in records},
                "canonical": {
                    page.id: page
                    for page in pages
                    if classify_page(page, decisions) == "canonical"
                },
                "sources_by_id": {
                    source.page_id: source for source in self.store.list_sources()
                },
                "changes_by_source": changes_by_source,
                "active_changes": active_changes + accepted,
                "active_debounce_until": active_debounce_until,
            }
        )
        return snapshot

    def _create_job_once(
        self, job: AutoMaintenanceJob
    ) -> tuple[AutoMaintenanceJob, bool]:
        existing = self.store.find_active_job_by_key(job.job_key)
        if existing is not None:
            return existing, False
        return self.store.create_or_get_job(job), True

    def _prepare_jobs(
        self,
        now: float,
        cycle_id: str,
        snapshot: dict,
        report: dict,
    ) -> None:
        self._prepare_chapter_jobs(now, cycle_id, snapshot, report)
        self._prepare_topic_jobs(now, cycle_id, snapshot, report)
        self._prepare_organizer_job(now, cycle_id, snapshot, report)
        self._prepare_periodic_jobs(now, cycle_id, report)

    def _find_source_summary_page(self, source_page_id: str) -> WikiPage | None:
        pages = [
            page
            for page in self.store.list_pages()
            if page.page_type == "source_summary"
            and page.source_page_ids == [source_page_id]
        ]
        if not pages:
            return None
        pages.sort(key=lambda page: (page.updated_at, page.created_at, page.id))
        return pages[-1]

    def _prepare_chapter_jobs(
        self,
        now: float,
        cycle_id: str,
        snapshot: dict,
        report: dict,
    ) -> None:
        if not self.config.backfill_chapters:
            return
        prompt_hash = prompt_template_hash(self.config.prompt_version, "draft")
        sources_by_id = snapshot.get("sources_by_id") or {}
        changes_by_source = snapshot.get("changes_by_source") or {}
        for source_id, source in sorted((snapshot.get("canonical") or {}).items()):
            if not chapter_title_matches(source.title):
                continue
            source_hash = content_fingerprint(source)
            fingerprint = _sha256_json(
                {
                    "task": "chapter_summary",
                    "prompt_version": self.config.prompt_version,
                    "prompt_hash": prompt_hash,
                    "source_page_id": source_id,
                    "source_content_hash": source_hash,
                }
            )
            job_key = _sha256_json(
                {
                    "job_type": "chapter_summary",
                    "target": source_id,
                    "input_fingerprint": fingerprint,
                }
            )
            existing_page = self._find_source_summary_page(source_id)
            active_change = changes_by_source.get(source_id)
            pending_change_id = (
                active_change.id
                if active_change is not None and active_change.id
                else None
            )
            available_at = now
            if active_change is not None and active_change.available_at:
                available_at = max(available_at, float(active_change.available_at))
            if existing_page is not None and (
                existing_page.human_edited or existing_page.human_conflict
            ):
                reason = (
                    "human_conflict"
                    if existing_page.human_conflict
                    else "human_edited"
                )
                job, created = self._create_job_once(
                    AutoMaintenanceJob(
                        job_key=job_key,
                        job_type="chapter_summary",
                        status="paused",
                        pause_reason=reason,
                        cycle_id=cycle_id,
                        pending_change_id=pending_change_id,
                        source_page_id=source_id,
                        input_fingerprint=fingerprint,
                        prompt_version=self.config.prompt_version,
                        prompt_hash=prompt_hash,
                        available_at=available_at,
                        result_json={
                            "draft_page_id": existing_page.id,
                            "draft_slug": existing_page.slug,
                            "skip_reason": reason,
                        },
                        created_at=now,
                        updated_at=now,
                    )
                )
                if created and job.status == "paused":
                    self._mark_paused_in_report(report, reason)
                    if self.config.auto_publish:
                        report["auto_publish"]["skipped"] += 1
                        report["auto_publish"]["reasons"][reason] += 1
                        report["drafts"]["awaiting_review"] += 1
                continue
            source_record = sources_by_id.get(source_id)
            if (
                existing_page is not None
                and source_record is not None
                and source_record.processed_hash == source_hash
                and existing_page.prompt_version == self.config.prompt_version
            ):
                if (
                    active_change is not None
                    and active_change.id
                    and active_change.status == "pending"
                ):
                    self.store.update_pending_change(
                        active_change.id,
                        status="done",
                        last_error="",
                        updated_at=now,
                    )
                continue
            self._create_job_once(
                AutoMaintenanceJob(
                    job_key=job_key,
                    job_type="chapter_summary",
                    status="pending",
                    cycle_id=cycle_id,
                    pending_change_id=pending_change_id,
                    source_page_id=source_id,
                    input_fingerprint=fingerprint,
                    prompt_version=self.config.prompt_version,
                    prompt_hash=prompt_hash,
                    available_at=available_at,
                    result_json={},
                    created_at=now,
                    updated_at=now,
                )
            )

    def _prepare_topic_jobs(
        self,
        now: float,
        cycle_id: str,
        snapshot: dict,
        report: dict,
    ) -> None:
        if not self.config.topic_discovery:
            return
        canonical = snapshot.get("canonical") or {}
        if not canonical:
            return
        prompt_hash = prompt_template_hash(
            self.config.prompt_version, "topic_discovery"
        )
        source_hashes = [
            {
                "page_id": page_id,
                "content_hash": content_fingerprint(canonical[page_id]),
            }
            for page_id in sorted(canonical)
        ]
        scan_fingerprint = _sha256_json(
            {
                "task": "topic_discovery_scan",
                "prompt_version": self.config.prompt_version,
                "prompt_hash": prompt_hash,
                "sources": source_hashes,
            }
        )
        scan_key = _sha256_json(
            {
                "job_type": "topic_discovery_scan",
                "target": "corpus",
                "input_fingerprint": scan_fingerprint,
            }
        )
        active_until = float(snapshot.get("active_debounce_until") or now)
        available_at = max(now, active_until)
        done_scan = self.store.find_done_job(scan_key) or self.store.find_done_job_by_fingerprint(
            "topic_discovery_scan", scan_fingerprint
        )
        if done_scan is not None:
            if not self._topics_need_rescan(canonical):
                return
            active = self.store.find_active_job_by_key(scan_key)
            if active is not None:
                return
            cached = (done_scan.result_json or {}).get("candidates")
            self.store.create_or_get_job(
                AutoMaintenanceJob(
                    job_key=scan_key,
                    job_type="topic_discovery_scan",
                    status="pending",
                    cycle_id=cycle_id,
                    input_fingerprint=scan_fingerprint,
                    prompt_version=self.config.prompt_version,
                    prompt_hash=prompt_hash,
                    available_at=available_at,
                    result_json={"candidates": cached if isinstance(cached, list) else []},
                    created_at=now,
                    updated_at=now,
                )
            )
            return
        self._create_job_once(
            AutoMaintenanceJob(
                job_key=scan_key,
                job_type="topic_discovery_scan",
                status="pending",
                cycle_id=cycle_id,
                input_fingerprint=scan_fingerprint,
                prompt_version=self.config.prompt_version,
                prompt_hash=prompt_hash,
                available_at=available_at,
                result_json={},
                created_at=now,
                updated_at=now,
            )
        )

    def _topics_need_rescan(self, canonical: dict) -> bool:
        for topic in self.store.list_topics():
            if topic.status == "archived":
                continue
            for item in topic.source_fingerprints or []:
                if not isinstance(item, dict):
                    continue
                page = canonical.get(str(item.get("page_id") or ""))
                if page is None:
                    continue
                if content_fingerprint(page) != str(item.get("content_hash") or ""):
                    return True
        return False

    def _wiki_state_fingerprint(self) -> str:
        pages = self.store.list_pages()
        page_rows = [
            {
                "id": page.id,
                "title": page.title,
                "slug": page.slug,
                "page_type": page.page_type,
                "status": page.status,
                "revision": page.revision,
                "human_edited": page.human_edited,
                "human_conflict": page.human_conflict,
                "docmost_page_id": page.docmost_page_id,
                "docmost_slug_id": page.docmost_slug_id,
                "published_content_hash": page.published_content_hash,
            }
            for page in sorted(pages, key=lambda item: item.id)
        ]
        topics = [
            {
                "topic_key": topic.topic_key,
                "title": topic.title,
                "status": topic.status,
                "wiki_page_slug": topic.wiki_page_slug,
            }
            for topic in sorted(self.store.list_topics(), key=lambda item: item.topic_key)
        ]
        return _sha256_json({"pages": page_rows, "topics": topics})

    def _prepare_organizer_job(
        self,
        now: float,
        cycle_id: str,
        snapshot: dict,
        report: dict,
    ) -> None:
        if not self.config.organizer_enabled:
            return
        state_fingerprint = self._wiki_state_fingerprint()
        prompt_hash = prompt_template_hash(self.config.prompt_version, "draft")
        job_key = _sha256_json(
            {
                "job_type": "organizer",
                "target": "wiki_state",
                "input_fingerprint": state_fingerprint,
            }
        )
        done = self.store.find_done_job(job_key)
        if done is not None:
            self._sync_organizer_report(report, done.result_json or {})
            return
        active = self.store.find_active_job_by_key(job_key)
        if active is not None:
            return
        self.store.create_or_get_job(
            AutoMaintenanceJob(
                job_key=job_key,
                job_type="organizer",
                status="pending",
                cycle_id=cycle_id,
                input_fingerprint=state_fingerprint,
                prompt_version=self.config.prompt_version,
                prompt_hash=prompt_hash,
                available_at=now,
                result_json={},
                created_at=now,
                updated_at=now,
            )
        )

    def _periodic_due(self, now: float, job_type: str, interval: int) -> float | None:
        last = self.store.find_latest_done_job(job_type)
        if last is not None and last.finished_at:
            base = float(last.finished_at)
        else:
            earliest = self.store.earliest_cycle_started_at()
            base = float(earliest) if earliest is not None else now
        if now - base >= interval:
            return base
        return None

    def _prepare_periodic_jobs(
        self,
        now: float,
        cycle_id: str,
        report: dict,
    ) -> None:
        for job_type, interval in (
            ("lint", self.config.lint_interval),
            ("dream", self.config.dream_interval),
        ):
            base = self._periodic_due(now, job_type, interval)
            if base is None:
                continue
            job_key = _sha256_json(
                {
                    "job_type": job_type,
                    "target": f"periodic:{base}",
                }
            )
            self._create_job_once(
                AutoMaintenanceJob(
                    job_key=job_key,
                    job_type=job_type,
                    status="pending",
                    cycle_id=cycle_id,
                    available_at=now,
                    result_json={},
                    created_at=now,
                    updated_at=now,
                )
            )

    def _process_jobs(
        self,
        now: float,
        cycle_id: str,
        owner: str,
        snapshot: dict,
        budget: GenerationBudget,
        report: dict,
    ) -> None:
        processed = 0
        budget_stopped = False
        while processed < self.config.max_jobs:
            claimed = self.store.claim_jobs(
                now=now,
                limit=1,
                owner=owner,
                max_attempts=self.config.max_attempts,
                cycle_id=cycle_id,
            )
            if not claimed:
                break
            job = claimed[0]
            processed += 1
            report["jobs"]["claimed"] += 1
            needs_llm = self._job_needs_llm(job)
            if needs_llm and self._budget_at_limit(budget):
                self._revert_budget_claim(job, now, report)
                budget_stopped = True
                break
            self._process_claimed_job(
                job=job,
                now=now,
                snapshot=snapshot,
                budget=budget,
                report=report,
            )
        self._sync_llm_report(report, budget)
        if budget_stopped:
            report["llm"]["exhausted"] = True
        remaining = 0
        for job in self.store.list_jobs():
            if job.attempts >= self.config.max_attempts:
                continue
            if job.status == "pending" or job.status == "failed":
                if job.available_at <= now:
                    remaining += 1
        report["deferred"] = remaining
        report["jobs"]["deferred"] = remaining
        if remaining and budget_stopped:
            report["llm"]["exhausted"] = True

    def _job_needs_llm(self, job: AutoMaintenanceJob) -> bool:
        result = job.result_json or {}
        if job.job_type == "chapter_summary":
            return not (
                result.get("draft_page_id") or result.get("generated_payload")
            )
        if job.job_type == "topic_discovery_scan":
            return not isinstance(result.get("candidates"), list)
        if job.job_type == "topic_draft":
            return not (
                result.get("draft_page_id") or result.get("generated_payload")
            )
        return False

    def _budget_at_limit(self, budget: GenerationBudget) -> bool:
        return (
            budget.used_calls >= budget.max_calls
            or budget.used_tokens >= budget.max_tokens
        )

    def _revert_budget_claim(
        self, job: AutoMaintenanceJob, now: float, report: dict
    ) -> None:
        claimed_at = job.claimed_at
        report["jobs"]["claimed"] = max(0, report["jobs"]["claimed"] - 1)
        job.status = "pending"
        job.pause_reason = ""
        job.attempts = max(0, job.attempts - 1)
        job.available_at = now
        job.claimed_at = None
        job.claimed_by = ""
        job.updated_at = now
        try:
            self.store.update_job(job, expected_claimed_at=claimed_at)
        except StaleJobLeaseError:
            return
        if job.pending_change_id:
            self.store.update_pending_change(
                job.pending_change_id, status="pending", updated_at=now
            )

    def _process_claimed_job(
        self,
        *,
        job: AutoMaintenanceJob,
        now: float,
        snapshot: dict,
        budget: GenerationBudget,
        report: dict,
    ) -> None:
        claimed_at = job.claimed_at
        outcome = None
        try:
            if job.job_type == "chapter_summary":
                outcome = self._run_chapter_job(job, now, snapshot, budget, report)
            elif job.job_type == "topic_discovery_scan":
                outcome = self._run_topic_scan_job(job, now, snapshot, budget, report)
            elif job.job_type == "topic_draft":
                outcome = self._run_topic_draft_job(
                    job, now, snapshot, budget, report
                )
            elif job.job_type == "organizer":
                outcome = self._run_organizer_job(job, now, snapshot, report)
            elif job.job_type in ("lint", "dream"):
                outcome = self._run_periodic_job(job, now, report)
            else:
                raise WikiError(f"未知自动维护任务类型: {job.job_type}")
        except BudgetExhaustedError:
            self._revert_budget_claim(job, now, report)
            return
        except StaleJobLeaseError as exc:
            self._add_error(report, "job_lease_lost", exc, job_id=job.id)
            return
        except HumanConflictError as exc:
            refreshed = (
                self.store.get_page(str(job.result_json.get("draft_page_id")))
                if job.result_json.get("draft_page_id")
                else None
            )
            reason = (
                "human_conflict"
                if refreshed is not None and refreshed.human_conflict
                else "human_edited"
            )
            outcome = ("paused", reason, self._safe(exc), False)
        except WikiCredentialsError as exc:
            report["auto_publish"]["reasons"]["publish_failed"] += 1
            outcome = ("failed", "", self._safe(exc), True)
        except PublishError as exc:
            report["auto_publish"]["rolled_back"] += 1
            report["auto_publish"]["reasons"]["publish_failed"] += 1
            outcome = ("failed", "", self._safe(exc), True)
        except DraftGenerationError as exc:
            outcome = ("failed", "", self._safe(exc), True)
        except (DraftValidationError, CanonicalSourceError) as exc:
            outcome = ("failed", "", self._safe(exc), False)
        except Exception as exc:
            outcome = ("failed", "", self._safe(exc), True)
        if outcome is None:
            outcome = ("done", "", "", False)
        status, pause_reason, error, retryable = outcome
        self._apply_job_outcome(
            job,
            claimed_at,
            now,
            status,
            pause_reason,
            error,
            retryable,
            report,
        )

    def _apply_job_outcome(
        self,
        job: AutoMaintenanceJob,
        claimed_at: float | None,
        now: float,
        status: str,
        pause_reason: str,
        error: str,
        retryable: bool,
        report: dict,
    ) -> None:
        def update_topic_outcome() -> None:
            if job.job_type != "topic_draft":
                return
            topic_key = (job.result_json or {}).get("topic_key")
            if not topic_key:
                return
            topic = self.store.get_topic(str(topic_key))
            if topic is None:
                return
            if status == "failed":
                if topic.status != "published":
                    topic.status = "failed"
                topic.last_error = self._safe(error or "topic job failed")
            elif status == "paused":
                topic.last_error = self._safe(error or pause_reason or "paused")
            elif status == "done":
                topic.last_error = ""
            topic.updated_at = now
            self.store.save_topic(topic)
        if status == "done":
            job.status = "done"
            job.pause_reason = ""
            job.last_error = ""
            job.finished_at = now
            job.updated_at = now
            report["jobs"]["done"] += 1
        elif status == "paused":
            job.status = "paused"
            job.pause_reason = pause_reason or "awaiting_manual_review"
            job.last_error = error
            job.finished_at = None
            job.updated_at = now
            self._mark_paused_in_report(report, job.pause_reason)
        else:
            job.status = "failed"
            job.pause_reason = ""
            job.last_error = error
            job.updated_at = now
            report["jobs"]["failed"] += 1
            self._add_error(
                report,
                f"{job.job_type}_failed",
                error or "job failed",
                job_id=job.id,
            )
            if retryable and job.attempts < self.config.max_attempts:
                job.available_at = now + self.config.scan_interval
                report["retries"] += 1
                report["jobs"]["retried"] += 1
            else:
                job.available_at = now
                job.finished_at = now
        try:
            self.store.update_job(job, expected_claimed_at=claimed_at)
        except StaleJobLeaseError as exc:
            self._add_error(report, "job_lease_lost", exc, job_id=job.id)
            return
        update_topic_outcome()
        if job.pending_change_id:
            change_status = {
                "done": "done",
                "paused": "paused",
                "failed": "failed",
            }.get(status, "pending")
            self.store.update_pending_change(
                job.pending_change_id,
                status=change_status,
                pause_reason=job.pause_reason if status == "paused" else "",
                last_error=job.last_error,
                available_at=job.available_at,
                updated_at=now,
            )

    def _persist_job_progress(
        self, job: AutoMaintenanceJob, now: float
    ) -> None:
        job.updated_at = now
        updated = self.store.update_job(job, expected_claimed_at=job.claimed_at)
        if updated is None:
            raise StaleJobLeaseError(f"wiki job lease lost: {job.id}")
        job.result_json = copy.deepcopy(updated.result_json)

    def _run_chapter_job(
        self,
        job: AutoMaintenanceJob,
        now: float,
        snapshot: dict,
        budget: GenerationBudget,
        report: dict,
    ) -> tuple[str, str, str, bool]:
        source_id = job.source_page_id
        source = (snapshot.get("canonical") or {}).get(source_id)
        if source is None:
            return ("paused", "source_removed", "来源页已不在规范来源中", False)
        source_hash = content_fingerprint(source)
        expected_fingerprint = _sha256_json(
            {
                "task": "chapter_summary",
                "prompt_version": job.prompt_version,
                "prompt_hash": job.prompt_hash,
                "source_page_id": source_id,
                "source_content_hash": source_hash,
            }
        )
        if job.input_fingerprint and expected_fingerprint != job.input_fingerprint:
            return (
                "failed",
                "",
                "来源或提示词已变化，等待新输入指纹任务",
                False,
            )
        existing_id = (job.result_json or {}).get("draft_page_id")
        resume_page = self.store.get_page(existing_id) if existing_id else None
        existing_page = resume_page or self._find_source_summary_page(source_id)
        if existing_page is not None and (
            existing_page.human_edited or existing_page.human_conflict
        ):
            reason = (
                "human_conflict" if existing_page.human_conflict else "human_edited"
            )
            job.result_json = {
                "draft_page_id": existing_page.id,
                "draft_slug": existing_page.slug,
                "skip_reason": reason,
            }
            return ("paused", reason, "", False)
        page = resume_page
        if page is not None:
            report["drafts"]["reused"] += 1
        else:
            generated_payload = (job.result_json or {}).get("generated_payload")
            if generated_payload is None:
                messages = build_generation_messages(
                    mode="source_summary",
                    prompt_version=job.prompt_version,
                    source_pages=[source],
                    source_page_id=source_id,
                )
                content = self.wiki._call_llm(messages, budget)
                generated_payload = parse_llm_json(content)
                job.result_json = {
                    **(job.result_json or {}),
                    "generated_payload": generated_payload,
                }
                self._persist_job_progress(job, now)
            try:
                draft = parse_draft_payload(generated_payload)
            except DraftValidationError as exc:
                raise DraftGenerationError(str(exc)) from exc
            draft = finalize_generated_draft(
                draft,
                mode="source_summary",
                prompt_version=job.prompt_version,
                requested_page_type="source_summary",
                source_pages=[source],
                source_page_id=source_id,
            )
            if existing_page is not None:
                draft.slug = existing_page.slug
                page = self.store.update_draft(existing_page.id, draft)
                report["drafts"]["reused"] += 1
            else:
                if not draft.slug:
                    draft.slug = (
                        f"source-summary-{_safe_slug_part(source_id)}-"
                        f"{job.input_fingerprint[:8]}"
                    )
                page = self.store.create_draft(draft)
                report["drafts"]["created"] += 1
            job.result_json = {
                "draft_page_id": page.id,
                "draft_slug": page.slug,
                "draft_hash": draft_content_hash(page),
                "input_fingerprint": job.input_fingerprint,
            }
            self._persist_job_progress(job, now)
            self.store.mark_sources_processed([source_id], now=now)
        page = self.store.get_page(page.id) or page
        publish_outcome = self._maybe_auto_publish(
            job, page, report, snapshot, topic_key=None
        )
        return publish_outcome

    def _run_topic_scan_job(
        self,
        job: AutoMaintenanceJob,
        now: float,
        snapshot: dict,
        budget: GenerationBudget,
        report: dict,
    ) -> tuple[str, str, str, bool]:
        canonical = snapshot.get("canonical") or {}
        candidates = (job.result_json or {}).get("candidates")
        if not isinstance(candidates, list):
            prompt_sources = [canonical[key] for key in sorted(canonical)]
            messages = build_topic_discovery_messages(
                prompt_version=job.prompt_version,
                source_pages=prompt_sources,
            )
            content = self.wiki._call_llm(messages, budget)
            candidates = parse_topic_discovery_json(content)
            job.result_json = {
                **(job.result_json or {}),
                "candidates": candidates,
            }
            self._persist_job_progress(job, now)
        existing_topics = self.store.list_topics()
        existing_pages = self.store.list_pages()
        existing_keys = {topic.topic_key for topic in existing_topics}
        existing_titles: set[str] = set()
        existing_topic_keys: set[str] = set()
        for topic in existing_topics:
            identities = topic_identity(
                topic.title, list(topic.aliases or []), topic.topic_type
            )
            existing_titles |= identities["titles"]
            existing_topic_keys |= identities["keys"]
            existing_keys.add(topic.topic_key)
        for page in existing_pages:
            identities = topic_identity(page.title, [], page.page_type)
            existing_titles |= identities["titles"]
            existing_topic_keys |= identities["keys"]
        draft_prompt_hash = prompt_template_hash(job.prompt_version, "draft")
        seen_titles: set[str] = set()
        seen_keys: set[str] = set()
        for raw in candidates:
            if not isinstance(raw, dict):
                report["topics"]["invalid"] += 1
                continue
            title = str(raw.get("title") or "").strip()
            topic_type = str(raw.get("topic_type") or "")
            if not title or topic_type not in TOPIC_TYPES:
                report["topics"]["invalid"] += 1
                continue
            alias_values = [
                str(alias).strip()
                for alias in (raw.get("aliases") or [])
                if isinstance(alias, str) and str(alias).strip()
            ]
            source_ids = sorted(
                {
                    str(source_id)
                    for source_id in (raw.get("source_page_ids") or [])
                    if str(source_id) in canonical
                }
            )
            if len(source_ids) < 2:
                report["topics"]["invalid"] += 1
                continue
            identities = topic_identity(title, alias_values, topic_type)
            topic_key = identities["topic_key"]
            if (
                topic_key in seen_keys
                or identities["titles"] & seen_titles
                or identities["keys"] & seen_keys
            ):
                report["topics"]["deduped"] += 1
                continue
            existing = self.store.get_topic(topic_key)
            if existing is None and (
                identities["titles"] & existing_titles
                or identities["keys"] & existing_topic_keys
                or topic_key in existing_keys
            ):
                for candidate_existing in existing_topics:
                    existing_identity = topic_identity(
                        candidate_existing.title,
                        list(candidate_existing.aliases or []),
                        candidate_existing.topic_type,
                    )
                    if (
                        identities["titles"]
                        & (
                            existing_identity["titles"]
                            | {candidate_existing.normalized_title}
                        )
                        or identities["keys"]
                        & (
                            existing_identity["keys"]
                            | {candidate_existing.topic_key}
                        )
                    ):
                        existing = candidate_existing
                        topic_key = candidate_existing.topic_key
                        break
                if existing is None:
                    report["topics"]["deduped"] += 1
                    seen_keys |= identities["keys"] | {topic_key}
                    seen_titles |= identities["titles"]
                    continue
            if existing is not None:
                topic_key = existing.topic_key
                if existing.status == "archived":
                    report["topics"]["deduped"] += 1
                    seen_keys |= identities["keys"] | {topic_key}
                    seen_titles |= identities["titles"]
                    continue
            effective_type = existing.topic_type if existing is not None else topic_type
            source_fingerprints = [
                {
                    "page_id": source_id,
                    "content_hash": content_fingerprint(canonical[source_id]),
                }
                for source_id in source_ids
            ]
            candidate_fp = _sha256_json(
                {
                    "task": "topic_draft",
                    "prompt_version": job.prompt_version,
                    "prompt_hash": draft_prompt_hash,
                    "topic_type": effective_type,
                    "topic_key": topic_key,
                    "sources": source_fingerprints,
                }
            )
            existing = self.store.get_topic(topic_key)
            if existing is not None:
                if existing.status == "archived":
                    report["topics"]["deduped"] += 1
                    continue
                if existing.input_fingerprint == candidate_fp and existing.status in (
                    "draft",
                    "published",
                ):
                    report["topics"]["deduped"] += 1
                    continue
                if existing.wiki_page_slug:
                    page = next(
                        (
                            item
                            for item in self.store.list_pages()
                            if item.slug == existing.wiki_page_slug
                        ),
                        None,
                    )
                    if page is not None and (
                        page.human_edited or page.human_conflict
                    ):
                        reason = (
                            "human_conflict"
                            if page.human_conflict
                            else "human_edited"
                        )
                        job_key = _sha256_json(
                            {
                                "job_type": "topic_draft",
                                "target": topic_key,
                                "input_fingerprint": candidate_fp,
                            }
                        )
                        paused_job, created = self._create_job_once(
                            AutoMaintenanceJob(
                                job_key=job_key,
                                job_type="topic_draft",
                                status="paused",
                                pause_reason=reason,
                                cycle_id=job.cycle_id,
                                input_fingerprint=candidate_fp,
                                prompt_version=job.prompt_version,
                                prompt_hash=draft_prompt_hash,
                                available_at=now,
                                result_json={
                                    "topic_key": topic_key,
                                    "draft_page_id": page.id,
                                    "draft_slug": page.slug,
                                    "skip_reason": reason,
                                },
                                created_at=now,
                                updated_at=now,
                            )
                        )
                        if created and paused_job.status == "paused":
                            self._mark_paused_in_report(report, reason)
                            if self.config.auto_publish:
                                report["auto_publish"]["skipped"] += 1
                                report["auto_publish"]["reasons"][reason] += 1
                                report["drafts"]["awaiting_review"] += 1
                        continue
                topic = existing
                topic.title = title or topic.title
                topic.normalized_title = identities["normalized_title"]
                topic.aliases = sorted(
                    set(topic.aliases or []) | set(identities["aliases"])
                )
                topic.input_fingerprint = candidate_fp
                topic.prompt_version = job.prompt_version
                topic.prompt_hash = draft_prompt_hash
                topic.source_fingerprints = source_fingerprints
                topic.status = (
                    "published"
                    if topic.status == "published"
                    else "discovered"
                )
                topic.updated_at = now
                topic = self.store.save_topic(topic)
                report["topics"]["updated"] += 1
            else:
                topic = self.store.save_topic(
                    WikiTopic(
                        topic_key=topic_key,
                        topic_type=topic_type,
                        title=title,
                        normalized_title=identities["normalized_title"],
                        aliases=identities["aliases"],
                        status="discovered",
                        input_fingerprint=candidate_fp,
                        prompt_version=job.prompt_version,
                        prompt_hash=draft_prompt_hash,
                        source_fingerprints=source_fingerprints,
                        created_at=now,
                        updated_at=now,
                    )
                )
                report["topics"]["discovered"] += 1
            seen_keys |= {topic_key, *identities["keys"]}
            seen_titles |= identities["titles"]
            for value in [title, *alias_values]:
                norm = normalize_topic_text(value)
                if norm:
                    seen_titles.add(norm)
            job_key = _sha256_json(
                {
                    "job_type": "topic_draft",
                    "target": topic_key,
                    "input_fingerprint": candidate_fp,
                }
            )
            self._create_job_once(
                AutoMaintenanceJob(
                    job_key=job_key,
                    job_type="topic_draft",
                    status="pending",
                    cycle_id=job.cycle_id,
                    input_fingerprint=candidate_fp,
                    prompt_version=job.prompt_version,
                    prompt_hash=draft_prompt_hash,
                    available_at=now,
                    result_json={"topic_key": topic_key},
                    created_at=now,
                    updated_at=now,
                )
            )
        return ("done", "", "", False)

    def _find_topic_page(self, topic: WikiTopic) -> WikiPage | None:
        pages = self.store.list_pages()
        if topic.wiki_page_slug:
            for page in pages:
                if page.slug == topic.wiki_page_slug:
                    return page
        for page in pages:
            if (
                page.page_type == topic.topic_type
                and normalize_topic_text(page.title) == topic.normalized_title
            ):
                return page
        return None

    def _run_topic_draft_job(
        self,
        job: AutoMaintenanceJob,
        now: float,
        snapshot: dict,
        budget: GenerationBudget,
        report: dict,
    ) -> tuple[str, str, str, bool]:
        topic_key = (job.result_json or {}).get("topic_key")
        topic = self.store.get_topic(topic_key) if topic_key else None
        if topic is None:
            return ("failed", "", "主题记录不存在", False)
        if topic.status == "archived":
            return ("done", "", "", False)
        if (
            topic.input_fingerprint
            and job.input_fingerprint
            and topic.input_fingerprint != job.input_fingerprint
        ):
            return ("failed", "", "主题输入指纹已更新", False)
        canonical = snapshot.get("canonical") or {}
        source_ids = [
            str(item.get("page_id") or "")
            for item in (topic.source_fingerprints or [])
            if isinstance(item, dict) and str(item.get("page_id") or "") in canonical
        ]
        source_ids = sorted(set(source_ids))
        if len(source_ids) < 2:
            return ("paused", "source_removed", "相关规范来源不足", False)
        existing_id = (job.result_json or {}).get("draft_page_id")
        resume_page = self.store.get_page(existing_id) if existing_id else None
        existing_page = resume_page or self._find_topic_page(topic)
        if existing_page is not None and (
            existing_page.human_edited or existing_page.human_conflict
        ):
            reason = (
                "human_conflict" if existing_page.human_conflict else "human_edited"
            )
            job.result_json = {
                **(job.result_json or {}),
                "topic_key": topic_key,
                "draft_page_id": existing_page.id,
                "draft_slug": existing_page.slug,
                "skip_reason": reason,
            }
            return ("paused", reason, "", False)
        page = resume_page
        if page is not None:
            report["drafts"]["reused"] += 1
        else:
            payload = (job.result_json or {}).get("generated_payload")
            if payload is None:
                source_pages = [canonical[source_id] for source_id in source_ids]
                messages = build_generation_messages(
                    mode="topic",
                    prompt_version=job.prompt_version,
                    source_pages=source_pages,
                    topic=topic.title,
                    page_type=topic.topic_type,
                )
                content = self.wiki._call_llm(messages, budget)
                payload = parse_llm_json(content)
                job.result_json = {
                    **(job.result_json or {}),
                    "topic_key": topic_key,
                    "generated_payload": payload,
                }
                self._persist_job_progress(job, now)
            try:
                draft = parse_draft_payload(payload)
            except DraftValidationError as exc:
                raise DraftGenerationError(str(exc)) from exc
            source_pages = [canonical[source_id] for source_id in source_ids]
            draft = finalize_generated_draft(
                draft,
                mode="topic",
                prompt_version=job.prompt_version,
                requested_page_type=topic.topic_type,
                source_pages=source_pages,
                selected_source_ids=source_ids,
            )
            if existing_page is not None:
                draft.slug = existing_page.slug
                page = self.store.update_draft(existing_page.id, draft)
                report["drafts"]["reused"] += 1
            else:
                if not draft.slug:
                    draft.slug = f"topic-{_sha256_text(topic.topic_key)[:12]}"
                page = self.store.create_draft(draft)
                report["drafts"]["created"] += 1
            job.result_json = {
                "topic_key": topic_key,
                "draft_page_id": page.id,
                "draft_slug": page.slug,
                "draft_hash": draft_content_hash(page),
                "input_fingerprint": job.input_fingerprint,
            }
            self._persist_job_progress(job, now)
            report["topics"]["drafts_created"] += 1
            topic.wiki_page_slug = page.slug
            topic.input_fingerprint = job.input_fingerprint
            topic.status = "draft"
            topic.last_error = ""
            topic.updated_at = now
            topic = self.store.save_topic(topic)
        if page is not None:
            if topic.status == "failed":
                topic.status = "published" if page.status == "published" else "draft"
            if page.slug:
                topic.wiki_page_slug = page.slug
            if topic.last_error:
                topic.last_error = ""
            topic.updated_at = now
            topic = self.store.save_topic(topic)
        page = self.store.get_page(page.id) or page
        outcome = self._maybe_auto_publish(
            job, page, report, snapshot, topic_key=topic.topic_key
        )
        if outcome[0] == "done":
            refreshed_topic = self.store.get_topic(topic.topic_key)
            refreshed_page = self.store.get_page(page.id)
            if (
                refreshed_topic is not None
                and refreshed_page is not None
                and refreshed_page.status == "published"
            ):
                refreshed_topic.status = "published"
                refreshed_topic.wiki_page_slug = refreshed_page.slug
                refreshed_topic.updated_at = now
                self.store.save_topic(refreshed_topic)
        return outcome

    def _draft_binding_error(
        self,
        job: AutoMaintenanceJob,
        page: WikiPage,
        snapshot: dict,
        topic_key: str | None,
    ) -> str:
        result = job.result_json or {}
        recorded_fp = str(result.get("input_fingerprint") or "")
        if (
            recorded_fp
            and job.input_fingerprint
            and recorded_fp != job.input_fingerprint
        ):
            return "input_fingerprint_mismatch"
        recorded_hash = str(result.get("draft_hash") or "")
        if recorded_hash and draft_content_hash(page) != recorded_hash:
            return "draft_hash_mismatch"
        canonical = snapshot.get("canonical") or {}
        if job.job_type == "chapter_summary":
            source = canonical.get(job.source_page_id)
            if source is None:
                return "source_not_canonical"
            expected = _sha256_json(
                {
                    "task": "chapter_summary",
                    "prompt_version": job.prompt_version,
                    "prompt_hash": job.prompt_hash,
                    "source_page_id": job.source_page_id,
                    "source_content_hash": content_fingerprint(source),
                }
            )
            if job.input_fingerprint and expected != job.input_fingerprint:
                return "input_fingerprint_mismatch"
            if page.page_type != "source_summary":
                return "page_type_mismatch"
            if list(page.source_page_ids) != [job.source_page_id]:
                return "source_binding_mismatch"
            if page.prompt_version != job.prompt_version:
                return "prompt_version_mismatch"
        elif job.job_type == "topic_draft" and topic_key:
            topic = self.store.get_topic(topic_key)
            if topic is None:
                return "topic_missing"
            if job.input_fingerprint and topic.input_fingerprint != job.input_fingerprint:
                return "topic_fingerprint_mismatch"
            if page.page_type != topic.topic_type:
                return "page_type_mismatch"
            if topic.wiki_page_slug and page.slug != topic.wiki_page_slug:
                return "topic_slug_mismatch"
            topic_source_ids = sorted(
                {
                    str(item.get("page_id") or "")
                    for item in (topic.source_fingerprints or [])
                    if isinstance(item, dict)
                    and str(item.get("page_id") or "") in canonical
                }
            )
            if len(topic_source_ids) < 2:
                return "source_binding_mismatch"
            if sorted(page.source_page_ids) != topic_source_ids:
                return "source_binding_mismatch"
        return ""

    def _maybe_auto_publish(
        self,
        job: AutoMaintenanceJob,
        page: WikiPage,
        report: dict,
        snapshot: dict,
        *,
        topic_key: str | None,
    ) -> tuple[str, str, str, bool]:
        if not self.config.auto_publish:
            report["drafts"]["awaiting_review"] += 1
            return ("done", "", "", False)
        page = self.store.get_page(page.id) or page
        if page.human_conflict or page.human_edited:
            reason = "human_conflict" if page.human_conflict else "human_edited"
            report["auto_publish"]["skipped"] += 1
            report["auto_publish"]["reasons"][reason] += 1
            report["drafts"]["awaiting_review"] += 1
            job.result_json = {
                **(job.result_json or {}),
                "publish_skipped": reason,
            }
            return ("paused", reason, "", False)
        binding_error = self._draft_binding_error(job, page, snapshot, topic_key)
        if binding_error:
            report["auto_publish"]["skipped"] += 1
            report["auto_publish"]["reasons"]["validation_failed"] += 1
            report["drafts"]["awaiting_review"] += 1
            job.result_json = {
                **(job.result_json or {}),
                "publish_skipped": "validation_failed",
                "publish_error_codes": [binding_error],
            }
            return ("done", "", "", False)
        if (
            page.status == "published"
            and page.approved_content_hash == draft_content_hash(page)
        ):
            report["drafts"]["reused"] += 1
            return ("done", "", "", False)
        try:
            audit = self.wiki.audit_draft(page.id)
        except HumanConflictError as exc:
            updated = self.store.get_page(page.id)
            reason = (
                "human_conflict"
                if updated is not None and updated.human_conflict
                else "human_edited"
            )
            report["auto_publish"]["skipped"] += 1
            report["auto_publish"]["reasons"][reason] += 1
            report["drafts"]["awaiting_review"] += 1
            job.result_json = {
                **(job.result_json or {}),
                "publish_skipped": reason,
            }
            return ("paused", reason, self._safe(exc), False)
        if not audit.get("ok"):
            codes = sorted(
                {
                    str(error.get("code") or "")
                    for error in (audit.get("errors") or [])
                    if isinstance(error, dict)
                }
                - {""}
            )
            report["auto_publish"]["skipped"] += 1
            report["auto_publish"]["reasons"]["validation_failed"] += 1
            report["drafts"]["awaiting_review"] += 1
            job.result_json = {
                **(job.result_json or {}),
                "publish_skipped": "validation_failed",
                "publish_error_codes": codes,
            }
            return ("done", "", "", False)
        try:
            approved = self.wiki.approve_draft(page.id, actor="auto-maintenance")
            published = self.wiki.publish([page.id], actor="auto-maintenance")
        except HumanConflictError as exc:
            updated = self.store.get_page(page.id)
            reason = (
                "human_conflict"
                if updated is not None and updated.human_conflict
                else "human_edited"
            )
            report["auto_publish"]["skipped"] += 1
            report["auto_publish"]["reasons"][reason] += 1
            report["drafts"]["awaiting_review"] += 1
            job.result_json = {
                **(job.result_json or {}),
                "publish_skipped": reason,
            }
            return ("paused", reason, self._safe(exc), False)
        except AuditBlockedError as exc:
            report["auto_publish"]["skipped"] += 1
            report["auto_publish"]["reasons"]["validation_failed"] += 1
            report["drafts"]["awaiting_review"] += 1
            job.result_json = {
                **(job.result_json or {}),
                "publish_skipped": "validation_failed",
            }
            return ("done", "", "", False)
        published_items = published.get("published") or [{}]
        first = published_items[0] if published_items else {}
        refreshed = self.store.get_page(page.id) or page
        job.result_json = {
            **(job.result_json or {}),
            "published": {
                "revision": refreshed.revision,
                "docmost_page_id": first.get("docmost_page_id", ""),
                "docmost_slug_id": first.get("docmost_slug_id", ""),
                "draft_hash": draft_content_hash(refreshed),
                "approved_by": approved.get("approved_by", "auto-maintenance"),
            },
        }
        report["auto_publish"]["published"] += 1
        return ("done", "", "", False)

    def _sync_organizer_report(self, report: dict, result_json: dict) -> None:
        suggestions = result_json.get("suggestions")
        if not isinstance(suggestions, list):
            return
        report["organizer"]["suggestions"] = len(suggestions)
        for key in report["organizer"]["by_type"]:
            report["organizer"]["by_type"][key] = 0
        for suggestion in suggestions:
            if not isinstance(suggestion, dict):
                continue
            kind = suggestion.get("type")
            if kind in report["organizer"]["by_type"]:
                report["organizer"]["by_type"][kind] += 1

    def _build_organizer_suggestions(
        self, now: float, state_fingerprint: str
    ) -> list[dict]:
        pages = self.store.list_pages()
        suggestions: list[dict] = []
        by_title: dict[str, list[WikiPage]] = {}
        for page in pages:
            norm = normalize_topic_text(page.title)
            if norm:
                by_title.setdefault(norm, []).append(page)
        for norm, group in sorted(by_title.items()):
            if len(group) < 2:
                continue
            group.sort(key=lambda page: (page.status, page.created_at, page.id))
            target_pages = [
                {
                    "page_id": page.id,
                    "slug": page.slug,
                    "status": page.status,
                    "revision": page.revision,
                }
                for page in group
            ]
            target_keys = sorted(page.slug for page in group)
            evidence = _sha256_json(
                {
                    "type": "merge",
                    "targets": target_pages,
                    "state": state_fingerprint,
                }
            )
            suggestion_id = "org-" + evidence[:16]
            suggestions.append(
                {
                    "suggestion_id": suggestion_id,
                    "type": "merge",
                    "target_keys": target_keys,
                    "page_ids": sorted(page.id for page in group),
                    "wiki_page_slugs": target_keys,
                    "targets": target_pages,
                    "fingerprint": evidence,
                    "state_fingerprint": state_fingerprint,
                    "summary": f"合并重复标题页面: {', '.join(target_keys)}",
                    "status": "open",
                    "created_at": now,
                }
            )
            published = [page for page in group if page.status == "published"]
            others = [page for page in group if page.status != "published"]
            if published and others:
                canonical = published[0]
                redirect_targets = [
                    {
                        "page_id": page.id,
                        "slug": page.slug,
                        "revision": page.revision,
                    }
                    for page in others
                ]
                redirect_fp = _sha256_json(
                    {
                        "type": "redirect",
                        "targets": redirect_targets,
                        "canonical": canonical.slug,
                        "state": state_fingerprint,
                    }
                )
                suggestions.append(
                    {
                        "suggestion_id": "org-" + redirect_fp[:16],
                        "type": "redirect",
                        "target_keys": sorted(page.slug for page in others),
                        "page_ids": sorted(page.id for page in others),
                        "wiki_page_slugs": sorted(page.slug for page in others),
                        "canonical_slug": canonical.slug,
                        "targets": redirect_targets,
                        "fingerprint": redirect_fp,
                        "state_fingerprint": state_fingerprint,
                        "summary": f"将重复草稿重定向到 {canonical.slug}",
                        "status": "open",
                        "created_at": now,
                    }
                )
        for page in sorted(pages, key=lambda item: item.id):
            has_conflict_items = any(
                (item.conflict_group or "").strip() for item in page.items
            )
            if page.human_conflict or page.human_edited or has_conflict_items:
                target = [
                    {
                        "page_id": page.id,
                        "slug": page.slug,
                        "revision": page.revision,
                        "human_conflict": page.human_conflict,
                        "human_edited": page.human_edited,
                        "has_conflict_items": has_conflict_items,
                    }
                ]
                fp = _sha256_json(
                    {"type": "conflict", "targets": target, "state": state_fingerprint}
                )
                suggestions.append(
                    {
                        "suggestion_id": "org-" + fp[:16],
                        "type": "conflict",
                        "target_keys": [page.slug],
                        "page_ids": [page.id],
                        "wiki_page_slugs": [page.slug],
                        "targets": target,
                        "fingerprint": fp,
                        "state_fingerprint": state_fingerprint,
                        "summary": f"页面存在冲突或人工保护需要人工确认: {page.slug}",
                        "status": "open",
                        "created_at": now,
                    }
                )
        published_pages = [page for page in pages if page.status == "published"]
        slugs = [page.slug for page in published_pages]
        index_reasons: list[str] = []
        if len(slugs) != len(set(slugs)):
            index_reasons.append("duplicate_published_slug")
        if any(
            not page.docmost_page_id
            or not page.docmost_slug_id
            or not page.published_content_hash
            for page in published_pages
        ):
            index_reasons.append("published_metadata_incomplete")
        if index_reasons:
            target = [
                {
                    "page_id": page.id,
                    "slug": page.slug,
                    "status": page.status,
                    "docmost_page_id": page.docmost_page_id,
                    "published_content_hash": page.published_content_hash,
                }
                for page in sorted(published_pages, key=lambda item: item.id)
            ]
            fp = _sha256_json(
                {
                    "type": "index_consistency",
                    "reasons": index_reasons,
                    "targets": target,
                    "state": state_fingerprint,
                }
            )
            suggestions.append(
                {
                    "suggestion_id": "org-" + fp[:16],
                    "type": "index_consistency",
                    "target_keys": sorted(page.slug for page in published_pages),
                    "page_ids": sorted(page.id for page in published_pages),
                    "wiki_page_slugs": sorted(page.slug for page in published_pages),
                    "targets": target,
                    "reasons": index_reasons,
                    "fingerprint": fp,
                    "state_fingerprint": state_fingerprint,
                    "summary": "重建 Wiki 根索引目录以匹配已发布页面",
                    "status": "open",
                    "created_at": now,
                }
            )
        return suggestions

    def _run_organizer_job(
        self,
        job: AutoMaintenanceJob,
        now: float,
        snapshot: dict,
        report: dict,
    ) -> tuple[str, str, str, bool]:
        suggestions = self._build_organizer_suggestions(
            now, job.input_fingerprint or self._wiki_state_fingerprint()
        )
        previous_states: dict[str, dict] = {}
        for old_job in sorted(
            (
                item
                for item in self.store.list_jobs(job_type="organizer")
                if item.status == "done" and item.id != job.id
            ),
            key=lambda item: item.id,
        ):
            for suggestion in (old_job.result_json or {}).get("suggestions") or []:
                if isinstance(suggestion, dict) and suggestion.get("suggestion_id"):
                    previous_states[suggestion["suggestion_id"]] = suggestion
        for suggestion in suggestions:
            previous = previous_states.get(suggestion["suggestion_id"])
            if previous and previous.get("status") in (
                "applied",
                "acknowledged",
                "skipped",
            ):
                suggestion["status"] = previous["status"]
                for field in ("applied_at", "applied_by", "apply_result"):
                    if field in previous:
                        suggestion[field] = previous[field]
        job.result_json = {
            **(job.result_json or {}),
            "suggestions": suggestions,
            "state_fingerprint": job.input_fingerprint,
        }
        self._sync_organizer_report(report, job.result_json)
        return ("done", "", "", False)

    def _run_periodic_job(
        self,
        job: AutoMaintenanceJob,
        now: float,
        report: dict,
    ) -> tuple[str, str, str, bool]:
        pages = self.store.list_pages()
        findings = 0
        if job.job_type == "lint":
            for page in pages:
                if any(not citation.verified for citation in page.citations) or any(
                    not link.resolved for link in page.links
                ):
                    findings += 1
            report["lint"]["findings"] = findings
            job.result_json = {
                "findings": findings,
                "pages": len(pages),
                "kind": "lint",
            }
        else:
            norm_titles: dict[str, int] = {}
            for page in pages:
                norm = normalize_topic_text(page.title)
                if norm:
                    norm_titles[norm] = norm_titles.get(norm, 0) + 1
            findings += sum(1 for count in norm_titles.values() if count > 1)
            findings += sum(
                1 for topic in self.store.list_topics() if topic.status == "failed"
            )
            report["dream"]["findings"] = findings
            job.result_json = {
                "findings": findings,
                "pages": len(pages),
                "kind": "dream",
            }
        return ("done", "", "", False)

    def health_status(self) -> dict:
        cfg = self.config
        budget = {
            "calls": 0,
            "tokens": 0,
            "budget_max_calls": cfg.max_calls,
            "budget_max_tokens": cfg.max_tokens,
            "budget_exhausted": False,
        }
        auto_publish = {
            "enabled": cfg.auto_publish,
            "published": 0,
            "skipped": 0,
            "rolled_back": 0,
        }
        queue = {
            "pending": 0,
            "applying": 0,
            "failed": 0,
            "paused": 0,
            "done": 0,
            "paused_reasons": {},
        }
        if not cfg.effective:
            return {
                "configured": cfg.auto_maintenance,
                "enabled": False,
                "effective": False,
                "scheduler_running": False,
                "status": "disabled",
                "schema_ready": False,
                "current_cycle": None,
                "latest_cycle_report": None,
                "queue": queue,
                "retries": 0,
                "timeouts": 0,
                "deferred": 0,
                "llm": budget,
                "auto_publish": auto_publish,
                "comments_soft_edge": COMMENTS_SOFT_EDGE_STATUS,
                "last_error": self.last_error or "",
            }
        latest_report = self.last_cycle_report
        latest_cycle = None
        schema_ready = bool(
            self.schema_ready or getattr(self.store, "auto_schema_ready", False)
        )
        try:
            counts = self.store.auto_maintenance_counts()
            job_counts = counts.get("jobs") or {}
            queue = {
                "pending": int(job_counts.get("pending", 0)),
                "applying": int(job_counts.get("applying", 0)),
                "failed": int(job_counts.get("failed", 0)),
                "paused": int(job_counts.get("paused", 0)),
                "done": int(job_counts.get("done", 0)),
                "paused_reasons": dict(counts.get("paused_reasons") or {}),
            }
            stored_cycle = counts.get("latest_cycle")
            if stored_cycle is not None:
                latest_cycle = {
                    "cycle_id": stored_cycle.cycle_id,
                    "trigger": stored_cycle.trigger,
                    "actor": stored_cycle.actor,
                    "status": stored_cycle.status,
                    "started_at": stored_cycle.started_at,
                    "finished_at": stored_cycle.finished_at,
                    "llm_calls": stored_cycle.llm_calls,
                    "llm_tokens": stored_cycle.llm_tokens,
                    "budget_max_calls": stored_cycle.budget_max_calls,
                    "budget_max_tokens": stored_cycle.budget_max_tokens,
                    "budget_exhausted": stored_cycle.budget_exhausted,
                    "report": stored_cycle.report,
                    "error": stored_cycle.error,
                }
                if latest_report is None:
                    latest_report = copy.deepcopy(stored_cycle.report or None)
        except Exception as exc:
            self.record_error(exc)
        if latest_report:
            report_llm = latest_report.get("llm") or {}
            budget = {
                "calls": int(report_llm.get("calls", 0) or 0),
                "tokens": int(report_llm.get("tokens", 0) or 0),
                "budget_max_calls": int(
                    report_llm.get("budget_max_calls", cfg.max_calls) or 0
                ),
                "budget_max_tokens": int(
                    report_llm.get("budget_max_tokens", cfg.max_tokens) or 0
                ),
                "budget_exhausted": bool(report_llm.get("exhausted", False)),
            }
            report_publish = latest_report.get("auto_publish") or {}
            auto_publish = {
                "enabled": cfg.auto_publish,
                "published": int(report_publish.get("published", 0) or 0),
                "skipped": int(report_publish.get("skipped", 0) or 0),
                "rolled_back": int(report_publish.get("rolled_back", 0) or 0),
            }
        if self.current_cycle:
            current_cycle = dict(self.current_cycle)
        elif latest_cycle:
            current_cycle = {
                "cycle_id": latest_cycle["cycle_id"],
                "trigger": latest_cycle["trigger"],
                "started_at": latest_cycle["started_at"],
                "status": latest_cycle["status"],
            }
        else:
            current_cycle = None
        latest_error = self.last_error
        if not latest_error and latest_cycle:
            latest_error = latest_cycle.get("error") or ""
        if not latest_error and latest_report:
            errors = latest_report.get("errors") or []
            if errors:
                latest_error = str(errors[0].get("message") or "")
        status_text = "idle"
        if self.current_cycle:
            status_text = "running"
        elif latest_error or (latest_cycle and latest_cycle.get("status") == "failed"):
            status_text = "error"
        elif not schema_ready:
            status_text = "error"
        return {
            "configured": cfg.auto_maintenance,
            "enabled": cfg.effective,
            "effective": cfg.effective,
            "scheduler_running": bool(self.scheduler_running),
            "status": status_text,
            "schema_ready": schema_ready,
            "current_cycle": current_cycle,
            "latest_cycle_report": copy.deepcopy(latest_report),
            "queue": queue,
            "retries": int((latest_report or {}).get("retries", 0) or 0),
            "timeouts": int((latest_report or {}).get("timeouts", 0) or 0),
            "deferred": int((latest_report or {}).get("deferred", 0) or 0),
            "llm": budget,
            "auto_publish": auto_publish,
            "comments_soft_edge": COMMENTS_SOFT_EDGE_STATUS,
            "last_error": self._safe(latest_error) if latest_error else "",
        }

    def admin_status(self) -> dict:
        payload = self.health_status()
        if not self.config.effective:
            payload["pending_changes"] = {
                "pending": 0,
                "applying": 0,
                "failed": 0,
                "paused": 0,
                "done": 0,
            }
            payload["organizer_suggestions_count"] = 0
            return payload
        counts = {}
        try:
            counts = self.store.auto_maintenance_counts()
        except Exception as exc:
            self.record_error(exc)
        payload["pending_changes"] = dict(counts.get("changes") or {})
        payload["organizer_suggestions_count"] = len(
            self.list_organizer_suggestions()
        )
        return payload

    def list_cycles(self, limit: int = 20) -> list[dict]:
        cycles = self.store.list_cycles(limit=max(1, min(int(limit or 20), 100)))
        return [
            {
                "cycle_id": cycle.cycle_id,
                "trigger": cycle.trigger,
                "actor": cycle.actor,
                "status": cycle.status,
                "started_at": cycle.started_at,
                "finished_at": cycle.finished_at,
                "llm_calls": cycle.llm_calls,
                "llm_tokens": cycle.llm_tokens,
                "budget_max_calls": cycle.budget_max_calls,
                "budget_max_tokens": cycle.budget_max_tokens,
                "budget_exhausted": cycle.budget_exhausted,
                "report": copy.deepcopy(cycle.report or {}),
                "error": self._safe(cycle.error) if cycle.error else "",
            }
            for cycle in cycles
        ]

    def list_queue(self, status: str | None = None) -> dict:
        counts = self.store.auto_maintenance_counts()
        jobs = [
            {
                "id": job.id,
                "job_type": job.job_type,
                "status": job.status,
                "pause_reason": job.pause_reason,
                "cycle_id": job.cycle_id,
                "pending_change_id": job.pending_change_id,
                "source_page_id": job.source_page_id,
                "input_fingerprint": job.input_fingerprint,
                "prompt_version": job.prompt_version,
                "attempts": job.attempts,
                "available_at": job.available_at,
                "claimed_at": job.claimed_at,
                "created_at": job.created_at,
                "updated_at": job.updated_at,
                "finished_at": job.finished_at,
                "last_error": self._safe(job.last_error) if job.last_error else "",
            }
            for job in self.store.list_jobs(status=status)
        ]
        changes = [
            {
                "id": change.id,
                "source_page_id": change.source_page_id,
                "change_type": change.change_type,
                "source_category": change.source_category,
                "content_hash": change.content_hash,
                "fingerprint": change.fingerprint,
                "status": change.status,
                "pause_reason": change.pause_reason,
                "attempts": change.attempts,
                "available_at": change.available_at,
                "created_at": change.created_at,
                "updated_at": change.updated_at,
                "last_error": self._safe(change.last_error)
                if change.last_error
                else "",
            }
            for change in self.store.list_pending_changes(status=status)
        ]
        return {
            "counts": {
                "jobs": counts.get("jobs") or {},
                "changes": counts.get("changes") or {},
                "paused_reasons": counts.get("paused_reasons") or {},
            },
            "jobs": jobs,
            "changes": changes,
        }

    def list_topics(self, limit: int = 100) -> list[dict]:
        topics = self.store.list_topics(limit=max(1, min(int(limit or 100), 500)))
        return [
            {
                "topic_key": topic.topic_key,
                "topic_type": topic.topic_type,
                "title": topic.title,
                "normalized_title": topic.normalized_title,
                "aliases": list(topic.aliases or []),
                "status": topic.status,
                "input_fingerprint": topic.input_fingerprint,
                "prompt_version": topic.prompt_version,
                "prompt_hash": topic.prompt_hash,
                "wiki_page_slug": topic.wiki_page_slug,
                "last_error": self._safe(topic.last_error)
                if topic.last_error
                else "",
                "created_at": topic.created_at,
                "updated_at": topic.updated_at,
            }
            for topic in topics
        ]

    def list_organizer_suggestions(self) -> list[dict]:
        merged: dict[str, dict] = {}
        jobs = [
            job
            for job in self.store.list_jobs(job_type="organizer")
            if job.status == "done"
        ]
        jobs.sort(key=lambda item: item.id)
        for job in jobs:
            for suggestion in (job.result_json or {}).get("suggestions") or []:
                if not isinstance(suggestion, dict):
                    continue
                suggestion_id = suggestion.get("suggestion_id")
                if not suggestion_id:
                    continue
                merged[str(suggestion_id)] = copy.deepcopy(suggestion)
        items = list(merged.values())
        items.sort(key=lambda item: (item.get("created_at", 0), item.get("suggestion_id", "")))
        return items

    def _find_suggestion_with_job(
        self, suggestion_id: str
    ) -> tuple[AutoMaintenanceJob, int, dict] | None:
        jobs = [
            job
            for job in self.store.list_jobs(job_type="organizer")
            if job.status == "done"
        ]
        jobs.sort(key=lambda item: item.id, reverse=True)
        for job in jobs:
            suggestions = (job.result_json or {}).get("suggestions")
            if not isinstance(suggestions, list):
                continue
            for index, suggestion in enumerate(suggestions):
                if (
                    isinstance(suggestion, dict)
                    and suggestion.get("suggestion_id") == suggestion_id
                ):
                    return job, index, copy.deepcopy(suggestion)
        return None

    def _suggestion_is_stale(self, suggestion: dict) -> bool:
        for target in suggestion.get("targets") or []:
            if not isinstance(target, dict):
                continue
            page_id = target.get("page_id")
            if not page_id:
                continue
            page = self.store.get_page(str(page_id))
            if page is None:
                return True
            if target.get("revision") is not None and page.revision != int(
                target.get("revision")
            ):
                return True
            if "status" in target and str(target.get("status") or "") != page.status:
                return True
            if "human_conflict" in target and bool(target["human_conflict"]) != bool(
                page.human_conflict
            ):
                return True
            if "human_edited" in target and bool(target["human_edited"]) != bool(
                page.human_edited
            ):
                return True
            if "docmost_page_id" in target and (
                str(target.get("docmost_page_id") or "") != page.docmost_page_id
            ):
                return True
            if "published_content_hash" in target and (
                str(target.get("published_content_hash") or "")
                != page.published_content_hash
            ):
                return True
        return False

    def apply_organizer_suggestion(
        self,
        suggestion_id: str,
        *,
        approved: bool = False,
        actor: str = "",
    ) -> dict:
        if not self.settings.llm_wiki_enabled:
            raise WikiDisabledError("LLM Wiki 功能未启用（LLM_WIKI_ENABLED=false）")
        if not approved:
            raise ApprovalRequiredError("应用 organizer 建议必须显式人工批准")
        found = self._find_suggestion_with_job(str(suggestion_id))
        if found is None:
            raise WikiNotFoundError(f"organizer 建议不存在: {suggestion_id}")
        job, index, suggestion = found
        if suggestion.get("status") == "applied":
            return {
                "suggestion_id": suggestion_id,
                "type": suggestion.get("type", ""),
                "status": "applied",
                "already_applied": True,
                "apply_result": suggestion.get("apply_result") or {},
            }
        if suggestion.get("status") in ("acknowledged", "skipped"):
            return {
                "suggestion_id": suggestion_id,
                "type": suggestion.get("type", ""),
                "status": suggestion.get("status"),
                "already_applied": True,
                "apply_result": suggestion.get("apply_result") or {},
            }
        if self._suggestion_is_stale(suggestion):
            raise SuggestionConflictError("organizer 建议目标已变化，请重新生成建议")
        now = float(self.clock())
        actor = actor or "unknown"
        kind = str(suggestion.get("type") or "")
        result: dict = {}
        if kind == "index_consistency":
            protected = [
                page
                for page in self.store.list_pages(status="published")
                if page.human_edited or page.human_conflict
            ]
            if protected:
                reason = (
                    "human_conflict"
                    if any(page.human_conflict for page in protected)
                    else "human_edited"
                )
                result = {
                    "updated": False,
                    "skipped": True,
                    "reason": reason,
                    "page_ids": sorted(page.id for page in protected),
                }
                self._update_suggestion_state(
                    job,
                    index,
                    suggestion,
                    status="skipped",
                    actor=actor,
                    now=now,
                    result=result,
                )
                return {
                    "suggestion_id": suggestion_id,
                    "type": kind,
                    "status": "skipped",
                    "actor": actor,
                    "apply_result": result,
                }
            result = self.wiki.rebuild_index(actor=actor)
            new_status = "applied"
        elif kind in ("merge", "redirect"):
            page_id = None
            for target in suggestion.get("targets") or []:
                if isinstance(target, dict) and target.get("page_id"):
                    page_id = target["page_id"]
                    break
            page = self.store.get_page(page_id) if page_id else None
            if page is None:
                raise SuggestionConflictError("organizer 建议目标页面不存在")
            payload = self.wiki.export_draft(page.id, format="json")
            suffix = "merge" if kind == "merge" else "redirect"
            draft_payload = {
                "title": f"{page.title}（{suffix} 草稿）",
                "slug": f"{page.slug}-{suffix}-{suggestion_id[-6:]}",
                "page_type": page.page_type,
                "summary": page.summary,
                "items": payload.get("items") or [],
                "citations": payload.get("citations") or [],
                "links": payload.get("links") or [],
                "meta": payload.get("meta") or {},
                "source_page_ids": payload.get("source_page_ids") or [],
                "prompt_version": page.prompt_version or self.config.prompt_version,
            }
            created = self.wiki.import_draft(draft_payload, actor=actor)
            audit = self.wiki.audit_draft(created["id"])
            if not audit.get("ok"):
                codes = sorted(
                    {
                        str(error.get("code") or "")
                        for error in (audit.get("errors") or [])
                        if isinstance(error, dict)
                    }
                    - {""}
                )
                result = {
                    "draft_id": created["id"],
                    "draft_slug": created["slug"],
                    "audit_ok": False,
                    "error_codes": codes,
                    "published": False,
                }
                self._update_suggestion_state(
                    job,
                    index,
                    suggestion,
                    status="open",
                    actor=actor,
                    now=now,
                    result=result,
                )
                raise DraftValidationError(
                    "organizer 草稿审计未通过: " + ",".join(codes)
                )
            result = {
                "draft_id": created["id"],
                "draft_slug": created["slug"],
                "audit_ok": True,
                "published": False,
            }
            new_status = "applied"
        elif kind == "conflict":
            result = {"acknowledged": True, "content_changed": False}
            new_status = "acknowledged"
        else:
            raise DraftValidationError(f"不支持的 organizer 建议类型: {kind}")
        self._update_suggestion_state(
            job,
            index,
            suggestion,
            status=new_status,
            actor=actor,
            now=now,
            result=result,
        )
        return {
            "suggestion_id": suggestion_id,
            "type": kind,
            "status": new_status,
            "actor": actor,
            "apply_result": result,
        }

    def _update_suggestion_state(
        self,
        job: AutoMaintenanceJob,
        index: int,
        suggestion: dict,
        *,
        status: str,
        actor: str,
        now: float,
        result: dict,
    ) -> None:
        current_job = self.store.get_job(job.id) or job
        result_json = copy.deepcopy(current_job.result_json or {})
        suggestions = result_json.get("suggestions")
        if not isinstance(suggestions, list) or index >= len(suggestions):
            return
        entry = suggestions[index]
        if not isinstance(entry, dict):
            return
        entry["status"] = status
        entry["applied_at"] = now
        entry["applied_by"] = actor
        entry["apply_result"] = result
        current_job.result_json = result_json
        current_job.updated_at = now
        self.store.update_job(current_job)


class WikiAutoMaintenanceScheduler:
    def __init__(
        self,
        service: WikiAutoMaintenanceService,
        *,
        clock: Callable[[], float] | None = None,
        wait_fn: Callable[[float], Awaitable[None]] | None = None,
        sleep_fn: Callable[[float], Awaitable[None]] | None = None,
        sleep: Callable[[float], Awaitable[None]] | None = None,
        stop_event: asyncio.Event | None = None,
    ):
        self.service = service
        self.clock = clock or service.clock
        self._wait_fn = wait_fn or sleep_fn or sleep
        self._provided_stop_event = stop_event
        self._task: asyncio.Task | None = None
        self._stop_event: asyncio.Event | None = None
        self._running = False

    @property
    def running(self) -> bool:
        return bool(self._running)

    def start(self) -> asyncio.Task | None:
        if not self.service.config.effective:
            return None
        if self._task is not None and not self._task.done():
            return self._task
        self._stop_event = self._provided_stop_event or asyncio.Event()
        self._running = True
        self.service.scheduler_running = True
        self._task = asyncio.create_task(self._run_loop())
        return self._task

    async def _stoppable_wait(self, seconds: float) -> None:
        if self._wait_fn is not None:
            await self._wait_fn(seconds)
            return
        if seconds <= 0:
            await asyncio.sleep(0)
            return
        event = self._stop_event
        if event is None:
            await asyncio.sleep(seconds)
            return
        try:
            await asyncio.wait_for(event.wait(), timeout=seconds)
        except asyncio.TimeoutError:
            pass

    async def _run_once(self, trigger: str, started: float) -> None:
        try:
            await asyncio.to_thread(
                self.service.run_cycle,
                trigger=trigger,
                actor="auto-maintenance",
                now=started,
                raise_if_busy=False,
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self.service.record_error(exc)

    async def _run_loop(self) -> None:
        last_started = float(self.clock())
        try:
            if self._stop_event is None or not self._stop_event.is_set():
                await self._run_once("startup", last_started)
            while self._stop_event is not None and not self._stop_event.is_set():
                now = float(self.clock())
                wait = max(
                    0.0,
                    float(self.service.config.scan_interval) - (now - last_started),
                )
                await self._stoppable_wait(wait)
                if self._stop_event is None or self._stop_event.is_set():
                    break
                last_started = float(self.clock())
                await self._run_once("schedule", last_started)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self.service.record_error(exc)
        finally:
            self._running = False
            self.service.scheduler_running = False

    async def stop(self) -> None:
        if self._stop_event is not None:
            self._stop_event.set()
        task = self._task
        if task is not None and not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        self._task = None
        self._running = False
        self.service.scheduler_running = False
