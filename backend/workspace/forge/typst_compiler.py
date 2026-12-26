"""Publication-grade offline exam paper PDF compiler powered by Typst + tex2typst."""

from __future__ import annotations

from collections import OrderedDict
import json
import re
import threading
from typing import Literal
import xml.etree.ElementTree as ET

from tex2typst import tex2typst as _tex2typst_convert
import typst

from .models import ExamSmartWhitespace

PdfExportMode = Literal["auto", "student", "teacher"]
PdfFallbackStage = Literal["none", "no-svg", "plain-math"]
PdfCacheKey = tuple[str, int, str, str, PdfExportMode, ExamSmartWhitespace]

_MAX_SVG_CHARS = 200_000
_MAX_PDF_CACHE_ENTRIES = 32
_PDF_CACHE: OrderedDict[PdfCacheKey, tuple[bytes, PdfFallbackStage]] = OrderedDict()
_PDF_CACHE_LOCK = threading.Lock()

_CANONICAL_SVG_TAGS: dict[str, str] = {
    "svg": "svg",
    "g": "g",
    "defs": "defs",
    "title": "title",
    "desc": "desc",
    "line": "line",
    "polyline": "polyline",
    "polygon": "polygon",
    "rect": "rect",
    "circle": "circle",
    "ellipse": "ellipse",
    "path": "path",
    "text": "text",
    "tspan": "tspan",
    "marker": "marker",
    "clippath": "clipPath",
    "lineargradient": "linearGradient",
    "radialgradient": "radialGradient",
    "stop": "stop",
}

_EXPLICIT_CURRENCY_ONLY_RE = re.compile(
    r"^\d[\d,]*(?:\.\d+)?\s*(?:万|亿|千|百|元|美元|人民币|USD|CNY|RMB|EUR|GBP)$",
    flags=re.IGNORECASE,
)
_COMMA_GROUPED_NUMBER_RE = re.compile(r"^\d{1,3}(?:,\d{3})+(?:\.\d+)?$")
_BARE_NUMERIC_RE = re.compile(r"^[+-]?\d+(?:\.\d+)?$")
_PRECEDING_CURRENCY_CUE_RE = re.compile(
    r"(?:单价|售价|价格|成本|预算|支出|毛利|利润|报价|金额|美元|美金|人民币|费用|收入|总价|价值|price|cost|usd|budget|revenue|worth)\s*[:：=]?\s*$",
    flags=re.IGNORECASE,
)

# Inline citation noise fallback stripper (e.g. （依据：微观经济学.pdf 第 12 页） / [依据：...])
_INLINE_CITATION_NOISE_RE = re.compile(
    r"(?<!\s)\s*(?:（(?:依据|出处|来源|参考来源)\s*[：:][^（）\n]{1,120}）"
    r"|\((?:依据|出处|来源|参考来源)\s*[：:][^()\n]{1,120}\)"
    r"|\[(?:依据|出处|来源|参考来源)\s*[：:][^\[\]\n]{1,120}\]"
    r"|【(?:依据|出处|来源|参考来源)\s*[：:][^【】\n]{1,120}】)",
)

_TEXT_LIKE_LATEX_CMD_RE = re.compile(
    r"\\(?:text|textrm|textbf|textit|mathrm|operatorname|mbox|hbox)\s*\{[^{}]*\}"
)
_BARE_CJK_RUN_RE = re.compile(r"([\u4e00-\u9fff\u3000-\u303f\uff00-\uffef]+)")

# Delimiters / macros that tex2typst 0.1.x does not map out of the box
_LATEX_PRE_SUBS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\\left\s*\\(?:lvert|vert)\b"), r"\\left|"),
    (re.compile(r"\\right\s*\\(?:rvert|vert)\b"), r"\\right|"),
    (re.compile(r"\\left\s*\\(?:lVert|Vert)\b"), r"\\left\\|"),
    (re.compile(r"\\right\s*\\(?:rVert|Vert)\b"), r"\\right\\|"),
    (re.compile(r"\\(?:big|Big|bigg|Bigg)[lr]?\s*\\(?:lvert|rvert|vert)\b"), "|"),
    (re.compile(r"\\(?:big|Big|bigg|Bigg)[lr]?\s*\\(?:lVert|rVert|Vert)\b"), r"\\|"),
    (re.compile(r"\\(?:lvert|rvert|vert)\b"), "|"),
    (re.compile(r"\\(?:lVert|rVert|Vert)\b"), r"\\|"),
    (re.compile(r"\\(?:big|Big|bigg|Bigg)[lr]?(?![a-zA-Z])"), ""),
    (re.compile(r"\\(?:displaystyle|textstyle|scriptstyle|limits)\b"), ""),
)


def strip_inline_citation_noise(text: str) -> str:
    """Remove trailing inline source-citation annotations like （依据：...） / [依据：...]."""
    if not text:
        return ""
    cleaned = _INLINE_CITATION_NOISE_RE.sub("", text)
    # Collapse double spaces left behind before punctuation
    cleaned = re.sub(r"(?<![ \t])[ \t]+([。，、；：！？])", r"\1", cleaned)
    return cleaned


def _escape_typst_text(text: str) -> str:
    """Escape Typst markup special characters in plain prose."""
    out: list[str] = []
    for ch in text:
        if ch in r"\#*_$@<>`~[]":
            out.append("\\" + ch)
        else:
            out.append(ch)
    return "".join(out)


def _wrap_bare_cjk_in_latex_math(src: str) -> str:
    """Wrap bare CJK sequences inside LaTeX math into \\text{...} so tex2typst keeps them intact."""
    parts: list[str] = []
    pos = 0
    for m in _TEXT_LIKE_LATEX_CMD_RE.finditer(src):
        before = src[pos : m.start()]
        if before:
            parts.append(_BARE_CJK_RUN_RE.sub(r"\\text{\1}", before))
        parts.append(m.group(0))
        pos = m.end()
    tail = src[pos:]
    if tail:
        parts.append(_BARE_CJK_RUN_RE.sub(r"\\text{\1}", tail))
    return "".join(parts)


def _preprocess_latex_for_tex2typst(expr: str) -> str:
    s = (expr or "").strip()
    if not s:
        return ""
    # Strip gather/equation wrappers that tex2typst doesn't treat as cases/aligned
    s = re.sub(r"\\begin\{(?:gather\*?|equation\*?)\}", "", s)
    s = re.sub(r"\\end\{(?:gather\*?|equation\*?)\}", "", s)
    for pat, repl in _LATEX_PRE_SUBS:
        s = pat.sub(repl, s)
    s = _wrap_bare_cjk_in_latex_math(s)
    return s.strip()


def _postprocess_typst_math(converted: str) -> str:
    out = (converted or "").strip()
    if not out:
        return ""
    # Escape any stray unescaped $ inside math
    out = re.sub(r"(?<!\\)\$", r"\\$", out)
    # Ensure multi-line Typst breaks keep clean spacing
    out = re.sub(r"[ \t]{2,}", " ", out)
    return out.strip()


def latex_to_typst_math(expr: str) -> str:
    """Convert LaTeX math to valid Typst math syntax using the mature tex2typst engine."""
    pre = _preprocess_latex_for_tex2typst(expr)
    if not pre:
        return ""

    # Primary pass: mature tex2typst converter (preserves standard stacked fractions)
    try:
        res = _tex2typst_convert(
            pre,
            non_strict=True,
            frac_to_slash=False,
            prefer_shorthands=True,
        )
        if isinstance(res, str) and res.strip():
            return _postprocess_typst_math(res)
    except Exception:
        pass

    # Retry pass 1: relax unmatched \left / \right / environment wrappers & normalize \dfrac -> \frac
    relaxed = re.sub(r"\\dfrac\b", r"\\frac", pre)
    relaxed = re.sub(r"\\(?:left|right)\s*[.\[\](){}|]?", "", relaxed)
    relaxed = re.sub(r"\\(?:begin|end)\{[^}]+\}", "", relaxed)
    relaxed = relaxed.replace("$", "")
    try:
        res = _tex2typst_convert(
            relaxed,
            non_strict=True,
            frac_to_slash=False,
            prefer_shorthands=True,
        )
        if isinstance(res, str) and res.strip():
            return _postprocess_typst_math(res)
    except Exception:
        pass

    # Last-resort safe literal string inside Typst math (unwrap \text{...} cleanly instead of dumping `text{...}`)
    safe_literal = re.sub(r"\\(?:text|textrm|textbf|mathrm|mbox)\s*\{([^{}]*)\}", r"\1", pre)
    safe_literal = safe_literal.replace("\\", "").replace('"', '\\"').replace("$", "")
    return f'"{safe_literal}"'


def _svg_local_tag(tag: str) -> str:
    if "}" in tag:
        return tag.rsplit("}", 1)[1].lower()
    return tag.lower()


_SAFE_SVG_CSS_PROPS: frozenset[str] = frozenset(
    {
        "fill",
        "fill-opacity",
        "fill-rule",
        "stroke",
        "stroke-width",
        "stroke-dasharray",
        "stroke-dashoffset",
        "stroke-linecap",
        "stroke-linejoin",
        "stroke-miterlimit",
        "stroke-opacity",
        "opacity",
        "font-size",
        "font-weight",
        "font-style",
        "font-family",
        "letter-spacing",
        "text-anchor",
        "dominant-baseline",
        "alignment-baseline",
        "vector-effect",
    }
)
_UNSAFE_SVG_CSS_RE = re.compile(
    r"(?:javascript:|vbscript:|https?://|data:|expression\s*\(|@import|behavior\s*:|url\s*\(\s*['\"]?https?:)",
    flags=re.IGNORECASE,
)


def _parse_safe_svg_css_decls(decl_text: str) -> dict[str, tuple[str, bool]]:
    out: dict[str, tuple[str, bool]] = {}
    if not decl_text or _UNSAFE_SVG_CSS_RE.search(decl_text):
        return out
    for part in decl_text.split(";"):
        if ":" not in part:
            continue
        prop, val = part.split(":", 1)
        prop_l = prop.strip().lower()
        val_raw = val.strip()
        is_important = bool(re.search(r"!important\s*$", val_raw, flags=re.IGNORECASE))
        val_c = re.sub(r"!important\s*$", "", val_raw, flags=re.IGNORECASE).strip()
        if not prop_l or not val_c or prop_l not in _SAFE_SVG_CSS_PROPS:
            continue
        if _UNSAFE_SVG_CSS_RE.search(val_c):
            continue
        prev = out.get(prop_l)
        if prev is None or not prev[1] or is_important:
            out[prop_l] = (val_c, is_important)
    return out


def _extract_safe_svg_css_rules(root: ET.Element) -> list[tuple[str, dict[str, tuple[str, bool]]]]:
    rules: list[tuple[str, dict[str, tuple[str, bool]]]] = []
    for el in root.iter():
        if _svg_local_tag(el.tag) != "style":
            continue
        css_text = re.sub(r"/\*[\s\S]*?\*/", "", "".join(el.itertext()))
        if _UNSAFE_SVG_CSS_RE.search(css_text):
            continue
        for m in re.finditer(r"(?<![^{}@])([^{}@]+)\{([^{}]*)\}", css_text):
            decls = _parse_safe_svg_css_decls(m.group(2))
            if not decls:
                continue
            for sel in m.group(1).split(","):
                sel_s = sel.strip()
                if sel_s and re.match(r"^[a-zA-Z0-9_.*#-]+$", sel_s):
                    rules.append((sel_s, decls))
    return rules


def _svg_selector_matches(selector: str, local_tag: str, classes: set[str], elem_id: str) -> bool:
    if selector == "*":
        return True
    if selector.startswith("."):
        return selector[1:] in classes
    if selector.startswith("#"):
        return bool(elem_id) and elem_id == selector[1:]
    if "." in selector:
        sel_tag, sel_cls = selector.split(".", 1)
        return sel_tag.lower() == local_tag and sel_cls in classes
    return selector.lower() == local_tag


def _svg_selector_specificity(selector: str) -> int:
    if selector == "*":
        return 0
    if selector.startswith("#"):
        return 4
    if "." in selector and not selector.startswith("."):
        return 3
    if selector.startswith("."):
        return 2
    return 1


def _to_monochrome_svg_color(val: str, *, is_fill: bool, local_tag: str) -> str:
    """Map colored SVG stroke/fill values to crisp neutral print grayscale for standard B&W exams."""
    raw = (val or "").strip()
    low = raw.lower()
    if not low or low in {"none", "transparent", "white", "#fff", "#ffffff", "currentcolor"} or low.startswith("url("):
        return raw
    # Check if already neutral grayscale hex
    m6 = re.match(r"^#([0-9a-f]{2})([0-9a-f]{2})([0-9a-f]{2})$", low)
    if m6 and m6.group(1) == m6.group(2) == m6.group(3):
        return raw
    m3 = re.match(r"^#([0-9a-f])([0-9a-f])([0-9a-f])$", low)
    if m3 and m3.group(1) == m3.group(2) == m3.group(3):
        return raw
    if is_fill and local_tag in {"rect", "polygon", "ellipse", "path"}:
        # Keep tiny arrowheads/markers dark ink, convert colored area fills to light print gray
        return "#111111" if local_tag == "polygon" else "#e5e5e5"
    return "#111111"


