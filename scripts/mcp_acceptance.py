#!/usr/bin/env python3
"""Live MCP acceptance driver executed with mcp-service venv."""

import asyncio
import json
import os
import sys

from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client


def parse_result(result):
    texts = []
    for item in getattr(result, "content", []) or []:
        text = getattr(item, "text", None)
        if text is not None:
            texts.append(text)
    text = "\n".join(texts)
    payload = text
    if len(texts) > 1:
        parsed_items = []
        all_json = True
        for item in texts:
            try:
                parsed_items.append(json.loads(item))
            except Exception:
                all_json = False
                break
        if all_json:
            payload = parsed_items
    else:
        try:
            payload = json.loads(text)
        except Exception:
            payload = text
    return bool(getattr(result, "isError", False)), payload, text


async def run():
    url = os.environ["MCP_URL"]
    admin_token = os.environ["ADMIN_MCP_TOKEN"]
    user_token = os.environ.get("USER_MCP_TOKEN", "")
    service_token = os.environ.get("SERVICE_MCP_TOKEN", "")
    marker = os.environ["ACCEPT_MARKER"]
    results = {}

    async with streamablehttp_client(url, headers={"Authorization": f"Bearer {admin_token}"}) as (read, write, _):
        async with ClientSession(read, write) as session:
            await session.initialize()
            tools = await session.list_tools()
            results["tool_names"] = [tool.name for tool in tools.tools]
            _, whoami, _ = parse_result(await session.call_tool("whoami", {}))
            results["whoami_role"] = whoami.get("role") if isinstance(whoami, dict) else None
            _, spaces, _ = parse_result(await session.call_tool("list_spaces", {}))
            results["space_count"] = len(spaces) if isinstance(spaces, list) else 0
            space_id = ""
            if isinstance(spaces, list) and spaces:
                for space in spaces:
                    if space.get("slug") == "smoke-space":
                        space_id = space.get("id", "")
                        break
                if not space_id:
                    space_id = spaces[0].get("id", "")
            results["space_id"] = space_id

            created_error, created, _ = parse_result(
                await session.call_tool(
                    "create_page",
                    {
                        "title": f"MCP 验收 {marker}",
                        "space_id": space_id,
                        "content": f"# MCP 验收\n\n初始内容 {marker}",
                    },
                )
            )
            page = created if isinstance(created, dict) else {}
            page_id = page.get("id") or page.get("pageId") or ""
            results["create_error"] = created_error
            results["created_page_id"] = page_id

            _, read_back, _ = parse_result(await session.call_tool("read_page", {"page_id": page_id}))
            results["read_has_marker"] = marker in json.dumps(read_back, ensure_ascii=False)

            append_error, append_result, _ = parse_result(
                await session.call_tool(
                    "append_to_page",
                    {"page_id": page_id, "content": f"\n\n追加内容 {marker}-append"},
                )
            )
            results["append_error"] = append_error
            results["append_ok"] = not append_error

            rewrite_error, rewrite_result, rewrite_text = parse_result(
                await session.call_tool(
                    "rewrite_page_section",
                    {
                        "page_id": page_id,
                        "old_text": f"初始内容 {marker}",
                        "new_text": f"改写内容 {marker}-rewritten",
                    },
                )
            )
            results["rewrite_error"] = rewrite_error
            results["rewrite_ok"] = not rewrite_error
            results["rewrite_error_text"] = rewrite_text[:160] if rewrite_error else ""

            _, read_after, _ = parse_result(await session.call_tool("read_page", {"page_id": page_id}))
            read_after_text = json.dumps(read_after, ensure_ascii=False)
            results["rewritten_visible"] = f"{marker}-rewritten" in read_after_text
            results["appended_visible"] = f"{marker}-append" in read_after_text

            _, search_result, _ = parse_result(
                await session.call_tool("search_pages", {"query": marker})
            )
            results["search_hits"] = len(search_result) if isinstance(search_result, list) else 0

            if os.environ.get("MCP_EXPECT_DIAGRAM") == "1":
                xml = (
                    '<mxfile host="app.diagrams.net"><diagram name="验收图">'
                    '<mxGraphModel><root><mxCell id="0"/><mxCell id="1" parent="0"/>'
                    '<mxCell id="2" value="验收节点" style="rounded=1;" vertex="1" parent="1">'
                    '<mxGeometry x="40" y="40" width="120" height="60" as="geometry"/>'
                    '</mxCell></root></mxGraphModel></diagram></mxfile>'
                )
                diagram_error, diagram_result, diagram_text = parse_result(
                    await session.call_tool(
                        "generate_diagram",
                        {
                            "title": f"验收图 {marker}",
                            "source": xml,
                            "diagram_type": "xml",
                            "page_id": page_id,
                        },
                    )
                )
                results["diagram_error"] = diagram_error
                results["diagram_result"] = diagram_result
                results["diagram_error_text"] = diagram_text[:200] if diagram_error else ""
                if not diagram_error and isinstance(diagram_result, dict):
                    attachment_id = diagram_result.get("attachment_id", "")
                    results["diagram_attachment_id"] = attachment_id

    if user_token:
        async with streamablehttp_client(url, headers={"Authorization": f"Bearer {user_token}"}) as (read, write, _):
            async with ClientSession(read, write) as session:
                await session.initialize()
                error, _, text = parse_result(
                    await session.call_tool(
                        "create_page",
                        {"title": "普通用户越权", "space_id": space_id, "content": "x"},
                    )
                )
                results["user_write_denied"] = bool(error)
                results["user_write_error"] = text[:160]
                read_error, read_result, _ = parse_result(
                    await session.call_tool("read_page", {"page_id": page_id})
                )
                results["user_read_ok"] = not read_error

    if service_token:
        async with streamablehttp_client(url, headers={"Authorization": f"Bearer {service_token}"}) as (read, write, _):
            async with ClientSession(read, write) as session:
                await session.initialize()
                error, _, text = parse_result(
                    await session.call_tool(
                        "create_page",
                        {"title": "只读越权", "space_id": space_id, "content": "x"},
                    )
                )
                results["service_write_denied"] = bool(error)
                results["service_write_error"] = text[:160]

    return results


def main():
    out_path = sys.argv[1]
    results = asyncio.run(run())
    with open(out_path, "w", encoding="utf-8") as handle:
        json.dump(results, handle, ensure_ascii=False, indent=2)


if __name__ == "__main__":
    main()
