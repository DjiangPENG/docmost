import argparse
import os
import sys
from datetime import datetime, timezone

from .tokens import McpConfigError, TokenStore, TEAM_READONLY


def _store() -> TokenStore:
    return TokenStore(
        os.getenv("MCP_TOKEN_FILE", "data/tokens.json"),
        secret=os.getenv("MCP_TOKEN_SECRET", ""),
    )


def _fmt(ts: float | None) -> str:
    if ts is None:
        return "never"
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Manage MCP tokens without revealing token values")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("list", help="List token names, 8-char ids and expiry")
    create = sub.add_parser("create-team", help="Create a team readonly token (180 days)")
    create.add_argument("--name", required=True)
    create.add_argument("--out", required=True, help="Write token secret to a 0600 file, never stdout")
    revoke = sub.add_parser("revoke", help="Revoke a token by 8-char id or name")
    revoke.add_argument("identifier")
    args = parser.parse_args(argv)

    store = _store()
    if args.command == "list":
        for item in store.list_public():
            print(
                f"{item['id']}  {item['name']}  {item['kind']}  expires={_fmt(item['expires_at'])}"
                f"  {'revoked' if item['revoked'] else 'active'}"
            )
        return 0
    if args.command == "create-team":
        record, raw = store.add_token(args.name, TEAM_READONLY)
        with open(args.out, "w") as handle:
            handle.write(raw + "\n")
        os.chmod(args.out, 0o600)
        print(f"created {record.token_id} {record.name} expires={_fmt(record.expires_at)}")
        return 0
    if args.command == "revoke":
        if not store.revoke(args.identifier):
            print("token not found", file=sys.stderr)
            return 1
        print(f"revoked {args.identifier}; restart the MCP service to apply")
        return 0
    return 2


if __name__ == "__main__":
    try:
        sys.exit(main())
    except McpConfigError as exc:
        print(str(exc), file=sys.stderr)
        sys.exit(1)