def _sanitize_svg_element(
    el: ET.Element,
    css_rules: list[tuple[str, dict[str, tuple[str, bool]]]] | None = None,
    *,
    monochrome: bool = False,
) -> ET.Element | None:
    local = _svg_local_tag(el.tag)
    if local == "style":
        return None
    canonical = _CANONICAL_SVG_TAGS.get(local)
    if canonical is None:
        return None
    clean_el = ET.Element(canonical)

    raw_class = ""
    raw_id = ""
    raw_style = ""
    for k, v in el.attrib.items():
        an = k.rsplit("}", 1)[-1].lower()
        if an == "class":
            raw_class = v
        elif an == "id":
            raw_id = v.strip()
        elif an == "style":
            raw_style = v
    class_set = set(raw_class.split())

    # 1. Copy direct presentation attributes FIRST (lowest priority per SVG/CSS spec)
    for k, v in el.attrib.items():
        attr_name = k.rsplit("}", 1)[-1]
        lower_name = attr_name.lower()
        if lower_name in {"class", "style"}:
            continue
        if lower_name.startswith("on") or lower_name in {"href", "xlink:href"}:
            if lower_name in {"href", "xlink:href"} and v.strip().startswith("#"):
                clean_el.set(attr_name, v.strip())
            continue
        if _UNSAFE_SVG_CSS_RE.search(v):
            continue
        clean_el.set(attr_name, v)

    # 2. Apply matched <style> rules and inline style="..." following CSS cascade (!important > inline > specificity > presentation)
    matched_rules: list[tuple[int, int, dict[str, tuple[str, bool]]]] = []
    if css_rules:
        matched_rules = [
            (_svg_selector_specificity(sel), idx, decls)
            for idx, (sel, decls) in enumerate(css_rules)
            if _svg_selector_matches(sel, local, class_set, raw_id)
        ]
        matched_rules.sort(key=lambda item: (item[0], item[1]))

    # 2a. Normal <style> declarations
    for _, _, decls in matched_rules:
        for prop, (val, is_imp) in decls.items():
            if not is_imp:
                clean_el.set(prop, val)

    # 2b. Normal inline style="..." declarations
    parsed_inline = _parse_safe_svg_css_decls(raw_style) if raw_style else {}
    for prop, (val, is_imp) in parsed_inline.items():
        if not is_imp:
            clean_el.set(prop, val)

    # 2c. !important <style> declarations (override normal inline style per CSS cascade)
    for _, _, decls in matched_rules:
        for prop, (val, is_imp) in decls.items():
            if is_imp:
                clean_el.set(prop, val)

    # 2d. !important inline style="..." declarations (highest priority)
    for prop, (val, is_imp) in parsed_inline.items():
        if is_imp:
            clean_el.set(prop, val)

    # 4. Anti-black-blob safeguard for geometric wireframes
    stroke_val = (clean_el.get("stroke") or "").strip().lower()
    if stroke_val and stroke_val != "none" and not clean_el.get("fill"):
        if local in {"path", "polyline", "ellipse", "polygon"}:
            clean_el.set("fill", "none")
    if local == "line" and not stroke_val:
        clean_el.set("stroke", "#111111")
        if not clean_el.get("stroke-width"):
            clean_el.set("stroke-width", "1.2")

    # 5. Monochrome print enforcement for standard B&W exams
    if monochrome:
        for c_attr in ("stroke", "fill", "stop-color"):
            c_val = clean_el.get(c_attr)
            if c_val:
                clean_el.set(
                    c_attr,
                    _to_monochrome_svg_color(c_val, is_fill=(c_attr == "fill"), local_tag=local),
                )

    clean_el.text = el.text
    clean_el.tail = el.tail
    for child in list(el):
        sanitized_child = _sanitize_svg_element(child, css_rules, monochrome=monochrome)
        if sanitized_child is not None:
            clean_el.append(sanitized_child)
    return clean_el


def _extract_svg_viewbox_size(svg_xml: str) -> tuple[float, float] | None:
    m = re.search(r'viewBox\s*=\s*["\']([^"\']+)["\']', svg_xml, flags=re.IGNORECASE)
    if not m:
        return None
    parts = [p for p in re.split(r"[\s,]+", m.group(1).strip()) if p]
    if len(parts) != 4:
        return None
    try:
        w, h = float(parts[2]), float(parts[3])
        if w > 0 and h > 0:
            return w, h
    except ValueError:
        return None
    return None


def sanitize_svg_for_typst(raw_svg: str, *, monochrome: bool = False) -> str | None:
    """Strictly parse, flatten safe visual CSS rules, and whitelist-sanitize an SVG before Typst."""
    text = (raw_svg or "").strip()
    if not text or len(text) > _MAX_SVG_CHARS:
        return None
    m = re.search(r"<svg\b[\s\S]*?</svg>", text, flags=re.IGNORECASE)
    if not m:
        return None
    candidate = m.group(0)
    if re.search(r"<!(?:DOCTYPE|ENTITY)\b", candidate, flags=re.IGNORECASE):
        return None
    try:
        root = ET.fromstring(candidate)
    except ET.ParseError:
        return None
    css_rules = _extract_safe_svg_css_rules(root)
    clean_root = _sanitize_svg_element(root, css_rules, monochrome=monochrome)
    if clean_root is None or _svg_local_tag(clean_root.tag) != "svg":
        return None
    clean_root.set("xmlns", "http://www.w3.org/2000/svg")
    return ET.tostring(clean_root, encoding="unicode")


def _is_likely_currency_inline(raw_expr: str, preceding_context: str) -> bool:
    trimmed = raw_expr.strip()
    if not trimmed:
        return True
    if _EXPLICIT_CURRENCY_ONLY_RE.match(trimmed) or _COMMA_GROUPED_NUMBER_RE.match(trimmed):
        return True
    if _BARE_NUMERIC_RE.match(trimmed) and _PRECEDING_CURRENCY_CUE_RE.search(preceding_context):
        return True
    return False


def _strip_emphasis_asterisks_outside_math_and_code(text: str) -> str:
    """Strip Markdown bold/italic emphasis asterisks (**...**, *...*, and stray **/*)
    outside `$math$` and `` `code` `` spans so exam body renders cleanly at regular weight
    with zero residual `*` or `**` noise.
    """
    if not text or "*" not in text:
        return text
    out: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        # Preserve inline code span verbatim
        if text[i] == "`":
            end = text.find("`", i + 1)
            if end != -1:
                out.append(text[i : end + 1])
                i = end + 1
                continue
        # Preserve display math $$...$$ verbatim
        if text.startswith("$$", i):
            end = text.find("$$", i + 2)
            if end != -1:
                out.append(text[i : end + 2])
                i = end + 2
                continue
        # Preserve inline math $...$ verbatim
        if text[i] == "$" and (i == 0 or text[i - 1] != "\\"):
            end = i + 1
            found = -1
            while end < n:
                if text[end] == "$" and text[end - 1] != "\\":
                    found = end
                    break
                end += 1
            if found != -1 and found > i + 1:
                out.append(text[i : found + 1])
                i = found + 1
                continue
        # Drop any double/triple Markdown emphasis asterisks (`**`, `***`)
        if text.startswith("**", i):
            while i < n and text[i] == "*":
                i += 1
            continue
        # Unwrap paired `*...*` or strip orphan Markdown `*` (preserve spaced arithmetic like `2 * 3`)
        if text[i] == "*":
            prev_ch = text[i - 1] if i > 0 else ""
            next_ch = text[i + 1] if i + 1 < n else ""
            if prev_ch == " " and next_ch == " ":
                out.append("*")
                i += 1
                continue
            i += 1
            continue
        out.append(text[i])
        i += 1
    return "".join(out)


def _convert_inline_markdown_to_typst(line: str) -> str:
    """Convert inline Markdown (`code`, $math$, stripping emphasis asterisks to regular weight) to Typst."""
    line = _strip_emphasis_asterisks_outside_math_and_code(strip_inline_citation_noise(line))
    out: list[str] = []
    i = 0
    n = len(line)

    while i < n:
        # Inline code span
        if line[i] == "`":
            end = line.find("`", i + 1)
            if end != -1:
                code_txt = line[i + 1 : end]
                out.append(f"`{code_txt}`")
                i = end + 1
                continue

        # Display math $$...$$ inline
        if line.startswith("$$", i):
            end = line.find("$$", i + 2)
            if end != -1:
                math_expr = latex_to_typst_math(line[i + 2 : end])
                if math_expr:
                    out.append(f"$ {math_expr} $")
                i = end + 2
                continue

        # Inline math $...$
        if line[i] == "$" and (i == 0 or line[i - 1] != "\\"):
            end = i + 1
            found = -1
            while end < n:
                if line[end] == "$" and line[end - 1] != "\\":
                    found = end
                    break
                end += 1
            if found != -1 and found > i + 1:
                raw_expr = line[i + 1 : found]
                preceding = line[max(0, i - 16) : i]
                if _is_likely_currency_inline(raw_expr, preceding):
                    trimmed_expr = raw_expr.strip()
                    if (
                        _EXPLICIT_CURRENCY_ONLY_RE.match(trimmed_expr)
                        or _COMMA_GROUPED_NUMBER_RE.match(trimmed_expr)
                        or _BARE_NUMERIC_RE.match(trimmed_expr)
                    ):
                        out.append(_escape_typst_text(line[i : found + 1]))
                        i = found + 1
                        continue
                else:
                    math_expr = latex_to_typst_math(raw_expr)
                    if math_expr:
                        out.append(f"${math_expr}$")
                        i = found + 1
                        continue

        out.append(_escape_typst_text(line[i]))
        i += 1

    return "".join(out)


_ANSWER_SECTION_HEADING_RE = re.compile(
    r"^(?:#{1,4}\s+|(?:\*\*)?)(?:【)?(?:参考答案|标准答案|参考解答|答案与解析|答案及解析|答案与评分标准|评分标准|试题解析)(?:】)?(?:\*\*)?",
)
_INLINE_ANSWER_START_RE = re.compile(
    r"^(?:\*\*)?(?:【?(?:参考答案|标准答案|参考解答|答案|解析与得分点|解析|评分标准|教师解析)】?)(?:\*\*)?(?:[：:]|\s+)",
)
_QUOTE_ANSWER_START_RE = re.compile(
    r"教师解析|参考答案|解析与得分点|标准答案|参考解答|评分标准|【答案】|^\s*>\s*(?:\*\*)?(?:答案|解析)(?:\*\*)?[：:\s]",
)
_NEW_QUESTION_NUM_RE = re.compile(
    r"^(?:\*\*)?(?:(\d+)\s*[、．](?:\*\*)?\s*|(\d+)\s*\.(?:\*\*)?(?:\s+|(?=[（(【\u4e00-\u9fff]))|第\s*(\d+)\s*题(?:\*\*)?|[（(](\d+)[)）](?:\*\*)?\s*)",
)
_QUESTION_SCORE_CUE_RE = re.compile(r"[（(]\s*(\d+(?:\.\d+)?)\s*分\s*[)）]")
_CHOICE_OPTION_RE = re.compile(r"^(?:[-*+•]\s+)?(?:\*\*)?([A-F])\s*[.、．](?:\*\*)?\s+(.+)$")
_TRAILING_ANSWER_BLANK_RE = re.compile(
    r"(?:参考)?答[ \t\u3000]*[：:][ \t\u3000]*(?:[_＿—\-]{2,}|（[ \t\u3000]*）|\([ \t\u3000]*\))$"
)
_ANSWER_BLANK_HORIZ_WS = frozenset(" \t\u3000")
_ANSWER_BLANK_RULE_CHARS = frozenset("_＿—-")


def _strip_trailing_answer_blanks(text: str) -> str:
    """Strip one or more trailing '答：____' / '参考答：（ ）' blanks in strict O(N) time."""
    if not text:
        return ""
    end = len(text)
    while end > 0:
        i = end
        while i > 0 and (text[i - 1].isspace() or text[i - 1] == "\u3000"):
            i -= 1
        if i == 0:
            break
        ch = text[i - 1]
        if ch in _ANSWER_BLANK_RULE_CHARS:
            j = i - 1
            while j > 0 and text[j - 1] in _ANSWER_BLANK_RULE_CHARS:
                j -= 1
            if i - j < 2:
                break
            i = j
        elif ch == "）" or ch == ")":
            open_ch = "（" if ch == "）" else "("
            j = i - 1
            while j > 0 and text[j - 1] in _ANSWER_BLANK_HORIZ_WS:
                j -= 1
            if j == 0 or text[j - 1] != open_ch:
                break
            i = j - 1
        else:
            break
        while i > 0 and text[i - 1] in _ANSWER_BLANK_HORIZ_WS:
            i -= 1
        if i == 0 or text[i - 1] not in ("：", ":"):
            break
        i -= 1
        while i > 0 and text[i - 1] in _ANSWER_BLANK_HORIZ_WS:
            i -= 1
        if i == 0 or text[i - 1] != "答":
            break
        i -= 1
        if i >= 2 and text[i - 2 : i] == "参考":
            i -= 2
        end = i
    return text[:end].strip()
