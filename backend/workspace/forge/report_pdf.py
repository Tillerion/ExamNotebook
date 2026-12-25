"""Offline A4 report layout backed by CommonMark tokens and Typst."""

from __future__ import annotations

import json
import re
import tempfile
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import typst
from markdown_it import MarkdownIt
from markdown_it.rules_inline import StateInline
from markdown_it.tree import SyntaxTreeNode
from mdit_py_plugins.amsmath import amsmath_plugin
from mdit_py_plugins.dollarmath import dollarmath_plugin
from mdit_py_plugins.texmath import texmath_plugin
from PIL import Image

from .typst_compiler import latex_to_typst_math
from .visual_rasterizer import VisualBlockSpec, rasterize_visual_blocks, sanitize_svg_markup


def _literal_currency(state: StateInline, silent: bool) -> bool:
    if state.src[state.pos] != "$":
        return False
    # A price followed by prose must not consume the opening delimiter of a later equation.
    if not re.match(r"\$\d[\d,.]*(?=\s*(?:[\u3400-\u9fff，。；：]|USD\b|CNY\b|RMB\b))", state.src[state.pos:]):
        return False
    if not silent:
        state.pending += "$"
    state.pos += 1
    return True


_MARKDOWN = (
    MarkdownIt("commonmark", {"html": False})
    .enable(["table", "strikethrough"])
    .use(dollarmath_plugin, allow_digits=False, allow_blank_lines=False)
    .use(texmath_plugin, delimiters="brackets")
    .use(amsmath_plugin)
)
_MARKDOWN.inline.ruler.before("math_inline", "literal_report_currency", _literal_currency)
_PREAMBLE = """
#set page("a4", margin: (x: 22mm, top: 21mm, bottom: 22mm), numbering: "1")
#set text(font: ("Times New Roman", "WenYuan Serif SC", "Noto Serif SC", "Source Han Serif SC", "Songti SC", "SimSun"), lang: "zh", size: 12pt)
#show math.equation: set text(font: ("New Computer Modern Math", "WenYuan Serif SC", "Noto Serif SC", "Source Han Serif SC", "SimSun"))
#set par(leading: 1.08em, spacing: 1.4em)
#let report-rule = rgb("#cbd5e1")
#set list(spacing: 0.68em)
#set enum(spacing: 0.68em)
#show heading: set text(fill: rgb("#163c67"), size: 12.5pt)
#show heading: set block(above: 13pt, below: 6pt)
#show heading.where(level: 1): set text(size: 20pt)
#show heading.where(level: 1): set block(above: 25pt, below: 16pt)
#show heading.where(level: 2): set text(size: 15.5pt)
#show heading.where(level: 2): set block(above: 23pt, below: 10pt)
#show heading.where(level: 3): set text(size: 13pt)
#show heading.where(level: 3): set block(above: 19pt, below: 10pt)
#let report-table(cols, head, ..body) = block(width: 100%, above: 11pt, below: 17pt, breakable: true)[
  #set text(size: 11pt)
  #set par(leading: 0.9em)
  #table(
    columns: cols,
    inset: (x: 7pt, y: 6.5pt),
    stroke: 0.4pt + rgb("#d6e0ec"),
    fill: (_, y) => if y == 0 { rgb("#163c67") } else if calc.even(y) { rgb("#f1f5fa") } else { white },
    table.header(repeat: true, ..head.map(cell => text(fill: white, weight: "bold", cell))),
    ..body.pos(),
  )
]
#let report-code(body) = block(fill: rgb("#f1f5fa"), width: 100%, above: 10pt, below: 15pt, inset: 8pt, radius: 3pt, breakable: true)[
  #set par(leading: 0.72em)
  #show raw: set text(font: ("DejaVu Sans Mono", "WenYuan Serif SC", "Noto Serif SC", "Source Han Serif SC", "SimSun"))
  #text(size: 12.5pt, body)
]
#let report-figure(path) = align(center)[
  #block(
    width: 96%,
    above: 10pt,
    below: 16pt,
    inset: 8pt,
    radius: 4pt,
    stroke: 0.5pt + rgb("#dbe4ef"),
    fill: white,
    breakable: false,
  )[
    #image(path, width: 100%)
  ]
]
"""


def _literal(value: str) -> str:
    return f"#text({json.dumps(value, ensure_ascii=False)})"


def _wrap_code(source: str) -> str:
    rows = []
    for line in source.rstrip("\n").expandtabs(4).split("\n"):
        start = 0
        columns = 0
        for index, char in enumerate(line):
            width = 0 if unicodedata.combining(char) else 2 if unicodedata.east_asian_width(char) in {"W", "F"} else 1
            if columns + width > 72:
                rows.append(line[start:index])
                start = index
                columns = 0
            columns += width
        rows.append(line[start:])
    return "\n".join(rows)


