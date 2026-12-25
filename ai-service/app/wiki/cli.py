import argparse
import json
import sys
from dataclasses import replace

from ..config import Settings
from .auto_maintenance import WikiAutoMaintenanceService
from .errors import WikiError, sanitize_error_text
from .service import WikiService
from .store import MemoryWikiStore, PostgresWikiStore


def _add_common_arguments(parser: argparse.ArgumentParser, *, suppress: bool = False) -> None:
    default = argparse.SUPPRESS if suppress else None
    parser.add_argument(
        "--database-url",
        default=default,
        help="PostgreSQL 连接串（默认读取 DATABASE_URL）",
    )
    parser.add_argument(
        "--canonical-file",
        default=default,
        help="规范页决定文件路径（默认读取 LLM_WIKI_CANONICAL_FILE）",
    )
    parser.add_argument(
        "--memory",
        action="store_true",
        default=argparse.SUPPRESS if suppress else False,
        help="使用内存 Wiki store（仅用于本地演示/测试）",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m app.wiki.cli",
        description="LLM Wiki 管理与发布命令行（默认关闭，遵循 LLM_WIKI_* 配置）",
    )
    _add_common_arguments(parser)
    subparsers = parser.add_subparsers(dest="command", required=True)

    def add_sub(name: str, help_text: str):
        sub = subparsers.add_parser(name, help=help_text)
        _add_common_arguments(sub, suppress=True)
        return sub

    add_sub("schema", "幂等创建 wiki_* 表")
    add_sub("sync-sources", "同步源页指纹与规范分类")
    p_list = add_sub("list-drafts", "列出 Wiki 草稿")
    p_list.add_argument("--status", default=None, choices=["draft", "approved", "published"])

    p_gen = add_sub("generate", "按来源页或主题生成结构化草稿")
    p_gen.add_argument("--source-page-id", default="")
    p_gen.add_argument("--topic", default="")
    p_gen.add_argument("--page-type", default="synthesis")
    p_gen.add_argument("--slug", default=None)
    p_gen.add_argument("--title", default=None)
    p_gen.add_argument("--source-id", action="append", default=[])

    p_export = add_sub("export", "导出草稿 JSON 或 Markdown")
    p_export.add_argument("page_id")
    p_export.add_argument("--format", choices=["json", "markdown"], default="json")

    p_import = add_sub("import", "从结构化 JSON 文件导入新草稿")
    p_import.add_argument("file")

    p_revise = add_sub("revise", "用结构化 JSON 文件修订已有草稿")
    p_revise.add_argument("page_id")
    p_revise.add_argument("file")

    p_audit = add_sub("audit", "执行确定性审计并保存引用/链接校验结果")
    p_audit.add_argument("page_id")

    p_approve = add_sub("approve", "审计通过后人工批准草稿")
    p_approve.add_argument("page_id")
    p_approve.add_argument("--actor", default="cli")

    p_publish = add_sub("publish", "发布已批准草稿到 Docmost Wiki 子树")
    p_publish.add_argument("page_ids", nargs="+")
    p_publish.add_argument("--actor", default="cli")

    p_rollback = add_sub("rollback", "按内容修订号回滚已发布 Wiki 页面")
    p_rollback.add_argument("page_id")
    p_rollback.add_argument("--to-revision", type=int, required=True)
    p_rollback.add_argument("--actor", default="cli")

    add_sub("status", "输出 llm_wiki 健康状态")

    add_sub("auto-status", "输出自动维护状态与最近周期报告")
    p_auto_run = add_sub("auto-run", "手动触发一轮自动维护周期")
    p_auto_run.add_argument("--actor", default="cli")
    p_auto_cycles = add_sub("auto-cycles", "列出最近自动维护周期")
    p_auto_cycles.add_argument("--limit", type=int, default=20)
    p_auto_queue = add_sub("auto-queue", "查看自动维护队列与账本")
    p_auto_queue.add_argument(
        "--status",
        default=None,
        choices=["pending", "applying", "failed", "paused", "done"],
    )
    p_auto_topics = add_sub("auto-topics", "列出自动发现主题")
    p_auto_topics.add_argument("--limit", type=int, default=100)
    add_sub("auto-organizer-suggestions", "列出 organizer 建议")
    p_auto_apply = add_sub(
        "auto-apply-suggestion", "经显式人工批准应用 organizer 建议"
    )
    p_auto_apply.add_argument("--id", required=True)
    p_auto_apply.add_argument("--approve", action="store_true")
    p_auto_apply.add_argument("--actor", default="cli")
    return parser


def build_service(
    args,
    *,
    store=None,
    llm=None,
    writer=None,
    source_provider=None,
    settings: Settings | None = None,
) -> WikiService:
    active_settings = settings or Settings.from_env()
    database_url = getattr(args, "database_url", None)
    if database_url is not None:
        active_settings = replace(active_settings, database_url=database_url)
    if store is None:
        if getattr(args, "memory", False) or not active_settings.database_url:
            store = MemoryWikiStore()
        else:
            store = PostgresWikiStore(active_settings.database_url)
    return WikiService(
        active_settings,
        store=store,
        source_provider=source_provider,
        llm=llm,
        writer=writer,
        canonical_path=getattr(args, "canonical_file", None),
    )