_LEADING_REPEAT_SCORE_RE = re.compile(
    r"^((?:\*\*)?(?:\d+\s*[.、．](?:\*\*)?\s*|第\s*\d+\s*题(?:\*\*)?\s*))[（(]\s*\d+(?:\.\d+)?\s*分\s*[)）](?:\*\*)?\s*"
)
_UNIFORM_SECTION_SCORE_RE = re.compile(r"(?:每(?:小)?题|×|\*|x)\s*(\d+(?:\.\d+)?)\s*分", flags=re.IGNORECASE)
_SUBJECTIVE_SECTION_RE = re.compile(r"计算|解答|简答|论述|证明|分析|综合|作图|应用|案例|翻译|作文|材料题|实验题|问答")
_OBJECTIVE_SECTION_RE = re.compile(r"选[择擇]|单选|多选|不定项|填空|判断|客观")
_WRITING_SUBQUESTION_RE = re.compile(r"^(?:\*\*)?[（(]\s*(?:\d+|[ivxIVX]+)\s*[)）]")
_WRITING_QUESTION = """
#let exam-writing-question(height, stem) = context {
  let stem-height = measure(width: WRITING_WIDTH, stem).height
  let target = if WRITING_COMPACT {
    calc.min(height, calc.max(38mm, 111mm - stem-height))
  } else { height }
  let space = calc.min(target, 228mm - stem-height)
  if space >= 20mm {
    block(width: 100%, breakable: false)[#stem #v(space)]
  } else {
    stem
    v(20mm, weak: true)
  }
}
""".strip()


def _writing_height_mm(points: float, subquestions: int, level: ExamSmartWhitespace) -> int:
    standard = min(80, 39 + 2 * max(0, int(points) - 4) + 5 * max(0, subquestions - 1))
    return max(105, standard + 35) if level == "roomy" else standard


def _extract_question_marker(stripped: str) -> tuple[int, str] | None:
    """Return (number, normalized_delimiter) for a top-level numbered line, or None."""
    m = _NEW_QUESTION_NUM_RE.match(stripped)
    if not m:
        return None
    if m.group(1) is not None:
        return int(m.group(1)), "、"
    if m.group(2) is not None:
        return int(m.group(2)), "."
    if m.group(3) is not None:
        return int(m.group(3)), "题"
    if m.group(4) is not None:
        return int(m.group(4)), "()"
    return None


def _strip_student_inline_answers(markdown: str, answer_mode: str = "blank_plus_key") -> str:
    """Filter both trailing answer-key sections and multi-block inline teacher answers for student PDFs.

    Preserves all question stems, stem equations, and stem vector diagrams that precede answers,
    while keeping numbered solution steps (even with sandwiched display equations) inside teacher answers hidden.
    """
    lines = markdown.replace("\r\n", "\n").replace("\r", "\n").splitlines()
    out: list[str] = []
    n = len(lines)
    i = 0
    in_inline_answer = False
    current_q_num: int | None = None
    in_answer_sublist = False
    sublist_expected = 0
    sublist_delim = ""
    saw_blank_since_sublist_item = False
    saw_equation_since_sublist_item = False

    def _next_non_empty(idx: int) -> str:
        j = idx
        while j < n and not lines[j].strip():
            j += 1
        return lines[j].strip() if j < n else ""

    def _section_has_later_question_num(start_idx: int, target_num: int) -> bool:
        j = start_idx
        in_fence = False
        while j < n:
            raw = lines[j]
            st = raw.strip()
            if st.startswith("```"):
                in_fence = not in_fence
                j += 1
                continue
            if in_fence:
                j += 1
                continue
            if st.startswith("#") or re.match(r"^[-*_]{3,}$", st):
                return False
            if not raw.startswith((" ", "\t", ">")):
                mk = _extract_question_marker(st)
                if mk is not None and mk[0] == target_num:
                    return True
            j += 1
        return False

    def _has_own_answer_before_next_item(start_idx: int) -> bool:
        j = start_idx
        in_fence = False
        while j < n:
            raw = lines[j]
            st = raw.strip()
            if st.startswith("```"):
                in_fence = not in_fence
                j += 1
                continue
            if in_fence:
                j += 1
                continue
            if st.startswith("#") or re.match(r"^[-*_]{3,}$", st):
                return False
            if st.startswith(">") and _QUOTE_ANSWER_START_RE.search(st):
                return True
            if _INLINE_ANSWER_START_RE.match(st):
                return True
            if not raw.startswith((" ", "\t", ">")) and _extract_question_marker(st) is not None:
                return False
            j += 1
        return False

    while i < n:
        ln = lines[i]
        stripped = ln.strip()

        # 1. Trailing answer key boundary: `---` followed by an answer-key heading/label
        if re.match(r"^[-*_]{3,}$", stripped):
            nxt = _next_non_empty(i + 1)
            if nxt and (
                _ANSWER_SECTION_HEADING_RE.match(nxt)
                or (
                    answer_mode == "blank_plus_key"
                    and re.search(r"答案|解析|评分", nxt)
                )
            ):
                break
            in_inline_answer = False
            in_answer_sublist = False
            saw_blank_since_sublist_item = False
            saw_equation_since_sublist_item = False
            out.append(ln)
            i += 1
            continue

        # 2. Standalone trailing answer-key section heading (`## 参考答案与评分标准`)
        if stripped.startswith("#") and _ANSWER_SECTION_HEADING_RE.match(stripped):
            while out and not out[-1].strip():
                out.pop()
            if out and re.match(r"^[-*_]{3,}$", out[-1].strip()):
                out.pop()
            break

        # 3. Structural boundaries that end any active inline teacher answer block
        if in_inline_answer:
            if not stripped:
                if in_answer_sublist:
                    saw_blank_since_sublist_item = True
                i += 1
                continue

            if stripped.startswith("#"):
                in_inline_answer = False
                in_answer_sublist = False
                saw_blank_since_sublist_item = False
                saw_equation_since_sublist_item = False
                current_q_num = None
            elif not ln.startswith((" ", "\t", ">")):
                marker = _extract_question_marker(stripped)
                if marker is not None:
                    cand_num, cand_delim = marker
                    has_explicit_q_cue = bool(
                        _QUESTION_SCORE_CUE_RE.search(stripped)
                        or _CHOICE_OPTION_RE.match(_next_non_empty(i + 1))
                        or cand_delim == "题"
                        or (cand_delim != "()" and _has_own_answer_before_next_item(i + 1))
                    )
                    if cand_delim == "()":
                        # Parenthesized sub-step like (1) / (2) (2 分) inside an answer ALWAYS stays inside the answer block
                        in_answer_sublist = True
                        sublist_expected = cand_num + 1
                        sublist_delim = cand_delim
                        saw_blank_since_sublist_item = False
                        saw_equation_since_sublist_item = False
                    elif has_explicit_q_cue:
                        in_inline_answer = False
                        in_answer_sublist = False
                        saw_blank_since_sublist_item = False
                        saw_equation_since_sublist_item = False
                    elif current_q_num is not None and cand_num <= current_q_num:
                        in_answer_sublist = True
                        sublist_expected = cand_num + 1
                        sublist_delim = cand_delim
                        saw_blank_since_sublist_item = False
                        saw_equation_since_sublist_item = False
                    elif in_answer_sublist and cand_num == sublist_expected:
                        later_dup = _section_has_later_question_num(i + 1, cand_num)
                        same_delim = cand_delim == sublist_delim
                        is_step_continuation = later_dup or (
                            same_delim
                            and (not saw_blank_since_sublist_item or saw_equation_since_sublist_item)
                        )
                        if is_step_continuation:
                            sublist_expected += 1
                            saw_blank_since_sublist_item = False
                            saw_equation_since_sublist_item = False
                        else:
                            in_inline_answer = False
                            in_answer_sublist = False
                            saw_blank_since_sublist_item = False
                            saw_equation_since_sublist_item = False
                    elif not re.match(r"^\d+\s*[.、．]\s*(?:步骤|第[一二三四五六七八九十]步)", stripped):
                        in_inline_answer = False
                        in_answer_sublist = False
                        saw_blank_since_sublist_item = False
                        saw_equation_since_sublist_item = False

        # 4. Detect start of inline teacher answer block (blockquote or labeled paragraph)
        if not in_inline_answer:
            if stripped.startswith(">") and _QUOTE_ANSWER_START_RE.search(stripped):
                in_inline_answer = True
                in_answer_sublist = False
                sublist_expected = 0
                sublist_delim = ""
                saw_blank_since_sublist_item = False
                saw_equation_since_sublist_item = False
                i += 1
                continue
            if _INLINE_ANSWER_START_RE.match(stripped):
                in_inline_answer = True
                in_answer_sublist = False
                sublist_expected = 0
                sublist_delim = ""
                saw_blank_since_sublist_item = False
                saw_equation_since_sublist_item = False
                i += 1
                continue

        # 5. While inside an inline answer, consume multi-line fences (including ```svg) and $$...$$ blocks cleanly
        if in_inline_answer:
            if stripped.startswith("```"):
                if in_answer_sublist:
                    saw_equation_since_sublist_item = True
                i += 1
                while i < n and not lines[i].strip().startswith("```"):
                    i += 1
                if i < n:
                    i += 1
                continue
            if stripped.startswith("$$"):
                if in_answer_sublist:
                    saw_equation_since_sublist_item = True
                if stripped.endswith("$$") and len(stripped) > 4:
                    i += 1
                    continue
                i += 1
                while i < n:
                    if lines[i].strip().endswith("$$"):
                        i += 1
                        break
                    i += 1
                continue
            i += 1
            continue

        # 6. Normal question stem content — track section/question numbers & preserve stem math + ```svg intact
        if stripped.startswith("#"):
            current_q_num = None
        elif not ln.startswith((" ", "\t", ">")):
            q_mk = _extract_question_marker(stripped)
            if q_mk is not None:
                current_q_num = q_mk[0]

        if stripped.startswith("```"):
            out.append(ln)
            i += 1
            while i < n:
                out.append(lines[i])
                if lines[i].strip().startswith("```"):
                    i += 1
                    break
                i += 1
            continue

        out.append(ln)
        i += 1

    return "\n".join(out).rstrip()


def _split_section_heading(text: str) -> tuple[str, str]:
    """Split '一、单项选择题（本大题共 5 小题，每小题 4 分，共 20 分）' into (left, right)."""
    s = text.strip()
    m = re.match(r"^(.*?)[（(]([^（）()]{3,48}分[^（）()]*)[）)]\s*$", s)
    if m:
        return m.group(1).strip(), m.group(2).strip()
    # Also handle Gaokao colon style in training mode: '一、选择题：本题共 4 小题，每小题 5 分，共 20 分。...'
    m_colon = re.match(r"^(.*?)[：:]\s*((?:本(?:大)?题共|共)\s*\d+\s*(?:小)?题[^。]{0,36}分)(?:[。．]\s*(.*))?$", s)
    if m_colon:
        return m_colon.group(1).strip(), m_colon.group(2).strip()
    # Also handle space-separated score summary like "一、判断题   10 题，每题 1 分，共 10 分"
    m2 = re.match(r"^(.*?\S)\s{2,}(\d+\s*(?:小)?题.{0,36}分.*)$", s)
    if m2:
        return m2.group(1).strip(), m2.group(2).strip()
    return s, ""


def _parse_markdown_table(lines: list[str], start: int) -> tuple[list[list[str]], int]:
    rows: list[list[str]] = []
    i = start
    while i < len(lines):
        ln = lines[i].strip()
        if not ln.startswith("|"):
            break
        cells = [c.strip() for c in ln.strip("|").split("|")]
        if all(re.match(r"^:?-{2,}:?$", c) for c in cells if c):
            i += 1
            continue
        rows.append(cells)
        i += 1
    return rows, i


def _render_typst_table(rows: list[list[str]], *, exam_style: str = "training") -> str:
    if not rows:
        return ""
    col_count = max(len(r) for r in rows)
    if col_count == 0:
        return ""
    header = rows[0] + [""] * (col_count - len(rows[0]))
    body = [r + [""] * (col_count - len(r)) for r in rows[1:]]
    cols = ", ".join(["1fr"] * col_count)

    is_std = exam_style == "standard"
    stroke_rule = '0.55pt + rgb("#111111")' if is_std else '0.5pt + rgb("#cbd5e1")'
    fill_rule = (
        '(_, y) => if y == 0 { rgb("#f2f2f2") } else { white }'
        if is_std
        else '(_, y) => if y == 0 { rgb("#163c67") } else if calc.even(y) { rgb("#f4f7fb") } else { white }'
    )
    head_fill = 'rgb("#111111")' if is_std else "white"

    parts = [
        "#block(above: 8pt, below: 11pt)[",
        "  #table(",
        f"    columns: ({cols}),",
        "    inset: (x: 7pt, y: 5.5pt),",
        f"    stroke: {stroke_rule},",
        f"    fill: {fill_rule},",
        "    align: (_, y) => if y == 0 { center + horizon } else { left + horizon },",
        "    table.header("
        + ", ".join(
            f'text(fill: {head_fill}, weight: "bold", size: 9.5pt)[{_convert_inline_markdown_to_typst(cell)}]'
            for cell in header
        )
        + "),",
    ]
    for r in body:
        parts.append(
            "    "
            + ", ".join(f"[{_convert_inline_markdown_to_typst(cell)}]" for cell in r)
            + ","
        )
    parts.append("  )")
    parts.append("]")
    return "\n".join(parts)


