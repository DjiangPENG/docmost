import json
import os
import re
import shutil
import subprocess
import tempfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from mcp_diagram import mermaid_to_mxfile  # type: ignore


def render_with_drawio(source: str, diagram_type: str) -> str:
    """Export SVG with embedded diagram data using drawio-desktop under Xvfb."""
    drawio = os.getenv("DRAWIO_BIN", "drawio")
    if not shutil.which(drawio):
        raise RuntimeError(f"drawio binary not found: {drawio}")
    with tempfile.TemporaryDirectory() as workdir:
        if diagram_type == "mermaid":
            xml = mermaid_to_mxfile(source)
            extension = ".drawio"
        else:
            xml = source
            if "<mxfile" not in xml:
                xml = f'<mxfile host="app.diagrams.net"><diagram name="Page-1">{xml}</diagram></mxfile>'
            extension = ".drawio"
        input_path = os.path.join(workdir, "diagram" + extension)
        output_path = os.path.join(workdir, "diagram.svg")
        with open(input_path, "w", encoding="utf-8") as handle:
            handle.write(xml)
        command = [
            "xvfb-run",
            "-a",
            drawio,
            "--export",
            "--format",
            "svg",
            "--embed-diagram",
            "--border",
            "8",
            "--output",
            output_path,
            input_path,
        ]
        result = subprocess.run(command, capture_output=True, text=True, timeout=120)
        if result.returncode != 0 or not os.path.exists(output_path):
            raise RuntimeError(f"drawio export failed: {result.stderr[-500:]}")
        with open(output_path, "r", encoding="utf-8") as handle:
            return handle.read()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        return

    def _send(self, status: int, payload, content_type="application/json"):
        if isinstance(payload, str):
            body = payload.encode("utf-8")
        else:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/health":
            return self._send(200, {"status": "ok", "service": "drawio-render"})
        return self._send(404, {"error": "not found"})

    def do_POST(self):
        if self.path != "/render":
            return self._send(404, {"error": "not found"})
        length = int(self.headers.get("content-length", "0"))
        try:
            payload = json.loads(self.rfile.read(length) or b"{}")
            source = payload.get("source", "")
            diagram_type = payload.get("diagram_type", "xml")
            if not source:
                return self._send(400, {"error": "source is required"})
            if diagram_type not in ("xml", "mermaid"):
                return self._send(400, {"error": "diagram_type must be xml or mermaid"})
            svg = render_with_drawio(source, diagram_type)
            return self._send(200, {"svg": svg})
        except Exception as exc:
            return self._send(500, {"error": str(exc)})


if __name__ == "__main__":
    port = int(os.getenv("PORT", "8082"))
    ThreadingHTTPServer(("0.0.0.0", port), Handler).serve_forever()