def build_auto_service(
    service: WikiService,
    *,
    auto_service: WikiAutoMaintenanceService | None = None,
) -> WikiAutoMaintenanceService:
    if auto_service is not None:
        return auto_service
    return WikiAutoMaintenanceService(service.settings, service)


def _print_json(payload) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True))


def main(
    argv=None,
    *,
    store=None,
    llm=None,
    writer=None,
    source_provider=None,
    settings: Settings | None = None,
    auto_service: WikiAutoMaintenanceService | None = None,
) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    service = None
    try:
        service = build_service(
            args,
            store=store,
            llm=llm,
            writer=writer,
            source_provider=source_provider,
            settings=settings,
        )
        command = args.command
        if command.startswith("auto-"):
            active_auto = build_auto_service(
                service, auto_service=auto_service
            )
            if command == "auto-status":
                _print_json(active_auto.health_status())
                return 0
            if command == "auto-run":
                if not active_auto.config.effective:
                    _print_json(
                        {
                            "error": "AutoMaintenanceDisabled",
                            "message": "自动维护未启用（需同时开启 LLM_WIKI_ENABLED 与 LLM_WIKI_AUTO_MAINTENANCE）",
                        }
                    )
                    return 2
                result = active_auto.run_cycle(
                    trigger="cli",
                    actor=args.actor,
                    raise_if_busy=True,
                )
                _print_json(result)
                if result.get("status") == "succeeded":
                    return 0
                if result.get("status") in ("partial", "skipped_busy"):
                    return 2
                return 1
            if command == "auto-cycles":
                _print_json(
                    {"cycles": active_auto.list_cycles(limit=args.limit)}
                )
                return 0
            if command == "auto-queue":
                _print_json(active_auto.list_queue(status=args.status))
                return 0
            if command == "auto-topics":
                _print_json(
                    {"topics": active_auto.list_topics(limit=args.limit)}
                )
                return 0
            if command == "auto-organizer-suggestions":
                _print_json(
                    {
                        "suggestions": active_auto.list_organizer_suggestions()
                    }
                )
                return 0
            if command == "auto-apply-suggestion":
                if not args.approve:
                    _print_json(
                        {
                            "error": "ApprovalRequired",
                            "message": "auto-apply-suggestion 需要显式 --approve",
                        }
                    )
                    return 2
                result = active_auto.apply_organizer_suggestion(
                    args.id, approved=True, actor=args.actor
                )
                _print_json(result)
                return 0
        if command == "schema":
            service.store.ensure_schema()
            result = {
                "schema_ready": bool(getattr(service.store, "schema_ready", False)),
                "tables": [
                    "wiki_source_pages",
                    "wiki_pages",
                    "wiki_items",
                    "wiki_citations",
                    "wiki_links",
                    "wiki_revisions",
                ],
            }
            _print_json(result)
            return 0
        if command == "sync-sources":
            _print_json(service.sync_sources())
            return 0
        if command == "list-drafts":
            _print_json({"drafts": service.list_drafts(status=args.status)})
            return 0
        if command == "generate":
            if args.source_page_id and not args.topic:
                result = service.generate_source_summary(
                    args.source_page_id,
                    slug=args.slug,
                    title=args.title,
                )
            elif args.topic and not args.source_page_id:
                result = service.generate_topic(
                    args.topic,
                    page_type=args.page_type,
                    slug=args.slug,
                    title=args.title,
                    source_page_ids=args.source_id or None,
                )
            else:
                _print_json(
                    {
                        "error": "InvalidArguments",
                        "message": "generate 需要且只能指定 --source-page-id 或 --topic",
                    }
                )
                return 2
            _print_json(result)
            return 0
        if command == "export":
            result = service.export_draft(args.page_id, format=args.format)
            if args.format == "markdown":
                sys.stdout.write(str(result))
                return 0
            _print_json(result)
            return 0
        if command == "import":
            with open(args.file, "r", encoding="utf-8") as handle:
                payload = json.load(handle)
            _print_json(service.import_draft(payload))
            return 0
        if command == "revise":
            with open(args.file, "r", encoding="utf-8") as handle:
                payload = json.load(handle)
            _print_json(service.revise_draft(args.page_id, payload))
            return 0
        if command == "audit":
            result = service.audit_draft(args.page_id)
            _print_json(result)
            return 0 if result.get("ok") else 1
        if command == "approve":
            _print_json(service.approve_draft(args.page_id, actor=args.actor))
            return 0
        if command == "publish":
            _print_json(service.publish(args.page_ids, actor=args.actor))
            return 0
        if command == "rollback":
            _print_json(
                service.rollback(
                    args.page_id, args.to_revision, actor=args.actor
                )
            )
            return 0
        if command == "status":
            _print_json(service.health())
            return 0
        return 2
    except WikiError as exc:
        message = (
            service._safe(exc) if service is not None else sanitize_error_text(exc)
        )
        print(
            json.dumps(
                {"error": type(exc).__name__, "message": message},
                ensure_ascii=False,
                sort_keys=True,
            ),
            file=sys.stderr,
        )
        return 1
    except Exception as exc:
        message = (
            service._safe(exc)
            if service is not None
            else sanitize_error_text(exc)
        )
        print(
            json.dumps(
                {"error": type(exc).__name__, "message": message},
                ensure_ascii=False,
                sort_keys=True,
            ),
            file=sys.stderr,
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