def _estimate_display_width(text: str) -> int:
    """Roughly estimate visual half-width character count for adaptive 4-col / 2x2 / 1-col choice grid."""
    plain = re.sub(r"\\(?:frac|dfrac|tfrac)\{([^{}]+)\}\{([^{}]+)\}", r"\1", text)
    plain = re.sub(r"\\[a-zA-Z]+", "X", plain)
    plain = re.sub(r"[\$\{\}\*\*`]", "", plain)
    width = 0
    for ch in plain:
        width += 2 if ord(ch) > 127 else 1
    return width


def _render_choice_options_grid(
    options: list[tuple[str, str]],
    *,
    exam_style: str = "training",
) -> str:
    """Render A/B/C/D options cleanly in 4-col (short), 2x2 (medium), or 1-col (long)."""
    max_w = max((_estimate_display_width(body) for _, body in options), default=0)
    is_std = exam_style == "standard"
    label_color = '#111111' if is_std else '#235a90'
    label_weight = '"regular"' if is_std else '"semibold"'
    cells = [
        f'[#text(fill: rgb("{label_color}"), weight: {label_weight})[{letter}.]#h(0.35em){_convert_inline_markdown_to_typst(body)}]'
        for letter, body in options
    ]
    if len(options) == 4 and max_w <= 15:
        return (
            "#block(above: 0.78em, below: 1.05em, inset: (left: 1.2em), width: 100%)[\n"
            "  #grid(\n"
            "    columns: (1fr, 1fr, 1fr, 1fr),\n"
            "    column-gutter: 12pt,\n"
            "    row-gutter: 0.92em,\n"
            "    " + ",\n    ".join(cells) + ",\n"
            "  )\n"
            "]"
        )
    if 2 <= len(options) <= 6 and max_w <= 36:
        return (
            "#block(above: 0.78em, below: 1.05em, inset: (left: 1.2em), width: 100%)[\n"
            "  #grid(\n"
            "    columns: (1fr, 1fr),\n"
            "    column-gutter: 18pt,\n"
            "    row-gutter: 0.95em,\n"
            "    " + ",\n    ".join(cells) + ",\n"
            "  )\n"
            "]"
        )
    return (
        "#block(above: 0.78em, below: 1.05em, inset: (left: 1.2em), width: 100%)[\n"
        "  #grid(\n"
        "    columns: (1fr,),\n"
        "    row-gutter: 0.92em,\n"
        "    " + ",\n    ".join(cells) + ",\n"
        "  )\n"
        "]"
    )


_ANS_KEY_PREFIX_RE = re.compile(
    r"^(?:\*\*)?[\[【]?(?:参考答案|标准答案|参考解答|答案)[\]】]?(?:\*\*)?[：:]\s*(.*)$"
)
_ANS_EXP_PREFIX_RE = re.compile(
    r"^(?:\*\*)?[\[【]?(?:解析与得分点|解析|评分标准|教师解析)[\]】]?(?:\*\*)?[：:]\s*(.*)$"
)
_NUMBERED_ANS_KEY_RE = re.compile(
    r"^(?:\*\*)?(\d+)\s*[.、．](?:\*\*)?\s*(?:\*\*)?(?:[\[【]?(?:参考答案|标准答案|参考解答|答案)[\]】]?(?:\*\*)?[：:])\s*(.*)$"
)
_TRAILING_SCORE_DOTS_RE = re.compile(
    r"(?<!\s)\s*(?:(?:……|\.{3,6}|···)\s*)?[（(]\s*(\d+(?:\.\d+)?\s*分)\s*[)）]\s*$"
)
_SUBSTEP_LEADER_RE = re.compile(
    r"^(?:\*\*)?([（(]\d+[)）]|[（(][ivxIVX]+[)）]|[A-F]\s*[.、．：:])(?:\*\*)?\s*(.+)$"
)


_STANDALONE_SCORE_LINE_RE = re.compile(
    r"^(?:……|\.{3,6}|···)\s*[（(]\s*(\d+(?:\.\d+)?\s*分)\s*[)）]\s*$"
)
_SUBJECTIVE_Q_HEAD_RE = re.compile(
    r"^(?:\*\*)?(\d+)\s*[.、．]\s*(?:\*\*)?[（(]\s*(\d+(?:\.\d+)?\s*分)\s*[)）]\s*(.*)$"
)


def _format_solution_line_typst(raw_line: str, *, is_standard: bool = False) -> str:
    """Convert a solution/step line to Typst with right-aligned non-detaching scoring points."""
    s = _strip_emphasis_asterisks_outside_math_and_code(strip_inline_citation_noise(raw_line.strip()))
    if not s:
        return ""
    pts_color = "#444444" if is_standard else "#475569"
    m_only_pts = _STANDALONE_SCORE_LINE_RE.match(s)
    if m_only_pts:
        pts_text = m_only_pts.group(1).strip()
        return f'#align(right)[#box[#text(size: 9.8pt, fill: rgb("{pts_color}"))[……（{_escape_typst_text(pts_text)}）]]]'
    m_pts = _TRAILING_SCORE_DOTS_RE.search(s)
    if m_pts and m_pts.start() > 2:
        main_part = s[: m_pts.start()].rstrip()
        pts_text = m_pts.group(1).strip()
        # Do NOT split bare question headers like `15. (10 分)` into `15. ... (10 分)`
        non_num_body = re.sub(r"[\d.、．\s第题]", "", main_part)
        has_explicit_dots = bool(re.search(r"(?:……|\.{3,6}|···)\s*[（(]", s[m_pts.start() :]))
        if main_part and len(non_num_body) >= 2 and (has_explicit_dots or len(main_part) >= 8):
            return (
                f"#exam-scored-line[{_convert_inline_markdown_to_typst(main_part)}]"
                f"[{_escape_typst_text(pts_text)}]"
            )
    return _convert_inline_markdown_to_typst(s)


def _render_hanging_step_lines(
    leader: str,
    lines: list[str],
    *,
    is_standard: bool = False,
    is_question_subq: bool = False,
) -> str:
    clean_leader = leader.strip()
    if is_question_subq:
        body_typst = " \\\n".join(
            _convert_inline_markdown_to_typst(strip_inline_citation_noise(ln.strip()))
            for ln in lines
            if ln.strip()
        )
        is_short_subq_head = len(lines) == 1 and len(lines[0].strip()) <= 72
        return f"#exam-subq(keep-next: {'true' if is_short_subq_head else 'false'})[{_escape_typst_text(clean_leader)}][{body_typst}]"

    formatted_parts: list[str] = []
    for idx, ln in enumerate(lines):
        s = ln.strip()
        if not s:
            continue
        rendered = _format_solution_line_typst(s, is_standard=is_standard)
        is_first_short_head = idx == 0 and len(lines) >= 2 and len(s) <= 72
        if rendered.startswith("#exam-scored-line[") or rendered.startswith("#align(right)["):
            if is_first_short_head:
                formatted_parts.append(f"#block(above: 0pt, below: 0.55em, width: 100%, sticky: true, breakable: false)[{rendered}]")
            else:
                formatted_parts.append(rendered)
        else:
            if is_first_short_head:
                formatted_parts.append(f"#block(above: 0pt, below: 0.55em, width: 100%, sticky: true, breakable: false)[{rendered}]")
            else:
                formatted_parts.append(f"#block(above: 0.85em, below: 0.95em, width: 100%)[{rendered}]")
    if len(formatted_parts) == 1 and not formatted_parts[0].startswith(("#exam-scored-line[", "#align(right)[")):
        body_typst = _format_solution_line_typst(lines[0], is_standard=is_standard)
    else:
        body_typst = "\n".join(formatted_parts)
    is_short_step_head = len(lines) == 1 and len(lines[0].strip()) <= 72
    if is_short_step_head:
        return f"#exam-step(keep-next: true)[{_escape_typst_text(clean_leader)}][{body_typst}]"
    # When a multi-line step starts with a short titled header (e.g. "(2) clean_and_slice 缺陷分析：（6 分）"),
    # emit the header as a sticky block followed by the indented explanation blocks so Typst's page breaker
    # NEVER leaves the short title orphaned at the bottom of a page while pushing its explanation to the next page.
    if len(formatted_parts) >= 2 and len(lines[0].strip()) <= 72:
        head_rendered = _format_solution_line_typst(lines[0].strip(), is_standard=is_standard)
        rest_body = "\n".join(formatted_parts[1:])
        return (
            f"#exam-step(keep-next: true)[{_escape_typst_text(clean_leader)}][{head_rendered}]\n"
            f"#block(above: -0.45em, below: 1.0em, inset: (left: 2.2em), width: 100%, breakable: true)[\n{rest_body}\n]"
        )
    return f"#exam-step[{_escape_typst_text(clean_leader)}][{body_typst}]"


def _render_hanging_step(leader: str, rest: str, *, is_standard: bool = False) -> str:
    return _render_hanging_step_lines(leader, [rest], is_standard=is_standard)


def _is_short_objective_answer(ans_text: str) -> bool:
    t = ans_text.strip()
    return bool(t) and len(t) <= 32 and "\n" not in t


def _format_merged_answer_lines(
    raw_lines: list[str],
    *,
    question_num: str | None = None,
    is_standard: bool = False,
) -> str:
    """Format answer/explanation lines using crisp boxed [答案] / [解析] tags and clean hanging-indent steps."""
    cleaned = [strip_inline_citation_noise(ln.strip()) for ln in raw_lines if ln.strip()]
    if not cleaned:
        return ""

    out_blocks: list[str] = []
    first = cleaned[0]
    m_key = _ANS_KEY_PREFIX_RE.match(first)
    if m_key:
        ans_head = m_key.group(1).strip()
        exp_lines: list[str] = []
        for extra in cleaned[1:]:
            m_exp = _ANS_EXP_PREFIX_RE.match(extra)
            if m_exp:
                exp_body = m_exp.group(1).strip()
                if exp_body:
                    exp_lines.append(exp_body)
            else:
                exp_lines.append(extra)
        inner_blocks: list[str] = []
        if ans_head:
            highlight = "true" if _is_short_objective_answer(ans_head) else "false"
            inner_blocks.append(
                f"#exam-answer-box(highlight: {highlight})[{_format_solution_line_typst(ans_head, is_standard=is_standard)}]"
            )
        if exp_lines:
            rendered_exp = []
            for eln in exp_lines:
                sm = _SUBSTEP_LEADER_RE.match(eln)
                if sm:
                    rendered_exp.append(_render_hanging_step(sm.group(1), sm.group(2), is_standard=is_standard))
                else:
                    rendered_exp.append(_format_solution_line_typst(eln, is_standard=is_standard))
            if not _SUBSTEP_LEADER_RE.match(exp_lines[0]):
                head_exp = rendered_exp[0]
                tail_parts: list[str] = []
                for extra_r in rendered_exp[1:]:
                    if extra_r.startswith(("#exam-step[", "#exam-scored-line[", "#align(right)[")):
                        tail_parts.append(extra_r)
                    else:
                        tail_parts.append(f"#block(above: 0.9em, below: 0.95em, width: 100%)[{extra_r}]")
                tail_exp = "\n".join(tail_parts)
                if tail_exp:
                    inner_blocks.append(f"#exam-explain-box[{head_exp}]\n{tail_exp}")
                else:
                    inner_blocks.append(f"#exam-explain-box[{head_exp}]")
            else:
                inner_blocks.append('#exam-explain-box[]\n' + "\n".join(rendered_exp))
        if question_num:
            joined_inner = "\n".join(inner_blocks)
            out_blocks.append(
                f"#exam-answer-item[{_escape_typst_text(question_num)}\\.][\n{joined_inner}\n]"
            )
        else:
            out_blocks.extend(inner_blocks)
        return "\n".join(out_blocks)

    m_exp0 = _ANS_EXP_PREFIX_RE.match(first)
    if m_exp0:
        first_body = m_exp0.group(1).strip()
        rest_lines = cleaned[1:]
        rendered_rest = []
        for eln in rest_lines:
            sm = _SUBSTEP_LEADER_RE.match(eln)
            rendered_rest.append(
                _render_hanging_step(sm.group(1), sm.group(2), is_standard=is_standard)
                if sm
                else _format_solution_line_typst(eln, is_standard=is_standard)
            )
        head_block = f"#exam-explain-box[{_format_solution_line_typst(first_body, is_standard=is_standard)}]"
        if rendered_rest:
            return head_block + "\n" + "\n".join(rendered_rest)
        return head_block

    body_parts = [_format_solution_line_typst(r, is_standard=is_standard) for r in cleaned]
    return f"#exam-answer-box[{' \\\n'.join(body_parts)}]"


def _clean_question_stem(text: str, *, strip_repeat_score: bool) -> str:
    """Clean redundant '(1 分)', emphasis asterisks, and ugly '答：____' from question stems."""
    s = _strip_emphasis_asterisks_outside_math_and_code(strip_inline_citation_noise(text.strip()))
    if strip_repeat_score:
        s = _LEADING_REPEAT_SCORE_RE.sub(r"\1", s)
    # Normalize `1.若甲` -> `1. 若甲` so numbering always breathes nicely
    s = re.sub(r"^(\d+)\.\s*", r"\1. ", s)
    s = _strip_trailing_answer_blanks(s)
    return s


