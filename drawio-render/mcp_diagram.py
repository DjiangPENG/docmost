import base64
import re
import urllib.parse
import zlib

import httpx


def compress_drawio_xml(xml: str) -> str:
    """Draw.io graph-model encoding: raw deflate -> base64 -> URL encoding (pure ASCII)."""
    compressor = zlib.compressobj(level=9, wbits=-15)
    compressed = compressor.compress(xml.encode("utf-8")) + compressor.flush()
    encoded = base64.b64encode(compressed).decode("ascii")
    return urllib.parse.quote(encoded, safe="")


def decompress_drawio_xml(encoded: str) -> str:
    encoded = encoded.strip()
    if "%" in encoded or "+" in encoded:
        encoded = urllib.parse.unquote(encoded)
    raw = base64.b64decode(encoded)
    return zlib.decompress(raw, -15).decode("utf-8")


def embed_compressed_xml(svg: str, source: str, diagram_type: str = "xml") -> str:
    """Put compressed Draw.io data into the SVG content attribute so Chinese survives latin1."""
    if diagram_type == "mermaid":
        xml = mermaid_to_mxfile(source)
    else:
        xml = source
    if "<mxfile" not in xml:
        xml = f'<mxfile host="app.diagrams.net"><diagram name="Page-1">{xml}</diagram></mxfile>'
    compressed = compress_drawio_xml(xml)
    if re.search(r'\bcontent="[^"]*"', svg):
        return re.sub(r'\bcontent="[^"]*"', f'content="{compressed}"', svg, count=1)
    return svg.replace("<svg", f'<svg content="{compressed}"', 1)


def mermaid_to_mxfile(source: str) -> str:
    """Convert basic Mermaid flowchart nodes/edges to an editable mxGraphModel."""
    nodes: list[str] = []
    edges: list[tuple[str, str, str]] = []
    node_ids: dict[str, str] = {}
    for raw_line in source.splitlines():
        line = raw_line.strip().rstrip(";")
        if not line or line.startswith(("flowchart", "graph", "%%")):
            continue
        edge_match = re.match(r"(.+?)\s*-->\s*(?:\|([^|]*)\|\s*)?(.+)", line)
        if edge_match:
            left = edge_match.group(1).strip()
            label = (edge_match.group(2) or "").strip()
            right = edge_match.group(3).strip()
            for side in (left, right):
                if side not in node_ids:
                    node_ids[side] = f"n{len(node_ids) + 1}"
                    nodes.append(side)
            edges.append((node_ids[left], node_ids[right], label))
        else:
            if line not in node_ids:
                node_ids[line] = f"n{len(node_ids) + 1}"
                nodes.append(line)
    cells = ['<mxCell id="0"/>', '<mxCell id="1" parent="0"/>']
    for index, label in enumerate(nodes):
        visible = re.sub(r'[\[\]{}()"\']', "", label).strip()
        cell_id = node_ids[label]
        cells.append(
            f'<mxCell id="{cell_id}" value="{visible}" style="rounded=1;whiteSpace=wrap;" '
            f'vertex="1" parent="1"><mxGeometry x="80" y="{80 + index * 90}" width="140" height="50" as="geometry"/></mxCell>'
        )
    for edge_index, (src, tgt, label) in enumerate(edges):
        cells.append(
            f'<mxCell id="e{edge_index + 1}" value="{label}" style="edgeStyle=orthogonalEdgeStyle;" '
            f'edge="1" parent="1" source="{src}" target="{tgt}">'
            f'<mxGeometry relative="1" as="geometry"/></mxCell>'
        )
    model = f'<mxGraphModel><root>{"".join(cells)}</root></mxGraphModel>'
    return f'<mxfile host="app.diagrams.net"><diagram name="Mermaid">{model}</diagram></mxfile>'


class RenderDiagramService:
    def __init__(self, render_url: str, timeout: float = 60.0):
        self.render_url = render_url.rstrip("/")
        self.timeout = timeout

    def generate(self, title: str, source: str, diagram_type: str = "xml") -> dict:
        response = httpx.post(
            f"{self.render_url}/render",
            json={"title": title, "source": source, "diagram_type": diagram_type},
            timeout=self.timeout,
        )
        if response.status_code >= 400:
            raise RuntimeError(f"Diagram render failed: HTTP {response.status_code}")
        content_type = response.headers.get("content-type", "")
        if "application/json" in content_type:
            data = response.json()
            svg = data.get("svg", "")
        else:
            svg = response.text
        if "<svg" not in svg:
            raise RuntimeError("Diagram render did not return SVG")
        embedded = embed_compressed_xml(svg, source, diagram_type)
        safe_title = re.sub(r"[^A-Za-z0-9_-]+", "_", title).strip("_") or "diagram"
        return {"svg": embedded, "filename": f"{safe_title}.svg"}