def _table_columns(header: list[SyntaxTreeNode], body: list[SyntaxTreeNode]) -> str:
    # A number or short category column needs less space than a prose column.
    widths = [13] * len(header)
    for index, cell in enumerate([*header, *body]):
        column = index % len(header)
        content = "".join(inline.content for inline in cell.children)
        display_width = sum(2 if unicodedata.east_asian_width(char) in {"W", "F"} else 1 for char in content)
        widths[column] = max(widths[column], min(display_width, 36))
    return "(" + ", ".join(f"{width}fr" for width in widths) + ",)"


def _collect_visual_fences(node: SyntaxTreeNode, out: list[tuple[int, str, str]]) -> None:
    if node.type == "fence":
        lang = (node.info or "").strip().split()[0].lower() if getattr(node, "info", None) else ""
        if lang in {"svg", "mermaid", "chart", "echarts"}:
            out.append((id(node), lang, node.content))
    for child in node.children:
        _collect_visual_fences(child, out)


def _render(node: SyntaxTreeNode, math: bool, visual_files: dict[int, str] | None = None) -> str:
    kind = node.type
    if kind == "text":
        return _literal(node.content)
    if kind == "softbreak":
        return " "
    if kind == "hardbreak":
        return "#linebreak()"
    if kind in {"image", "link", "inline", "list_item", "td", "th"}:
        return "".join(_render(child, math, visual_files) for child in node.children)
    if kind == "code_inline":
        return f"#raw({json.dumps(node.content, ensure_ascii=False)})"
    if kind in {"code_block", "fence"}:
        if visual_files and id(node) in visual_files:
            rel_img = visual_files[id(node)]
            return f"#report-figure({json.dumps(rel_img, ensure_ascii=False)})\n\n"
        return f"#report-code(raw({json.dumps(_wrap_code(node.content), ensure_ascii=False)}, block: true))\n\n"
    if kind in {"math_inline", "math_inline_double", "math_block", "math_block_label", "amsmath", "math_single", "math_block_eqno"}:
        rendered = latex_to_typst_math(node.content) if math else ""
        # Never allow a converted formula to invoke Typst script mode or break its delimiter.
        if rendered and not re.search(r"(?:^|[^\\])(?:\\\\)*[#$]", rendered):
            return f"${rendered}$" if kind == "math_inline" else f"\n\n$ {rendered} $\n\n"
        return _literal(node.content)
    if kind == "table":
        header = node.children[0].children[0].children
        body = [cell for group in node.children[1:] for row in group.children for cell in row.children]
        head = ", ".join(f"[{_render(cell, math, visual_files)}]" for cell in header)
        cells = ", ".join(f"[{_render(cell, math, visual_files)}]" for cell in body)
        columns = _table_columns(header, body)
        return f"#report-table({columns}, ({head},){', ' + cells if cells else ''})\n\n"
    if kind in {"ordered_list", "bullet_list"}:
        items = ", ".join(f"[{_render(child, math, visual_files).strip()}]" for child in node.children)
        if kind == "ordered_list":
            return f"#enum(start: {int(node.attrs.get('start', 1))}, {items})\n\n"
        return f"#list({items})\n\n"
    body = "".join(_render(child, math, visual_files) for child in node.children)
    if kind == "heading":
        return f"#heading(level: {int(node.tag[1])})[{body}]\n\n"
    if kind == "paragraph":
        return body + "\n\n"
    if kind == "hr":
        return '#line(length: 100%, stroke: 0.55pt + report-rule)\n\n'
    if kind == "blockquote":
        return f"#quote(block: true)[{body.strip()}]\n\n"
    tag = {"strong": "strong", "em": "emph", "s": "strike"}.get(kind)
    return f"#{tag}[{body}]" if tag else body


@dataclass(frozen=True)
class HandoutStyle:
    mode: Literal["standard", "theme", "mono"] = "standard"
    accent: str = "#145c52"
    paper: str = "#ffffff"

    def __post_init__(self) -> None:
        if self.mode not in {"standard", "theme", "mono"} or not all(
            re.fullmatch(r"#[0-9a-fA-F]{6}", value) for value in (self.accent, self.paper)
        ):
            raise ValueError("Invalid handout style")

    def palette(self) -> tuple[str, str, str, str]:
        if self.mode == "mono":
            return "#ffffff", "#111111", "#111111", "#efefef"
        if self.mode == "standard":
            return "#ffffff", "#172b27", "#145c52", "#edf4f2"

        def luminance(value: str) -> float:
            channels = [int(value[i:i+2], 16) / 255 for i in (1, 3, 5)]
            return sum(weight * (v/12.92 if v <= 0.04045 else ((v + 0.055)/1.055) ** 2.4)
                       for v, weight in zip(channels, (0.2126, 0.7152, 0.0722)))

        light = luminance(self.paper)
        ink = "#f5f5f5" if light < 0.18 else "#111111"
        accent_light = luminance(self.accent)
        contrast = (max(light, accent_light) + 0.05) / (min(light, accent_light) + 0.05)
        accent = self.accent if contrast >= 3 else ink
        tint = "#" + "".join(f"{round(int(self.paper[i:i+2], 16)*0.92 + int(accent[i:i+2], 16)*0.08):02x}"
                             for i in (1, 3, 5))
        return self.paper, ink, accent, tint

    def preamble(self, title: str) -> str:
        paper, ink, accent, tint = self.palette()
        # Apply palette only to the trusted template, never to user content.
        template = (_PREAMBLE.replace("#163c67", accent).replace("#f1f5fa", tint)
                    .replace("#cbd5e1", "#aaaaaa").replace("#d6e0ec", "#959595").replace("#dbe4ef", "#959595")
                    .replace("else { white }", f'else {{ rgb("{paper}") }}')
                    .replace('text(fill: white, weight:', f'text(fill: rgb("{paper}"), weight:')
                    .replace("fill: white,", f'fill: rgb("{paper}"),'))
        running = " ".join(title.split())
        label = _literal(running[:28] + ("…" if len(running) > 28 else ""))
        return template + f"""
#set text(fill: rgb("{ink}"))
#set page(fill: rgb("{paper}"), numbering: none,
  header: [
    #set text(size: 9pt, fill: rgb("{accent}"), weight: "bold")
    {label} #h(1fr) 课程讲义
    #v(3pt)
    #line(length: 100%, stroke: 0.65pt + rgb("{accent}"))
  ],
  footer: context align(center, text(size: 9pt, fill: rgb("{ink}"))[— #counter(page).display() —]),
)
#show raw.where(block: false): set text(size: 1.25em, font: ("Times New Roman", "WenYuan Serif SC", "Noto Serif SC", "Source Han Serif SC", "SimSun"))
"""