def _build_footer_label(title: str, exam_style: str, mode: PdfExportMode) -> str:
    base = title.strip() or "模拟试卷"
    if mode == "student":
        suffix = "空白答题卷"
    elif exam_style == "standard":
        suffix = "全真模拟卷"
    else:
        suffix = "模拟训练卷"
    if suffix in base or (mode != "student" and ("模拟卷" in base or "训练卷" in base or "预测卷" in base)):
        return base
    return f"{base} · {suffix}"


def _build_header_badge(exam_style: str, answer_mode: str, mode: PdfExportMode) -> str:
    if mode == "student":
        return "全真模拟卷 · 空白答题卷" if exam_style == "standard" else "模拟训练卷 · 空白答题卷"
    if exam_style == "standard":
        return "全真模拟卷 · 教师解析版" if answer_mode == "teacher_annotated" else "全真模拟卷"
    return "模拟训练卷 · 教师解析版" if answer_mode == "teacher_annotated" else "模拟训练卷"


def _infer_standard_subject_footer(title: str) -> str:
    """Return a clean centered subject footer prefix without single-discipline hardcoding
    or awkward mid-word English truncation."""
    cleaned = title.strip()
    # Strip leading audit/test labels like "Round 1 验收 · " if present before a real course name
    if "·" in cleaned:
        parts = [p.strip() for p in cleaned.split("·") if p.strip()]
        if len(parts) >= 2 and re.search(r"^(?:Round\s*\d+|测试|验收|第\s*\d+\s*套)", parts[0], re.IGNORECASE):
            cleaned = " · ".join(parts[1:])
    cleaned = re.sub(
        r"(?<!\s)\s*(?:[·•—\-]\s*)?(?:期末模拟试卷|期中模拟试卷|全真模拟试卷|模拟训练试卷|模拟试卷|全真模拟卷|模拟训练卷|冲刺预测卷|模拟卷|预测卷|真题卷|空白答题卷|教师解析版|解析版).*$",
        "",
        cleaned,
    ).strip()
    cleaned = re.sub(
        r"^(?:\d{4}\s*年(?:度)?\s*)?(?:全国\s*[ⅠⅡⅢ甲乙一二三]*卷?\s*)?(?:新高考|高考|考研|研究生入学|普通高校|本科|大学)?\s*",
        "",
        cleaned,
    ).strip()
    if cleaned:
        max_len = 22
        if len(cleaned) > max_len:
            cut = cleaned[:max_len]
            # Avoid slicing mid-ASCII word
            if cleaned[max_len].isascii() and cleaned[max_len].isalnum():
                cut = re.sub(r"[A-Za-z0-9]+$", "", cut).rstrip(" ·•—-")
            cleaned = cut or cleaned[:max_len]
        return f"{cleaned}试题"
    return "模拟试题"


def _build_training_preamble(
    *,
    clean_title: str,
    safe_title: str,
    footer_label: str,
    header_right: str,
    eyebrow_label: str,
) -> str:
    return f"""
#set document(title: {json.dumps(clean_title, ensure_ascii=False)})
#set page(
  paper: "a4",
  margin: (top: 23mm, bottom: 21mm, left: 21mm, right: 21mm),
  header: context [
    #if counter(page).get().first() > 1 [
      #set text(size: 8.3pt, fill: rgb("#64748b"))
      #grid(
        columns: (1fr, auto),
        align: (left, right),
        [{safe_title}],
        [{header_right}],
      )
      #v(-5pt)
      #line(length: 100%, stroke: 0.45pt + rgb("#dce4ee"))
    ]
  ],
  footer: context [
    #set text(size: 8.4pt, fill: rgb("#64748b"))
    #line(length: 100%, stroke: 0.45pt + rgb("#dce4ee"))
    #v(-4pt)
    #grid(
      columns: (1fr, auto),
      align: (left, right),
      [{footer_label}],
      [第 #counter(page).display() 页 / 共 #counter(page).final().first() 页],
    )
  ],
)
#set text(
  font: ("Times New Roman", "WenYuan Serif SC", "Noto Serif SC", "Source Han Serif SC", "STZhongsong", "Songti SC", "SimSun"),
  size: 11pt,
  fill: rgb("#1e293b"),
  lang: "zh",
)
#show math.equation: set text(
  font: ("New Computer Modern Math", "WenYuan Serif SC", "Noto Serif SC", "Source Han Serif SC", "SimSun"),
  size: 11pt,
)
#set raw(theme: none)
#show raw.where(block: false): set text(
  font: ("Times New Roman", "WenYuan Serif SC", "Noto Serif SC", "Source Han Serif SC", "STZhongsong", "Songti SC", "SimSun"),
  size: 1.25em,
)
#show raw.where(block: true): set text(
  font: ("Cascadia Mono", "Consolas", "DejaVu Sans Mono", "Source Han Sans SC", "Microsoft YaHei", "SimHei"),
  size: 9.2pt,
  weight: "regular",
  fill: rgb("#111111"),
)
#show raw.where(block: true): set par(leading: 0.72em, spacing: 0.72em)
#set par(leading: 1.08em, spacing: 1.08em, justify: false)
#set list(indent: 1.2em, body-indent: 0.5em)

#let c-primary = rgb("#163c67")
#let c-accent = rgb("#235a90")

#let exam-h1(body, subtitle: none) = {{
  block(above: 0pt, below: 16pt, width: 100%)[
    #text(size: 9.2pt, weight: "medium", fill: c-accent, tracking: 0.06em)[{eyebrow_label}]
    #v(3pt)
    #text(size: 18.5pt, weight: "bold", fill: c-primary)[#body]
    #if subtitle != none [
      #v(6pt)
      #text(size: 9.6pt, fill: rgb("#475569"))[#subtitle]
    ]
    #v(7pt)
    #line(length: 100%, stroke: 1.2pt + c-primary)
  ]
}}

#let exam-section(left-title, right-meta) = {{
  block(above: 20pt, below: 11pt, sticky: true, width: 100%)[
    #grid(
      columns: (1fr, auto),
      align: (left + horizon, right + horizon),
      box(inset: (left: 8.5pt, y: 1pt), stroke: (left: 3pt + c-primary))[
        #text(size: 12.4pt, weight: "bold", fill: c-primary)[#left-title]
      ],
      text(size: 9.4pt, fill: rgb("#475569"))[#right-meta],
    )
    #v(3pt)
    #line(length: 100%, stroke: 0.55pt + rgb("#d4dfec"))
  ]
}}

#let exam-q-sep() = {{
  block(above: 12pt, below: 12pt, width: 100%)[
    #line(length: 100%, stroke: 0.4pt + rgb("#e6ecf2"))
  ]
}}

#let exam-stem(body, keep-next: false) = {{
  block(above: 0.85em, below: 1.08em, sticky: keep-next, width: 100%, breakable: not keep-next)[
    #text(fill: rgb("#0f172a"))[#body]
  ]
}}

#let exam-q-header(num-label, score-label) = {{
  block(above: 0.85em, below: 1.08em, sticky: true, width: 100%)[
    #text(weight: "bold", fill: c-primary)[#num-label]#h(0.25em)#text(fill: rgb("#334155"))[（#score-label）]
  ]
}}

#let exam-subq(leader, body, keep-next: false) = {{
  block(above: 1.08em, below: 1.08em, inset: (left: 2em), width: 100%, sticky: keep-next, breakable: not keep-next)[
    #text(fill: c-primary)[#leader]#h(0.4em)#text(fill: rgb("#0f172a"))[#body]
  ]
}}

#let exam-tag(label, color) = {{
  text(weight: "bold", fill: color)[\\[#label\\]]
}}

#let exam-answer-item(num, body) = {{
  block(above: 1.25em, below: 1.25em, width: 100%, breakable: true)[
    #grid(
      columns: (2.1em, 1fr),
      column-gutter: 0.25em,
      align: (left + top, left + top),
      text(weight: "bold", fill: c-primary)[#num],
      body,
    )
  ]
}}

#let exam-answer-box(prefix: [], highlight: false, body) = {{
  block(above: 0.85em, below: 1.08em, width: 100%, breakable: true)[
    #prefix#exam-tag("答案", c-primary)#h(0.55em)#if highlight [#text(fill: c-accent, weight: "bold")[#body]] else [#text(fill: rgb("#1e293b"))[#body]]
  ]
}}

#let exam-explain-box(body) = {{
  block(above: 0.85em, below: 1.08em, width: 100%, breakable: true)[
    #exam-tag("解析", c-primary)#h(0.55em)#text(fill: rgb("#1e293b"))[#body]
  ]
}}

#let exam-scored-line(body, pts) = {{
  block(above: 0.85em, below: 1.08em, width: 100%, breakable: false)[
    #grid(
      columns: (1fr, auto),
      column-gutter: 8pt,
      align: (left + top, right + bottom),
      text(fill: rgb("#1e293b"))[#body],
      box[#text(size: 9.6pt, fill: rgb("#475569"))[……（#pts）]],
    )
  ]
}}

#let exam-step(leader, body, keep-next: false) = {{
  block(above: 1.08em, below: 1.08em, width: 100%, sticky: keep-next, breakable: not keep-next)[
    #grid(
      columns: (auto, 1fr),
      column-gutter: 6pt,
      align: (left + top, left + top),
      text(weight: "bold", fill: c-primary)[#leader],
      text(fill: rgb("#1e293b"))[#body],
    )
  ]
}}

#let exam-note(body) = {{
  block(
    above: 6pt,
    below: 9pt,
    width: 100%,
    inset: (left: 10pt, y: 4.5pt),
    stroke: (left: 2pt + c-accent),
    breakable: true,
  )[
    #set text(size: 9.6pt, fill: rgb("#334155"))
    #body
  ]
}}

""".strip()


def _build_standard_preamble(
    *,
    clean_title: str,
    footer_subject: str,
) -> str:
    return f"""
#set document(title: {json.dumps(clean_title, ensure_ascii=False)})
#set page(
  paper: "a4",
  margin: (top: 24mm, bottom: 22mm, left: 22mm, right: 22mm),
  footer: context [
    #align(center)[
      #text(
        font: ("Times New Roman", "SimSun", "WenYuan Serif SC", "Noto Serif SC", "Source Han Serif SC"),
        size: 9.2pt,
        fill: rgb("#111111"),
      )[{footer_subject}第 #counter(page).display() 页（共 #counter(page).final().first() 页）]
    ]
  ],
)
#set text(
  font: ("Times New Roman", "SimSun", "WenYuan Serif SC", "Noto Serif SC", "Source Han Serif SC", "Songti SC"),
  size: 11.5pt,
  fill: rgb("#111111"),
  lang: "zh",
)
#show math.equation: set text(
  font: ("New Computer Modern Math", "SimSun", "WenYuan Serif SC", "Source Han Serif SC"),
  size: 11.5pt,
)
#set raw(theme: none)
#show raw.where(block: false): set text(
  font: ("Times New Roman", "SimSun", "WenYuan Serif SC", "Noto Serif SC", "Source Han Serif SC", "Songti SC"),
  size: 1.25em,
)
#show raw.where(block: true): set text(
  font: ("Cascadia Mono", "Consolas", "DejaVu Sans Mono", "SimSun", "Source Han Sans SC", "Microsoft YaHei", "SimHei"),
  size: 9.2pt,
  weight: "regular",
  fill: rgb("#111111"),
)
#show raw.where(block: true): set par(leading: 0.72em, spacing: 0.72em)
#set par(leading: 1.12em, spacing: 1.12em, justify: false)
#set list(indent: 1.5em, body-indent: 0.5em)

#let f-std-head = ("Times New Roman", "SimHei", "Source Han Sans SC", "Microsoft YaHei", "Heiti SC")

#let exam-h1(body, subtitle: none) = {{
  block(above: 0pt, below: 15pt, width: 100%)[
    #align(center)[
      #text(font: f-std-head, size: 17.5pt, weight: "regular", fill: rgb("#000000"))[#body]
      #if subtitle != none [
        #v(6pt)
        #text(font: f-std-head, size: 11pt, weight: "regular", fill: rgb("#111111"))[#subtitle]
      ]
    ]
  ]
}}

#let exam-section(left-title, right-meta) = {{
  block(above: 18pt, below: 10pt, sticky: true, width: 100%)[
    #text(font: f-std-head, size: 11.5pt, weight: "regular", fill: rgb("#000000"))[#left-title#if right-meta != [] [：#right-meta]]
  ]
}}

#let exam-q-sep() = {{
  v(14pt)
}}

#let exam-stem(body, keep-next: false) = {{
  block(above: 0.9em, below: 1.12em, sticky: keep-next, width: 100%, breakable: not keep-next)[
    #text(fill: rgb("#000000"))[#body]
  ]
}}

#let exam-q-header(num-label, score-label) = {{
  block(above: 0.9em, below: 1.12em, sticky: true, width: 100%)[
    #text(fill: rgb("#000000"))[#num-label（#score-label）]
  ]
}}

#let exam-subq(leader, body, keep-next: false) = {{
  block(above: 1.12em, below: 1.12em, inset: (left: 2em), width: 100%, sticky: keep-next, breakable: not keep-next)[
    #text(fill: rgb("#000000"))[#leader#h(0.4em)#body]
  ]
}}

#let exam-tag(label, color) = {{
  text(font: f-std-head, weight: "regular", fill: rgb("#000000"))[\\[#label\\]]
}}

#let exam-answer-item(num, body) = {{
  block(above: 1.3em, below: 1.3em, width: 100%, breakable: true)[
    #grid(
      columns: (2.1em, 1fr),
      column-gutter: 0.25em,
      align: (left + top, left + top),
      strong[#num],
      body,
    )
  ]
}}

#let exam-answer-box(prefix: [], highlight: false, body) = {{
  block(above: 0.9em, below: 1.12em, width: 100%, breakable: true)[
    #prefix#exam-tag("答案", rgb("#000000"))#h(0.55em)#if highlight [#strong[#body]] else [#body]
  ]
}}

#let exam-explain-box(body) = {{
  block(above: 0.9em, below: 1.12em, width: 100%, breakable: true)[
    #exam-tag("解析", rgb("#000000"))#h(0.55em)#body
  ]
}}

#let exam-scored-line(body, pts) = {{
  block(above: 0.9em, below: 1.12em, width: 100%, breakable: false)[
    #grid(
      columns: (1fr, auto),
      column-gutter: 8pt,
      align: (left + top, right + bottom),
      body,
      box[#text(size: 9.8pt, fill: rgb("#444444"))[……（#pts）]],
    )
  ]
}}

#let exam-step(leader, body, keep-next: false) = {{
  block(above: 1.12em, below: 1.12em, width: 100%, sticky: keep-next, breakable: not keep-next)[
    #grid(
      columns: (auto, 1fr),
      column-gutter: 6pt,
      align: (left + top, left + top),
      strong[#leader],
      body,
    )
  ]
}}

#let exam-note(body) = {{
  block(
    above: 6pt,
    below: 9pt,
    width: 100%,
    inset: (left: 10pt, y: 4pt),
    stroke: (left: 1.2pt + rgb("#333333")),
    breakable: true,
  )[
    #set text(size: 9.8pt, fill: rgb("#111111"))
    #body
  ]
}}

""".strip()


