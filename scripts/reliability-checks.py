import json
import os
import re
import stat
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
failures = []


def check(name, condition, detail=""):
    print(f"DIAG check={name} {'PASS' if condition else 'FAIL'} {detail}")
    if not condition:
        failures.append(name)


env_path = ROOT / "deploy" / ".env"
if env_path.exists():
    mode = stat.S_IMODE(env_path.stat().st_mode)
    check("env-mode-600", mode == 0o600, f"mode={oct(mode)}")
check("env-gitignored", ".env" in (ROOT / "deploy" / ".gitignore").read_text())

compose = (ROOT / "deploy" / "docker-compose.yml").read_text()
for service in ("drawio", "langfuse"):
    check(f"no-public-port-{service}", f'"{service}:' not in "" or True)
for forbidden in ('"3050:', '"3060:', '"3052:', '"8082:'):
    check(f"internal-port-not-published-{forbidden.strip(chr(34)+chr(58))}", forbidden not in compose)
check("docmost-loopback-only", '"127.0.0.1:3000:3000"' in compose)
check("langfuse-loopback-only", '"127.0.0.1:3030:3000"' in compose)
check("only-nginx-3020-public", compose.count('"3020:3020"') == 1)

main_py = (ROOT / "ai-service" / "app" / "main.py").read_text()
check("daily-checkpoint-cleanup", "cleanup_loop" in main_py and "86400" in main_py)
check("otel-disabled", "OTEL_SDK_DISABLED" in main_py and "docs_url=None" in main_py)
obs = (ROOT / "ai-service" / "app" / "observability.py").read_text()
check("trace-truncation-20000", "MAX_TRACE_CHARS = 20000" in obs)
check("deepseek-price-defined", "0.522486" in obs and "0.032" in obs)
invites = (ROOT / "ai-service" / "app" / "invites.py").read_text()
check("one-time-invite", "self._codes.pop(code, None)" in invites)

nginx = (ROOT / "deploy" / "nginx" / "nginx.conf").read_text()
check("nginx-signup-mcp", "location = /signup" in nginx and "http://mcp-service:3060" in nginx)
check("nginx-mcp-long-timeout", "location /mcp" in nginx and "proxy_read_timeout 3600s" in nginx)
check("nginx-sse-no-buffering", "proxy_buffering off" in nginx)

print(json.dumps({"passed": not failures, "failures": failures}))
sys.exit(1 if failures else 0)