def compile_report_pdf(
    title: str, markdown: str, *, handout: HandoutStyle | None = None,
) -> tuple[bytes, bool]:
    tree = SyntaxTreeNode(_MARKDOWN.parse(markdown))
    heading = "" if tree.children and tree.children[0].tag == "h1" else f"#heading(level: 1)[{_literal(title)}]\n"
    template = handout.preamble(title) if handout else _PREAMBLE
    preamble = template + f"#set document(title: {json.dumps(title, ensure_ascii=False)})\n" + heading

    fences: list[tuple[int, str, str]] = []
    _collect_visual_fences(tree, fences)

    if not fences and not handout:
        try:
            return bytes(typst.compile((preamble + _render(tree, True)).encode("utf-8"))), False
        except typst.TypstError:
            return bytes(typst.compile((preamble + _render(tree, False)).encode("utf-8"))), True

    with tempfile.TemporaryDirectory(prefix="forge_report_pdf_") as tmp_dir:
        root = Path(tmp_dir)
        visual_files: dict[int, str] = {}
        raster_specs: list[VisualBlockSpec] = []
        id_to_node: dict[str, int] = {}

        for idx, (node_id, lang, content) in enumerate(fences):
            if lang == "svg":
                clean_svg = sanitize_svg_markup(content)
                if handout and clean_svg:
                    # No linked assets, dynamic CSS or active markup in handouts.
                    if re.search(r"(?i)<(?:style|script|image|use|foreignObject)\b|@import|(?:href|src)\s*=|url\s*\(", clean_svg):
                        continue
                    if handout.mode == "mono":
                        # SVG rendered by the browser as an inert image, then converted to grayscale.
                        spec_id = f"fig_{idx}"
                        raster_specs.append(VisualBlockSpec(id=spec_id, kind="svg", code=clean_svg, mono=True))
                        id_to_node[spec_id] = node_id
                        continue
                if clean_svg:
                    fname = f"fig_{idx}.svg"
                    (root / fname).write_text(clean_svg, encoding="utf-8")
                    visual_files[node_id] = fname
            else:
                spec_id = f"fig_{idx}"
                kind = "mermaid" if lang == "mermaid" else "chart"
                if handout:
                    paper, ink, accent, tint = handout.palette()
                    raster_specs.append(VisualBlockSpec(
                        id=spec_id, kind=kind, code=content, width=840, height=430,
                        background=paper, color=ink, accent=accent, accent_soft=tint, mono=handout.mode == "mono", handout=True,
                    ))
                else:
                    raster_specs.append(VisualBlockSpec(id=spec_id, kind=kind, code=content, width=840, height=430))
                id_to_node[spec_id] = node_id

        if raster_specs:
            rendered = rasterize_visual_blocks(raster_specs, root)
            for spec_id, png_path in rendered.items():
                if spec_id in id_to_node:
                    if handout and handout.mode == "mono":
                        with Image.open(png_path) as image:
                            gray = image.convert("L")
                        gray.save(png_path)
                    visual_files[id_to_node[spec_id]] = png_path.name

        main_typ = root / "report.typ"
        for use_math, use_visuals, is_fallback in (
            (True, True, False),
            (False, True, True),
            (False, False, True),
        ):
            src = preamble + _render(tree, use_math, visual_files if use_visuals else None)
            main_typ.write_text(src, encoding="utf-8")
            try:
                return bytes(typst.compile(main_typ, root=root)), is_fallback or len(visual_files) != len(fences)
            except typst.TypstError:
                continue
        if handout:
            raise ValueError("讲义排版失败，请检查教材内容。")
        # Final ultra-safe fallback
        return bytes(typst.compile((preamble + _render(tree, False, None)).encode("utf-8"))), True