def exam_student_markdown(markdown: str, *, answer_mode: str) -> str:
    cleaned = _strip_student_inline_answers(strip_inline_citation_noise(markdown), answer_mode=answer_mode)
    return re.sub(
        r"^((?:\*{0,2})(?:考试时长|建议时长|课程名称|满分|总分|难度)[^\n]*?)(教师解析版)",
        r"\1空白答题卷",
        cleaned,
        flags=re.MULTILINE,
    )


def build_exam_typst_source(
    title: str,
    content_markdown: str,
    *,
    exam_style: str = "training",
    answer_mode: str = "blank_plus_key",
    mode: PdfExportMode = "auto",
    smart_whitespace: ExamSmartWhitespace = "standard",
    include_svgs: bool = True,
    question_marks: bool = False,
) -> str:
    """Compile structured exam paper Markdown into publication-grade dual-track Typst A4 source."""
    md = (content_markdown or "").replace("\r\n", "\n").replace("\r", "\n")
    md = strip_inline_citation_noise(md)
    # Remove any accidental '绝密★启用前' if an LLM emitted it despite instructions
    md = re.sub(r"^\s*绝密\s*[★*☆]\s*启用前\s*$", "", md, flags=re.MULTILINE)
    if mode == "student":
        md = exam_student_markdown(md, answer_mode=answer_mode)
    use_whitespace = smart_whitespace != "off" and (
        mode == "student" or (mode == "auto" and answer_mode == "blank_plus_key")
    )

    is_standard = exam_style == "standard"
    clean_title = title.strip() or "模拟试卷"
    safe_title = _escape_typst_text(clean_title)
    footer_label = _escape_typst_text(_build_footer_label(clean_title, exam_style, mode))
    header_right = _escape_typst_text(
        "空白答题卷" if mode == "student" else ("全真模拟卷" if is_standard else "模拟训练卷")
    )
    eyebrow_label = _escape_typst_text(_build_header_badge(exam_style, answer_mode, mode))

    if is_standard:
        preamble = _build_standard_preamble(
            clean_title=clean_title,
            footer_subject=_escape_typst_text(_infer_standard_subject_footer(clean_title)),
        )
    else:
        preamble = _build_training_preamble(
            clean_title=clean_title,
            safe_title=safe_title,
            footer_label=footer_label,
            header_right=header_right,
            eyebrow_label=eyebrow_label,
        )
    if use_whitespace:
        preamble += "\n\n" + _WRITING_QUESTION.replace(
            "WRITING_WIDTH", "166mm" if is_standard else "168mm",
        ).replace("WRITING_COMPACT", "true" if smart_whitespace == "standard" else "false")
    if question_marks:
        preamble += '''
#let exam-mark(id, edge) = [#metadata((id: id, edge: edge)) <exam-q-mark>]
'''

    lines = md.splitlines()
    blocks: list[str] = [preamble, ""]
    has_h1 = False
    seen_section_heading = False
    in_notice_block = False
    last_notice_num = 0
    section_points = 0.0
    section_is_subjective = False
    section_is_objective = False
    question_count_in_section = 0
    in_answer_key_section = False
    pending_question_block_indices: list[int] = []
    writing_start: int | None = None
    writing_points = 0.0
    writing_subquestions = 0
    writing_has_choices = False
    marked_question: str | None = None
    marked_occurrences: dict[int, int] = {}

    i = 0
    n = len(lines)

    def _peek_next_non_empty(start_idx: int) -> str:
        j = start_idx
        while j < n and not lines[j].strip():
            j += 1
        return lines[j].strip() if j < n else ""

    def _consume_trailing_standalone_score(start_idx: int) -> tuple[str | None, int]:
        j = start_idx
        while j < n and not lines[j].strip():
            j += 1
        if j < n:
            m_sc = _STANDALONE_SCORE_LINE_RE.match(lines[j].strip())
            if m_sc:
                return m_sc.group(1).strip(), j + 1
        return None, start_idx

    def _is_meta_subtitle_line(text: str) -> bool:
        return bool(
            re.search(r"(?:课程名称|考试时长|建议时长|总分|满分|难度|新版题型|全卷)", text)
            and not _extract_question_marker(text)
            and not text.startswith(("#", "|", ">", "-", "*", "`", "$"))
        )

    def _finish_writing_question() -> None:
        nonlocal writing_start, marked_question
        if marked_question is not None:
            blocks.append(f'#exam-mark("{marked_question}", "end")')
            marked_question = None
        if writing_start is None:
            return
        if not writing_has_choices and (section_is_subjective or writing_subquestions > 0):
            height = _writing_height_mm(writing_points, writing_subquestions, smart_whitespace)
            stem = "\n\n".join(blocks[writing_start:])
            blocks[writing_start:] = [f"#exam-writing-question({height}mm)[\n{stem}\n]"]
        writing_start = None

    while i < n:
        ln = lines[i]
        stripped = ln.strip()

        if not stripped:
            i += 1
            continue

        # Fenced code block or SVG diagram
        if stripped.startswith("```"):
            lang = stripped[3:].strip().lower()
            fence_lines: list[str] = []
            i += 1
            while i < n and not lines[i].strip().startswith("```"):
                fence_lines.append(lines[i])
                i += 1
            if i < n:
                i += 1
            body = "\n".join(fence_lines)
            if lang == "svg" and include_svgs:
                clean_svg = sanitize_svg_for_typst(body, monochrome=is_standard)
                if clean_svg:
                    vb_size = _extract_svg_viewbox_size(clean_svg)
                    ratio = (vb_size[0] / max(vb_size[1], 1.0)) if vb_size else 1.5
                    can_place_right = bool(vb_size and ratio <= 1.95 and vb_size[0] <= 420)
                    # Side-by-side left-text / right-figure for geometric & conic stems (matches 2026 Gaokao Q15/Q16)
                    if (
                        can_place_right
                        and section_is_subjective
                        and not in_answer_key_section
                        and pending_question_block_indices
                    ):
                        start_idx = pending_question_block_indices[0]
                        paired_blocks = blocks[start_idx:]
                        del blocks[start_idx:]
                        pending_question_block_indices.clear()
                        # Keep question header + stem + up to 2 sub-questions beside the compact figure;
                        # any extra sub-questions continue below so very long questions paginate cleanly.
                        if len(paired_blocks) > 4:
                            top_blocks = paired_blocks[:3]
                            overflow_blocks = paired_blocks[3:]
                        else:
                            top_blocks = paired_blocks
                            overflow_blocks = []
                        q_chunk = "\n\n".join(top_blocks)
                        right_col = "31%" if ratio <= 1.45 else "35%"
                        blocks.append(
                            "#block(above: 0.85em, below: 1.08em, width: 100%, breakable: false)[\n"
                            "  #grid(\n"
                            f"    columns: (1fr, {right_col}),\n"
                            "    column-gutter: 14pt,\n"
                            "    align: (left + top, right + top),\n"
                            f"    [\n{q_chunk}\n    ],\n"
                            f'    block(above: 4pt)[#align(center)[#image(bytes({json.dumps(clean_svg, ensure_ascii=False)}), format: "svg", width: 94%)]],\n'
                            "  )\n"
                            "]"
                        )
                        blocks.extend(overflow_blocks)
                        continue

                    fig_width = "42%" if (vb_size and ratio <= 1.45) else "56%"
                    blocks.append(
                        f'#block(above: 8pt, below: 10pt, breakable: false)[#align(center)[#image(bytes({json.dumps(clean_svg, ensure_ascii=False)}), format: "svg", width: {fig_width})]]'
                    )
                    pending_question_block_indices.clear()
                    continue
            escaped_raw = body.replace("```", "'''")
            code_bg = "#fafafa" if is_standard else "#f8fafc"
            code_border = "#d4d4d4" if is_standard else "#cbd5e1"
            code_left = "#333333" if is_standard else "#334155"
            code_radius = "2pt" if is_standard else "3pt"
            code_breakable = "true" if len(fence_lines) > 18 else "false"
            blocks.append(
                f'#block(above: 6pt, below: 8pt, fill: rgb("{code_bg}"), '
                f'stroke: (left: 1.8pt + rgb("{code_left}"), rest: 0.45pt + rgb("{code_border}")), '
                f'inset: (x: 10pt, y: 7.5pt), radius: {code_radius}, width: 100%, breakable: {code_breakable})'
                f'[#raw({json.dumps(escaped_raw, ensure_ascii=False)}, block: true)]'
            )
            pending_question_block_indices.clear()
            continue

        # Display math block $$ ... $$ (handles same-line `$$...$$（3 分）` and bounded multi-line blocks
        # so an unclosed `$$` or trailing score NEVER swallows subsequent Markdown prose!)
        if stripped.startswith("$$"):
            inline_close = stripped.find("$$", 2)
            trailing_after_math = ""
            if inline_close != -1:
                raw_math = stripped[2:inline_close]
                trailing_after_math = stripped[inline_close + 2 :].strip()
                expr = latex_to_typst_math(raw_math)
                i += 1
            else:
                math_lines = [stripped[2:]]
                scan_i = i + 1
                found_close = False
                while scan_i < n and (scan_i - i) <= 14:
                    cur = lines[scan_i].strip()
                    close_pos = cur.find("$$")
                    if close_pos != -1:
                        math_lines.append(cur[:close_pos])
                        trailing_after_math = cur[close_pos + 2 :].strip()
                        scan_i += 1
                        found_close = True
                        break
                    # Never swallow structural boundaries or inline-$ prose if `$$` was left unclosed
                    if (
                        cur.startswith(("#", "```", ">", "|"))
                        or re.match(r"^[-*_]{3,}$", cur)
                        or ("$" in cur and not cur.startswith("$$"))
                        or _NUMBERED_ANS_KEY_RE.match(cur)
                        or (not cur and scan_i + 1 < n and _extract_question_marker(lines[scan_i + 1].strip()) is not None)
                    ):
                        break
                    math_lines.append(lines[scan_i])
                    scan_i += 1
                if found_close:
                    expr = latex_to_typst_math("\n".join(math_lines))
                    i = scan_i
                else:
                    # Unclosed `$$` on a single line: safely render only this line, never eat following prose
                    lone_body = stripped[2:].strip()
                    i += 1
                    if lone_body:
                        blocks.append(_format_solution_line_typst(lone_body, is_standard=is_standard) + "\n")
                    continue

            if expr:
                pts_after: str | None = None
                extra_trailing_text = ""
                if trailing_after_math:
                    m_trail_pts = re.match(
                        r"^(?:……|\.{3,6}|···)?\s*[（(]\s*(\d+(?:\.\d+)?\s*分)\s*[)）]\s*$",
                        trailing_after_math,
                    )
                    if m_trail_pts:
                        pts_after = m_trail_pts.group(1).strip()
                    else:
                        extra_trailing_text = trailing_after_math
                else:
                    pts_after, next_i = _consume_trailing_standalone_score(i)
                    i = next_i
                if pts_after:
                    pts_col = "#444444" if is_standard else "#475569"
                    blocks.append(
                        "#block(above: 0.95em, below: 1.08em, width: 100%, breakable: false)[\n"
                        f"  #align(center)[$ {expr} $]\n"
                        "  #v(0.35em)\n"
                        f'  #align(right)[#box[#text(size: 9.8pt, fill: rgb("{pts_col}"))[……（{_escape_typst_text(pts_after)}）]]]\n'
                        "]"
                    )
                else:
                    blocks.append(f"#block(above: 0.95em, below: 1.08em, width: 100%)[#align(center)[$ {expr} $]]")
                if extra_trailing_text:
                    blocks.append(_format_solution_line_typst(extra_trailing_text, is_standard=is_standard) + "\n")
            continue

        # Horizontal divider
        if re.match(r"^[-*_]{3,}$", stripped):
            _finish_writing_question()
            question_count_in_section = 0
            pending_question_block_indices.clear()
            # Skip redundant dashed divider immediately before trailing Answer Key (which starts on a fresh page)
            nxt_non_empty = _peek_next_non_empty(i + 1)
            if not in_answer_key_section and nxt_non_empty and _ANSWER_SECTION_HEADING_RE.match(nxt_non_empty):
                i += 1
                continue
            line_col = "#111111" if is_standard else "#cbd5e1"
            blocks.append(
                f'#v(8pt)\n#line(length: 100%, stroke: (paint: rgb("{line_col}"), thickness: 0.7pt, dash: "dashed"))\n#v(8pt)'
            )
            i += 1
            continue

        # Standalone non-# answer section heading like `**参考答案与解析**` or `参考答案与解析`
        if (
            not stripped.startswith("#")
            and len(stripped) <= 36
            and "：" not in stripped
            and ":" not in stripped
            and _ANSWER_SECTION_HEADING_RE.match(stripped)
        ):
            _finish_writing_question()
            pending_question_block_indices.clear()
            if not in_answer_key_section and len(blocks) > 2:
                blocks.append("#pagebreak(weak: true)")
            in_answer_key_section = True
            seen_section_heading = True
            section_is_objective = False
            section_is_subjective = False
            question_count_in_section = 0
            clean_ans_title = _strip_emphasis_asterisks_outside_math_and_code(
                strip_inline_citation_noise(stripped)
            ).strip("【】")
            blocks.append(f"#exam-section[{_convert_inline_markdown_to_typst(clean_ans_title)}][]")
            i += 1
            continue

        # Headings
        hm = re.match(r"^(#{1,4})\s+(.+)$", stripped)
        if hm:
            lvl = len(hm.group(1))
            htxt = strip_inline_citation_noise(hm.group(2).strip())
            answer_heading = bool(_ANSWER_SECTION_HEADING_RE.match(stripped))
            if lvl <= 2 or answer_heading:
                _finish_writing_question()
            if answer_heading and not in_answer_key_section and len(blocks) > 2:
                blocks.append("#pagebreak(weak: true)")
            if answer_heading:
                in_answer_key_section = True
            pending_question_block_indices.clear()
            if lvl == 1:
                has_h1 = True
                subtitle_typst = "none"
                peek = i + 1
                while peek < n and not lines[peek].strip():
                    peek += 1
                if peek < n and _is_meta_subtitle_line(lines[peek].strip()):
                    meta_line = re.sub(r"\*\*", "", lines[peek].strip())
                    if mode == "student":
                        meta_line = re.sub(r"(?<!\s)\s*[｜|·]\s*教师解析版", " ｜ 空白答题卷", meta_line)
                        meta_line = meta_line.replace("教师解析版", "空白答题卷")
                    subtitle_typst = f"[{_convert_inline_markdown_to_typst(meta_line)}]"
                    i = peek + 1
                else:
                    i += 1
                blocks.append(
                    f"#exam-h1(subtitle: {subtitle_typst})[{_convert_inline_markdown_to_typst(htxt)}]"
                )
                continue
            elif lvl == 2:
                seen_section_heading = True
                in_notice_block = False
                last_notice_num = 0
                extra_section_hint = ""
                if is_standard:
                    # Keep authentic Gaokao one-piece section header intact
                    if "：" in htxt or ":" in htxt:
                        sep_ch = "：" if "：" in htxt else ":"
                        left_t, right_m = htxt.split(sep_ch, 1)
                        left_t, right_m = left_t.strip(), right_m.strip()
                    else:
                        left_t, right_m = _split_section_heading(htxt)
                else:
                    left_t, right_m = _split_section_heading(htxt)
                    m_trail = re.match(
                        r"^.*?[：:]\s*(?:本(?:大)?题共|共)\s*\d+\s*(?:小)?题[^。]{0,36}分[。．]\s*(.+)$",
                        htxt,
                    )
                    if m_trail:
                        extra_section_hint = m_trail.group(1).strip()
                score_match = _UNIFORM_SECTION_SCORE_RE.search(htxt)
                section_points = min(100.0, float(score_match.group(1))) if score_match else 0.0
                section_is_objective = bool(_OBJECTIVE_SECTION_RE.search(left_t))
                section_is_subjective = not section_is_objective and bool(_SUBJECTIVE_SECTION_RE.search(left_t))
                in_answer_key_section = answer_heading
                question_count_in_section = 0
                blocks.append(
                    f"#exam-section[{_convert_inline_markdown_to_typst(left_t)}][{_convert_inline_markdown_to_typst(right_m)}]"
                )
                if extra_section_hint:
                    blocks.append(
                        f'#block(above: -5pt, below: 8pt)[#text(size: 9.2pt, fill: rgb("#64748b"))[{_convert_inline_markdown_to_typst(extra_section_hint)}]]'
                    )
                i += 1
                continue
            else:
                if is_standard:
                    blocks.append(
                        f'#block(above: 18pt, below: 11pt, sticky: true)[#text(font: f-std-head, size: 11.5pt, weight: "regular", fill: rgb("#000000"))[{_convert_inline_markdown_to_typst(htxt)}]]'
                    )
                else:
                    blocks.append(
                        f'#block(above: 18pt, below: 11pt, sticky: true)[#text(size: 11.4pt, weight: "bold", fill: rgb("#163c67"))[{_convert_inline_markdown_to_typst(htxt)}]]'
                    )
                i += 1
                continue

        # Markdown Table
        if stripped.startswith("|") and i + 1 < n and lines[i + 1].strip().startswith("|"):
            rows, next_i = _parse_markdown_table(lines, i)
            if rows:
                blocks.append(_render_typst_table(rows, exam_style=exam_style))
                i = next_i
                continue

        # Blockquote
        if stripped.startswith(">"):
            quote_lines: list[str] = []
            while i < n and lines[i].strip().startswith(">"):
                quote_lines.append(re.sub(r"^>\s?", "", lines[i].strip()))
                i += 1
            non_empty_q = [ql.strip() for ql in quote_lines if ql.strip()]
            is_answer_quote = bool(
                non_empty_q
                and (
                    _ANS_KEY_PREFIX_RE.match(non_empty_q[0])
                    or _ANS_EXP_PREFIX_RE.match(non_empty_q[0])
                    or _QUOTE_ANSWER_START_RE.search(non_empty_q[0])
                )
            )
            if is_answer_quote:
                _finish_writing_question()
                formatted = _format_merged_answer_lines(non_empty_q, is_standard=is_standard)
                if formatted:
                    blocks.append(formatted)
            else:
                rendered_lines = [
                    _convert_inline_markdown_to_typst(ql) if ql else ""
                    for ql in quote_lines
                ]
                joined = " \\\n".join(rendered_lines)
                blocks.append(f"#exam-note[{joined}]")
            pending_question_block_indices.clear()
            continue

        # Choice option group: A/B/C/D (when NOT inside answer key section)
        opt_m = _CHOICE_OPTION_RE.match(stripped) if not in_answer_key_section else None
        if opt_m:
            writing_has_choices = True
            options: list[tuple[str, str]] = []
            while i < n:
                cur_s = lines[i].strip()
                if not cur_s:
                    if i + 1 < n and _CHOICE_OPTION_RE.match(lines[i + 1].strip()):
                        i += 1
                        continue
                    break
                om = _CHOICE_OPTION_RE.match(cur_s)
                if not om:
                    break
                options.append((om.group(1), om.group(2).strip()))
                i += 1
            if options:
                blocks.append(_render_choice_options_grid(options, exam_style=exam_style))
            continue

        # Numbered answer key line inside trailing answer section, e.g. `1. 答案：B` or `**1.** **答案**：B`
        clean_ans_probe = _strip_emphasis_asterisks_outside_math_and_code(stripped)
        num_ans_m = _NUMBERED_ANS_KEY_RE.match(clean_ans_probe) if in_answer_key_section else None
        if num_ans_m:
            q_num = num_ans_m.group(1)
            ans_group = [f"答案：{num_ans_m.group(2).strip()}"]
            i += 1
            while i < n:
                nxt_s = lines[i].strip()
                if not nxt_s:
                    # Peek past a blank line to see if explicit 解析： or option step continues this item
                    peek_s = _peek_next_non_empty(i + 1)
                    peek_clean = _strip_emphasis_asterisks_outside_math_and_code(peek_s)
                    if peek_s and (
                        _ANS_EXP_PREFIX_RE.match(peek_clean)
                        or re.match(r"^[A-F]\s*[.、．：:]\s+", peek_clean)
                    ):
                        i += 1
                        continue
                    break
                nxt_clean = _strip_emphasis_asterisks_outside_math_and_code(nxt_s)
                if (
                    nxt_s.startswith(("#", ">", "```", "$$", "|"))
                    or re.match(r"^[-*_]{3,}$", nxt_s)
                    or _NUMBERED_ANS_KEY_RE.match(nxt_clean)
                    or _ANS_KEY_PREFIX_RE.match(nxt_clean)
                    or (_extract_question_marker(nxt_clean) is not None and _extract_question_marker(nxt_clean)[1] != "()")
                ):
                    break
                ans_group.append(nxt_s)
                i += 1
            formatted = _format_merged_answer_lines(ans_group, question_num=q_num, is_standard=is_standard)
            if formatted:
                blocks.append(formatted)
            continue

        # Inline Answer/Explanation lines
        if _ANS_KEY_PREFIX_RE.match(stripped) or _ANS_EXP_PREFIX_RE.match(stripped):
            _finish_writing_question()
            ans_group = [stripped]
            i += 1
            while i < n:
                nxt_s = lines[i].strip()
                if not nxt_s:
                    if i + 1 < n and _ANS_EXP_PREFIX_RE.match(lines[i + 1].strip()):
                        i += 1
                        continue
                    break
                if _ANS_EXP_PREFIX_RE.match(nxt_s):
                    ans_group.append(nxt_s)
                    i += 1
                    continue
                break
            formatted = _format_merged_answer_lines(ans_group, is_standard=is_standard)
            if formatted:
                blocks.append(formatted)
            pending_question_block_indices.clear()
            continue

        # Hanging-indent sub-step lines inside answers OR subjective question stems, e.g. `(1) (5 分) ...` or `A. 若...`
        substep_m = _SUBSTEP_LEADER_RE.match(stripped)
        writing_subquestion = writing_start is not None and bool(_WRITING_SUBQUESTION_RE.match(stripped))
        if writing_subquestion:
            writing_subquestions += 1
        if substep_m and (writing_subquestion or in_answer_key_section or (section_is_subjective and question_count_in_section > 0)):
            step_lines = [stripped]
            i += 1
            # Do NOT greedily swallow next sub-step, display math, or next question
            while i < n:
                nxt = lines[i].strip()
                if (
                    not nxt
                    or nxt.startswith("#")
                    or nxt.startswith(">")
                    or nxt.startswith("```")
                    or nxt.startswith("$$")
                    or nxt.startswith("|")
                    or re.match(r"^[-*_]{3,}$", nxt)
                    or _SUBSTEP_LEADER_RE.match(nxt)
                    or _NUMBERED_ANS_KEY_RE.match(nxt)
                    or _ANS_KEY_PREFIX_RE.match(nxt)
                    or _ANS_EXP_PREFIX_RE.match(nxt)
                    or _extract_question_marker(nxt) is not None
                ):
                    break
                step_lines.append(nxt)
                i += 1
            first_m = _SUBSTEP_LEADER_RE.match(step_lines[0])
            if first_m:
                leader = first_m.group(1)
                is_q_subq = not in_answer_key_section and (section_is_subjective or writing_subquestion)
                if is_q_subq and is_standard:
                    # Normalize ASCII `(1)` to authentic Gaokao fullwidth `（1）` in standard subjective stems
                    leader = re.sub(r"^\((\d+)\)$", r"（\1）", leader.strip())
                blocks.append(
                    _render_hanging_step_lines(
                        leader,
                        [first_m.group(2), *step_lines[1:]],
                        is_standard=is_standard,
                        is_question_subq=is_q_subq,
                    )
                )
                if not in_answer_key_section and pending_question_block_indices:
                    pending_question_block_indices.append(len(blocks) - 1)
            continue

        # Unordered list item (non-option)
        ul = re.match(r"^[-*+]\s+(.+)$", stripped)
        if ul:
            blocks.append(f"- {_convert_inline_markdown_to_typst(ul.group(1))}")
            i += 1
            continue

        # Notice items ONLY when explicitly inside a 注意事项 block before the first section heading,
        # strictly sequential (1, 2, 3...) and NOT a scored/choice/sub-question stem
        if in_notice_block and not seen_section_heading and not in_answer_key_section:
            notice_mk = _extract_question_marker(stripped)
            if notice_mk is not None:
                n_num, n_delim = notice_mk
                nxt_after_notice = _peek_next_non_empty(i + 1)
                looks_like_question = bool(
                    _QUESTION_SCORE_CUE_RE.search(stripped)
                    or _CHOICE_OPTION_RE.match(nxt_after_notice)
                    or _SUBSTEP_LEADER_RE.match(nxt_after_notice)
                    or _ANS_KEY_PREFIX_RE.match(nxt_after_notice)
                    or _ANS_EXP_PREFIX_RE.match(nxt_after_notice)
                    or (nxt_after_notice.startswith(">") and _QUOTE_ANSWER_START_RE.search(nxt_after_notice))
                    or "____" in stripped
                    or n_delim not in (".", "、")
                    or n_num != last_notice_num + 1
                )
                if looks_like_question:
                    in_notice_block = False
                else:
                    last_notice_num = n_num
                    notice_text = re.sub(r"^(\d+)\.(\s+)", r"\1\\.\2", _convert_inline_markdown_to_typst(stripped))
                    blocks.append(
                        f'#block(above: 0.55em, below: 0.72em, inset: (left: 2em))[#text(size: 10.2pt)[{notice_text}]]'
                    )
                    i += 1
                    continue
            else:
                in_notice_block = False

        # Top-level Question Stem (numbered item inside a question section, OR in legacy headerless papers when not in notice block)
        q_marker = (
            _extract_question_marker(stripped)
            if (not in_notice_block and not ln.startswith((" ", "\t")) and not in_answer_key_section)
            else None
        )
        if q_marker is not None and q_marker[1] != "()":
            stem_lines = [stripped]
            i += 1
            while i < n:
                nxt = lines[i].strip()
                if (
                    not nxt
                    or nxt.startswith("#")
                    or nxt.startswith(">")
                    or nxt.startswith("```")
                    or nxt.startswith("$$")
                    or nxt.startswith("|")
                    or re.match(r"^[-*_]{3,}$", nxt)
                    or re.match(r"^[-*+]\s+", nxt)
                    or _CHOICE_OPTION_RE.match(nxt)
                    or _SUBSTEP_LEADER_RE.match(nxt)
                    or _extract_question_marker(nxt) is not None
                    or _ANS_KEY_PREFIX_RE.match(nxt)
                    or _ANS_EXP_PREFIX_RE.match(nxt)
                ):
                    break
                stem_lines.append(nxt)
                i += 1

            raw_stem = " ".join(stem_lines)
            score_match = _QUESTION_SCORE_CUE_RE.search(raw_stem)
            question_points = min(100.0, float(score_match.group(1))) if score_match else section_points
            cleaned_stem = _clean_question_stem(
                raw_stem,
                strip_repeat_score=section_points > 0 and question_points == section_points,
            )
            _finish_writing_question()
            if question_count_in_section > 0:
                blocks.append("#exam-q-sep()")
            question_count_in_section += 1
            if use_whitespace and not section_is_objective:
                writing_points = question_points
                writing_start = len(blocks)
                writing_subquestions = 0
                writing_has_choices = False
            if question_marks:
                number = q_marker[0]
                occurrence = marked_occurrences.get(number, 0) + 1
                marked_occurrences[number] = occurrence
                marked_question = f"q{number}-{occurrence}"
                blocks.append(f'#exam-mark("{marked_question}", "start")')

            # Only bind stem to the next block when followed by choices, sub-questions, or a diagram
            # (prevents sticky chains that push entire fill-in-the-blank sections off Page 1)
            nxt_after_stem = _peek_next_non_empty(i)
            keep_with_next = writing_start is None and bool(
                _CHOICE_OPTION_RE.match(nxt_after_stem)
                or _SUBSTEP_LEADER_RE.match(nxt_after_stem)
                or nxt_after_stem.startswith("```svg")
            )

            # Match authentic Gaokao subjective layout (Ref I Q15 / Ref II Q16):
            # Question number + score on its own header line, stem paragraph indented 2em below
            subj_m = _SUBJECTIVE_Q_HEAD_RE.match(cleaned_stem) if section_is_subjective else None
            if subj_m and subj_m.group(3).strip():
                q_num_str = subj_m.group(1)
                q_score_str = subj_m.group(2).strip()
                q_body_str = subj_m.group(3).strip()
                # Deduplicate repeated score markers like "(30 分)" at start/end of stem body
                score_num_m = re.search(r"(\d+(?:\.\d+)?)", q_score_str)
                if score_num_m:
                    s_val = re.escape(score_num_m.group(1))
                    dup_re = re.compile(rf"^[（(]\s*{s_val}\s*分\s*[）)]\s*")
                    q_body_str = dup_re.sub("", q_body_str).strip()
                    dup_tail_re = re.compile(rf"\s*[（(]\s*{s_val}\s*分\s*[）)]\s*$")
                    q_body_str = dup_tail_re.sub("", q_body_str).strip()
                blocks.append(f"#exam-q-header[{q_num_str}\\.][{_escape_typst_text(q_score_str)}]")
                head_idx = len(blocks) - 1
                blocks.append(
                    f"#exam-stem(keep-next: {'true' if keep_with_next else 'false'})[#h(2em){_convert_inline_markdown_to_typst(q_body_str)}]"
                )
                pending_question_block_indices = [head_idx, len(blocks) - 1]
                continue

            stem_typst = _convert_inline_markdown_to_typst(cleaned_stem)
            if is_standard:
                stem_typst = re.sub(r"^(\d+)\.(\s+)", r"\1\\.\2", stem_typst)
            else:
                stem_typst = re.sub(
                    r"^(?:#strong\[)?(\d+)\.?(\])?(\s+)",
                    r'#text(weight: "bold", fill: c-primary)[\1\\.]\3',
                    stem_typst,
                )
            blocks.append(
                f"#exam-stem(keep-next: {'true' if keep_with_next else 'false'})[{stem_typst}]"
            )
            pending_question_block_indices = [len(blocks) - 1]
            continue

        # Numbered item inside trailing answer key section (e.g., `13. (13 分)` or `14.`)
        if in_answer_key_section and _extract_question_marker(stripped) is not None:
            q_color = "#111111" if is_standard else "#163c67"
            clean_ans_head = re.sub(r"^(\d+)\.(\s*)", r"\1\\.\2", _convert_inline_markdown_to_typst(stripped))
            below_gap = "1.12em" if is_standard else "1.08em"
            blocks.append(
                f'#block(above: 16pt, below: {below_gap}, sticky: true)[#text(weight: "bold", fill: rgb("{q_color}"))[{clean_ans_head}]]'
            )
            i += 1
            continue

        # Regular paragraph (preserve separate scoring-point lines instead of gluing them onto the next sentence)
        para_lines = [stripped]
        i += 1
        while i < n:
            if _TRAILING_SCORE_DOTS_RE.search(para_lines[-1]):
                break
            nxt = lines[i].strip()
            if (
                not nxt
                or nxt.startswith("#")
                or nxt.startswith(">")
                or nxt.startswith("```")
                or nxt.startswith("$$")
                or nxt.startswith("|")
                or re.match(r"^[-*_]{3,}$", nxt)
                or re.match(r"^[-*+]\s+", nxt)
                or (not in_answer_key_section and _CHOICE_OPTION_RE.match(nxt))
                or _SUBSTEP_LEADER_RE.match(nxt)
                or _extract_question_marker(nxt) is not None
                or _NUMBERED_ANS_KEY_RE.match(nxt)
                or _ANS_KEY_PREFIX_RE.match(nxt)
                or _ANS_EXP_PREFIX_RE.match(nxt)
            ):
                break
            para_lines.append(nxt)
            i += 1

        raw_para = _strip_trailing_answer_blanks(" ".join(para_lines))
        if raw_para:
            # Gaokao "注意事项：" bold heading activates notice-item formatting until first section heading
            if re.match(r"^(?:\*\*)?注意事项[：:]?(?:\*\*)?$", raw_para):
                in_notice_block = True
                last_notice_num = 0
                if is_standard:
                    blocks.append(
                        '#block(above: 8pt, below: 8pt, sticky: true)[#text(font: f-std-head, size: 11pt, weight: "regular", fill: rgb("#000000"))[注意事项：]]'
                    )
                else:
                    blocks.append(
                        '#block(above: 6pt, below: 5pt, sticky: true)[#text(size: 10.4pt, weight: "bold", fill: c-primary)[注意事项：]]'
                    )
            elif (
                question_count_in_section == 0
                and not in_answer_key_section
                and len(raw_para) <= 64
                and re.search(r"(?:判断下列说法|只有一个正确选项|每题.*正确选项|全部选对|部分选对|简要作答|按要求计算)", raw_para)
            ):
                hint_color = "#333333" if is_standard else "#64748b"
                clean_hint = raw_para.strip("*").strip()
                blocks.append(
                    f'#block(above: -3pt, below: 8pt)[#text(size: 9.4pt, fill: rgb("{hint_color}"))[{_convert_inline_markdown_to_typst(clean_hint)}]]'
                )
            else:
                blocks.append(_format_solution_line_typst(raw_para, is_standard=is_standard) + "\n")

    _finish_writing_question()

    if not has_h1:
        blocks.insert(2, f"#exam-h1[{safe_title}]")

    return "\n\n".join(blocks)


