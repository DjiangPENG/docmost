from dataclasses import dataclass
from typing import Any, Callable

READ_TOOL_NAMES = (
    "search_docs",
    "read_page",
    "read_current_page",
    "read_block_tree",
    "web_search",
    "run_python",
)

WRITE_TOOL_NAMES = (
    "create_page",
    "append_page",
    "rewrite_block",
    "generate_diagram",
)

ALL_TOOL_NAMES = READ_TOOL_NAMES + WRITE_TOOL_NAMES

_TOOL_SPECS = {
    "search_docs": {
        "description": "检索团队文档，返回相关片段与页面链接",
        "properties": {"query": {"type": "string", "description": "搜索关键词"}},
        "required": ["query"],
    },
    "read_page": {
        "description": "读取指定页面内容",
        "properties": {"page_id": {"type": "string", "description": "页面编号"}},
        "required": ["page_id"],
    },
    "read_current_page": {
        "description": "读取当前打开的页面内容",
        "properties": {},
        "required": [],
    },
    "read_block_tree": {
        "description": "读取页面块结构与预览",
        "properties": {"page_id": {"type": "string", "description": "页面编号"}},
        "required": ["page_id"],
    },
    "web_search": {
        "description": "联网搜索公开资料",
        "properties": {"query": {"type": "string", "description": "搜索关键词"}},
        "required": ["query"],
    },
    "run_python": {
        "description": "在受限沙箱中运行 Python 代码",
        "properties": {"code": {"type": "string", "description": "Python 代码"}},
        "required": ["code"],
    },
    "create_page": {
        "description": "新建文档（仅管理员）",
        "properties": {
            "space_id": {"type": "string", "description": "目标空间编号"},
            "title": {"type": "string", "description": "文档标题"},
            "markdown": {"type": "string", "description": "Markdown 正文"},
            "content": {"type": "string", "description": "Markdown 正文（markdown 别名）"},
        },
        "required": ["space_id", "title"],
    },
    "append_page": {
        "description": "向已有文档末尾追加内容（仅管理员）",
        "properties": {
            "page_id": {"type": "string", "description": "页面编号"},
            "markdown": {"type": "string", "description": "Markdown 内容"},
            "content": {"type": "string", "description": "Markdown 内容（markdown 别名）"},
        },
        "required": ["page_id"],
    },
    "rewrite_block": {
        "description": "按原文唯一匹配局部改写文档内容（仅管理员）",
        "properties": {
            "page_id": {"type": "string", "description": "页面编号"},
            "old_text": {"type": "string", "description": "待替换原文（必须唯一）"},
            "new_text": {"type": "string", "description": "替换后的新文本"},
        },
        "required": ["page_id", "old_text", "new_text"],
    },
    "generate_diagram": {
        "description": "生成 Draw.io 图表并插入页面（仅管理员）",
        "properties": {
            "title": {"type": "string", "description": "图表标题"},
            "source": {"type": "string", "description": "Draw.io XML 或 Mermaid 源码"},
            "diagram_type": {"type": "string", "enum": ["xml", "mermaid"]},
            "page_id": {"type": "string", "description": "目标页面编号，可空"},
            "anchor_text": {"type": "string", "description": "插入锚点文本"},
            "position": {"type": "string", "enum": ["before", "after"]},
            "index": {"type": "integer", "description": "插入序号"},
        },
        "required": ["title", "source"],
    },
}


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    read_only: bool
    handler: Callable[..., Any] | None = None


class ToolPermissionError(Exception):
    pass


def tools_for_role(role: str) -> list[str]:
    if role == "admin":
        return list(ALL_TOOL_NAMES)
    if role == "user":
        return list(READ_TOOL_NAMES)
    raise ToolPermissionError(f"Unknown role: {role}")


class ToolRegistry:
    def __init__(self, role: str, handlers: dict[str, Callable[..., Any]] | None = None):
        self.role = role
        self.allowed_names = tools_for_role(role)
        self.handlers = handlers or {}

    def specs(self) -> list[dict]:
        result = []
        for name in self.allowed_names:
            spec = _TOOL_SPECS.get(name, {})
            result.append(
                {
                    "type": "function",
                    "function": {
                        "name": name,
                        "description": spec.get("description", f"Docmost AI tool: {name}"),
                        "parameters": {
                            "type": "object",
                            "properties": spec.get("properties", {}),
                            "required": spec.get("required", []),
                        },
                    },
                }
            )
        return result

    def has_tool(self, name: str) -> bool:
        return name in self.allowed_names

    def execute(self, name: str, arguments: dict | None = None) -> Any:
        if name not in self.allowed_names:
            raise ToolPermissionError(
                f"Tool '{name}' is not allowed for role '{self.role}'"
            )
        handler = self.handlers.get(name)
        if handler is None:
            raise NotImplementedError(f"Tool '{name}' is not implemented")
        try:
            return handler(**(arguments or {}))
        except ToolPermissionError:
            raise
        except Exception as exc:  # unified tool error result
            return {"ok": False, "error": str(exc)}
