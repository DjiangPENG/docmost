#!/usr/bin/env python3
"""Local OpenAI-compatible mock LLM used by acceptance smoke tests."""

import json
import os
import re
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

LOG_FILE = os.getenv("MOCK_LLM_LOG", "/tmp/mock_llm_requests.jsonl")


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        return

    def do_GET(self):
        if self.path == "/health":
            body = b'{"status":"ok"}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_response(404)
        self.end_headers()

    def do_POST(self):
        length = int(self.headers.get("content-length", "0"))
        payload = json.loads(self.rfile.read(length) or b"{}")
        messages = payload.get("messages", [])
        tools = [
            (tool.get("function") or {}).get("name", "")
            for tool in payload.get("tools", []) or []
        ]
        last = messages[-1] if messages else {}
        last_text = str(last.get("content", ""))
        with open(LOG_FILE, "a", encoding="utf-8") as log:
            log.write(
                json.dumps(
                    {
                        "tools": tools,
                        "message_count": len(messages),
                        "last_role": last.get("role"),
                        "last_content": last_text[:4000],
                    },
                    ensure_ascii=False,
                )
                + "\n"
            )
        content = ""
        tool_calls = []
        if last.get("role") == "tool":
            time.sleep(0.4)
            content = f"根据检索与工具结果：{last_text[:180]}"
        else:
            marker_match = re.search(r"accept-\d+-[0-9a-f]+", last_text)
            marker = marker_match.group(0) if marker_match else "marker"
            space_match = re.search(r"空间\s+([0-9a-f-]{36})", last_text)
            page_match = re.search(r"到\s+([0-9a-f-]{36})", last_text)
            if "创建页面" in last_text and "create_page" in tools and space_match:
                tool_calls = [
                    {
                        "id": "call_create",
                        "type": "function",
                        "function": {
                            "name": "create_page",
                            "arguments": json.dumps(
                                {
                                    "space_id": space_match.group(1),
                                    "title": f"AI 验收文档 {marker}",
                                    "markdown": f"# AI 写回\n\nAI 创建内容 {marker}-ai",
                                },
                                ensure_ascii=False,
                            ),
                        },
                    }
                ]
            elif "追加页面" in last_text and "append_page" in tools and page_match:
                tool_calls = [
                    {
                        "id": "call_append",
                        "type": "function",
                        "function": {
                            "name": "append_page",
                            "arguments": json.dumps(
                                {
                                    "page_id": page_match.group(1),
                                    "markdown": f"AI 追加内容 {marker}-append",
                                },
                                ensure_ascii=False,
                            ),
                        },
                    }
                ]
            elif "改写页面" in last_text and "rewrite_block" in tools and page_match:
                tool_calls = [
                    {
                        "id": "call_rewrite",
                        "type": "function",
                        "function": {
                            "name": "rewrite_block",
                            "arguments": json.dumps(
                                {
                                    "page_id": page_match.group(1),
                                    "old_text": f"AI 创建内容 {marker}-ai",
                                    "new_text": f"AI 改写内容 {marker}-rewritten",
                                },
                                ensure_ascii=False,
                            ),
                        },
                    }
                ]
            elif "search_docs" in tools:
                tool_calls = [
                    {
                        "id": "call_search",
                        "type": "function",
                        "function": {
                            "name": "search_docs",
                            "arguments": json.dumps({"query": marker}, ensure_ascii=False),
                        },
                    }
                ]
            else:
                content = "当前身份仅装配只读工具，无法执行写回操作。"
        body = json.dumps(
            {
                "id": "mock-chat",
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": content,
                            "tool_calls": tool_calls or None,
                        }
                    }
                ],
                "usage": {"prompt_tokens": 255, "completion_tokens": 37},
            },
            ensure_ascii=False,
        ).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", int(os.getenv("MOCK_LLM_PORT", "18080"))), Handler).serve_forever()