def _strip_math_delimiters_plain(markdown: str) -> str:
    """Last-resort fallback: preserve readable math as plain text if a broken LaTeX macro fails Typst."""
    cleaned = re.sub(r"\$\$([\s\S]+?)\$\$", lambda m: f"\n{m.group(1).strip()}\n", markdown)
    return re.sub(r"\$([^$\n]+)\$", lambda m: f" {m.group(1).strip()} ", cleaned)


def compile_exam_paper_pdf_with_meta(
    title: str,
    content_markdown: str,
    *,
    exam_style: str = "training",
    answer_mode: str = "blank_plus_key",
    mode: PdfExportMode = "auto",
    smart_whitespace: ExamSmartWhitespace = "standard",
    cache_key: PdfCacheKey | None = None,
) -> tuple[bytes, PdfFallbackStage]:
    """Compile an exam paper to publication-grade A4 PDF bytes, returning (bytes, fallback_stage)."""
    if cache_key is not None:
        with _PDF_CACHE_LOCK:
            cached = _PDF_CACHE.get(cache_key)
            if cached is not None:
                _PDF_CACHE.move_to_end(cache_key)
                return cached

    def _store(pdf_bytes: bytes, stage: PdfFallbackStage) -> tuple[bytes, PdfFallbackStage]:
        if cache_key is not None:
            with _PDF_CACHE_LOCK:
                _PDF_CACHE[cache_key] = (pdf_bytes, stage)
                _PDF_CACHE.move_to_end(cache_key)
                while len(_PDF_CACHE) > _MAX_PDF_CACHE_ENTRIES:
                    _PDF_CACHE.popitem(last=False)
        return pdf_bytes, stage

    # Pass 1: Full Markdown + tex2typst LaTeX math + embedded vector SVG diagrams
    src = build_exam_typst_source(
        title,
        content_markdown,
        exam_style=exam_style,
        answer_mode=answer_mode,
        mode=mode,
        smart_whitespace=smart_whitespace,
        include_svgs=True,
        question_marks=True,
    )
    try:
        return _store(bytes(typst.compile(src.encode("utf-8"))), "none")
    except Exception:
        pass

    # Pass 2: Retry without SVG blocks
    src_no_svg = build_exam_typst_source(
        title,
        content_markdown,
        exam_style=exam_style,
        answer_mode=answer_mode,
        mode=mode,
        smart_whitespace=smart_whitespace,
        include_svgs=False,
        question_marks=True,
    )
    try:
        return _store(bytes(typst.compile(src_no_svg.encode("utf-8"))), "no-svg")
    except Exception:
        pass

    # Pass 3: Safe text-math fallback guaranteeing 100% PDF delivery across all models
    src_safe = build_exam_typst_source(
        title,
        _strip_math_delimiters_plain(content_markdown),
        exam_style=exam_style,
        answer_mode=answer_mode,
        mode=mode,
        smart_whitespace=smart_whitespace,
        include_svgs=False,
        question_marks=True,
    )
    return _store(bytes(typst.compile(src_safe.encode("utf-8"))), "plain-math")


def compile_exam_paper_pdf(
    title: str,
    content_markdown: str,
    *,
    exam_style: str = "training",
    answer_mode: str = "blank_plus_key",
    mode: PdfExportMode = "auto",
    smart_whitespace: ExamSmartWhitespace = "standard",
) -> bytes:
    """Compile an exam paper to publication-grade A4 PDF bytes with multi-tier safety fallback."""
    pdf_bytes, _ = compile_exam_paper_pdf_with_meta(
        title,
        content_markdown,
        exam_style=exam_style,
        answer_mode=answer_mode,
        mode=mode,
        smart_whitespace=smart_whitespace,
    )
    return pdf_bytes
