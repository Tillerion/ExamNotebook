"""V2-6a Deterministic local bundler, security sanitizer, and text extractor for Forge Interactive HTML."""

from __future__ import annotations

import base64
from dataclasses import dataclass
from functools import lru_cache
from html.parser import HTMLParser
from pathlib import Path
import re
from typing import Literal

from ..content_security import document_policy_bootstrap
from .html_code_highlight import apply_html_code_highlighting

REPO_ROOT = Path(__file__).resolve().parents[3]
FRONTEND_NODE_MODULES = REPO_ROOT / "frontend" / "node_modules"

STRICT_PREVIEW_CSP = (
    "default-src 'none'; "
    "script-src 'unsafe-inline'; "
    "style-src 'unsafe-inline'; "
    "img-src data: blob:; "
    "font-src data:; "
    "connect-src 'none'; "
    "form-action 'none'; "
    "base-uri 'none';"
)

_FENCE_HTML_RE = re.compile(r"```(?:html|htm)?\s*\n([\s\S]*?)```", re.IGNORECASE)
_EXT_SCRIPT_RE = re.compile(
    r"<script\b[^>]*\bsrc\s*=\s*(?:\"[^\"]*\"|'[^']*'|[^\s>]+)[^>]*>[\s\S]*?</script\s*>",
    re.IGNORECASE,
)
_EXT_LINK_RE = re.compile(
    r"<link\b[^>]*\bhref\s*=\s*(?:\"https?:[^\"]*\"|'https?:[^']*'|\"//[^\"]*\"|'//[^']*')[^>]*/?>",
    re.IGNORECASE,
)
_BASE_TAG_RE = re.compile(r"<base\b[^>]*/?>", re.IGNORECASE)
_IFRAME_TAG_RE = re.compile(r"<iframe\b[\s\S]*?(?:</iframe\s*>|/>)", re.IGNORECASE)
_CSS_IMPORT_URL_RE = re.compile(r"@import\s+(?:url\()?['\"]?(?:https?:|//)[^;'\")]*['\"]?\)?\s*;?", re.IGNORECASE)
_EXT_IMG_SRC_RE = re.compile(
    r"(<img\b[^>]*?)\bsrc\s*=\s*(?:\"https?:[^\"]*\"|'https?:[^']*'|\"//[^\"]*\"|'//[^']*')",
    re.IGNORECASE,
)

_UI_PLACEHOLDER_RE = re.compile(r"<!--\s*forge:ui\s*-->", re.IGNORECASE)
_UI_USAGE_RE = re.compile(r"<!--\s*forge:ui\s*-->|\bclass\s*=\s*['\"][^'\"]*\blab-", re.IGNORECASE)
_KATEX_PLACEHOLDER_RE = re.compile(r"<!--\s*forge:katex\s*-->", re.IGNORECASE)
_ECHARTS_PLACEHOLDER_RE = re.compile(r"<!--\s*forge:echarts\s*-->", re.IGNORECASE)
_KATEX_USAGE_RE = re.compile(
    r"<!--\s*forge:katex\s*-->|renderMathInElement|katex\.render|\$\$[\s\S]+?\$\$|\\(?:frac|dfrac|sum|int|sqrt|alpha|beta|sigma|theta|partial|mathbb|begin\{)",
    re.IGNORECASE,
)
_ECHARTS_USAGE_RE = re.compile(
    r"<!--\s*forge:echarts\s*-->|\becharts\.init\b|\bwindow\.echarts\b",
    re.IGNORECASE,
)
_FONT_FACE_URL_RE = re.compile(r"url\((['\"]?)fonts/([^)'\"]+)\1\)")
_DISPLAY_MATH_BLOCK_RE = re.compile(r"\$\$([\s\S]{1,1200}?)\$\$")
_LAB_UI_CSS_PATH = Path(__file__).resolve().parent / "skills" / "interactive_html" / "assets" / "lab_ui.css"
_WIN_SAFE_MONO_FALLBACK = '"Cascadia Mono", "Cascadia Code", Consolas, "Microsoft YaHei", monospace'
_WIN_SAFE_SANS_FALLBACK = '"Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif'
_CSS_MONO_FONT_RE = re.compile(
    r"(font-family\s*:\s*)([^;{}]*?)((?<![\w-])monospace(?![\w-]))",
    re.IGNORECASE,
)
_CSS_SANS_FONT_RE = re.compile(
    r"(font-family\s*:\s*)([^;{}]*?)((?<![\w-])sans-serif(?![\w-]))",
    re.IGNORECASE,
)
_INLINE_MONO_FONT_RE = re.compile(
    r"(font-family\s*:\s*)([^;}\"']*?)((?<![\w-])monospace(?![\w-]))",
    re.IGNORECASE,
)
_INLINE_SANS_FONT_RE = re.compile(
    r"(font-family\s*:\s*)([^;}\"']*?)((?<![\w-])sans-serif(?![\w-]))",
    re.IGNORECASE,
)
_SVG_MONO_ATTR_RE = re.compile(
    r"""(font-family\s*=\s*["'])([^"']*?(?<![\w-])monospace(?![\w-]))(["'])""",
    re.IGNORECASE,
)
_OVERFLOW_GUARD_STYLE = (
    '<style data-forge-guard="1">'
    "html,body{max-width:100%;overflow-x:clip;}"
    "img,svg,canvas{max-width:100%;}"
    "fieldset{min-width:0;}"
    "fieldset>legend{float:left;width:100%;padding:0;margin:0 0 10px 0;line-height:1.45;}"
    "fieldset>legend+*{clear:both;}"
    "fieldset::after{content:'';display:table;clear:both;}"
    f":where(code,pre,kbd,samp,tt){{font-family:\"Cascadia Mono\",\"Cascadia Code\",Consolas,\"SFMono-Regular\",Menlo,Monaco,\"PingFang SC\",\"Microsoft YaHei\",monospace;}}"
    "</style>"
)


@dataclass(frozen=True)
class BundledHtmlResult:
    source_html: str
    bundled_html: str
    libs_inlined: list[str]
    security_warnings: list[str]


def extract_html_document(raw_text: str) -> str:
    """Extract a clean single HTML5 document from raw LLM output."""
    text = str(raw_text or "").strip()
    if not text:
        return ""
    fence_match = _FENCE_HTML_RE.search(text)
    if fence_match:
        candidate = fence_match.group(1).strip()
        if candidate:
            text = candidate

    lower = text.lower()
    doctype_idx = lower.find("<!doctype html")
    html_idx = lower.find("<html")
    if doctype_idx != -1:
        text = text[doctype_idx:]
    elif html_idx != -1:
        text = "<!DOCTYPE html>\n" + text[html_idx:]
    else:
        text = (
            "<!DOCTYPE html>\n"
            '<html lang="zh-CN">\n<head><meta charset="UTF-8">'
            '<meta name="viewport" content="width=device-width, initial-scale=1.0">'
            "<title>交互式学习网页</title></head>\n<body>\n"
            f"{text}\n</body>\n</html>"
        )

    end_idx = text.lower().rfind("</html>")
    if end_idx != -1:
        text = text[: end_idx + len("</html>")]
    else:
        open_scripts = len(re.findall(r"<script\b", text, flags=re.IGNORECASE))
        close_scripts = len(re.findall(r"</script\s*>", text, flags=re.IGNORECASE))
        if open_scripts > close_scripts:
            text += "\n</script>"
        if "</body>" not in text.lower():
            text += "\n</body>"
        text += "\n</html>"
    return text.strip()


def sanitize_source_html(html: str) -> tuple[str, list[str]]:
    """Deterministically strip external network tags, <base>, and nested <iframe>."""
    warnings: list[str] = []
    cleaned = html

    cleaned, n_script = _EXT_SCRIPT_RE.subn("", cleaned)
    if n_script:
        warnings.append(f"已拦截并移除 {n_script} 处外链 <script src>")

    cleaned, n_link = _EXT_LINK_RE.subn("", cleaned)
    if n_link:
        warnings.append(f"已拦截并移除 {n_link} 处外链 <link href>")

    cleaned, n_base = _BASE_TAG_RE.subn("", cleaned)
    if n_base:
        warnings.append("已移除不安全的 <base> 标签")

    cleaned, n_iframe = _IFRAME_TAG_RE.subn("", cleaned)
    if n_iframe:
        warnings.append(f"已移除 {n_iframe} 处嵌套 <iframe> 标签")

    cleaned, n_import = _CSS_IMPORT_URL_RE.subn("", cleaned)
    if n_import:
        warnings.append(f"已移除 {n_import} 处外部 CSS @import")

    cleaned, n_img = _EXT_IMG_SRC_RE.subn(r'\1data-blocked-ext-src="1"', cleaned)
    if n_img:
        warnings.append(f"已阻断 {n_img} 处外链图片加载")

    return cleaned, warnings


def heal_source_html(html: str) -> str:
    """Deterministic zero-LLM auto-healer for common HTML/LaTeX pitfalls (runs in <5ms)."""
    def _fix_display_math(m: re.Match[str]) -> str:
        inner = m.group(1)
        # Skip if it contains actual HTML closing tags
        if "</" in inner:
            return m.group(0)
        # Replace raw inequality `<` / `>` inside $$...$$ with KaTeX-safe `\lt` / `\gt`
        healed = re.sub(r"(?<![ \t])[ \t]*(?<![\\<])<(?!=|/|!--)[ \t]*", r" \\lt ", inner)
        healed = re.sub(r"(?<![ \t])[ \t]*(?<![\\>-])>(?!=)[ \t]*", r" \\gt ", healed)
        return f"$${healed}$$"

    def _fix_mono_font(m: re.Match[str]) -> str:
        prefix, body, _ = m.group(1), m.group(2), m.group(3)
        low = body.lower()
        if any(f in low for f in ("consolas", "cascadia", "courier new")):
            return m.group(0)
        return f"{prefix}{body}{_WIN_SAFE_MONO_FALLBACK}"

    def _fix_sans_font(m: re.Match[str]) -> str:
        prefix, body, _ = m.group(1), m.group(2), m.group(3)
        low = body.lower()
        if any(f in low for f in ("segoe ui", "microsoft yahei", "pingfang sc", "var(--font-")):
            return m.group(0)
        return f"{prefix}{body}{_WIN_SAFE_SANS_FALLBACK}"

    def _fix_svg_mono_attr(m: re.Match[str]) -> str:
        open_q, val, close_q = m.group(1), m.group(2), m.group(3)
        low = val.lower()
        if any(f in low for f in ("consolas", "cascadia", "courier new")):
            return m.group(0)
        patched = re.sub(r"(?<![\w-])monospace(?![\w-])", _WIN_SAFE_MONO_FALLBACK, val, count=1, flags=re.IGNORECASE)
        return f"{open_q}{patched}{close_q}"

    # Heal math outside <script>/<style>, and heal Windows NSimSun monospace/sans fallback inside <style> and HTML
    parts = re.split(r"(<script\b[\s\S]*?</script\s*>|<style\b[\s\S]*?</style\s*>)", html, flags=re.IGNORECASE)
    for idx, part in enumerate(parts):
        if idx % 2 == 0:
            if "$$" in part:
                part = _DISPLAY_MATH_BLOCK_RE.sub(_fix_display_math, part)
            if "font-family" in part.lower():
                part = _INLINE_MONO_FONT_RE.sub(_fix_mono_font, part)
                part = _INLINE_SANS_FONT_RE.sub(_fix_sans_font, part)
                part = _SVG_MONO_ATTR_RE.sub(_fix_svg_mono_attr, part)
            parts[idx] = part
        elif part[:6].lower() == "<style" and "data-forge-lib=" not in part[:80].lower():
            if "font-family" in part.lower():
                part = _CSS_MONO_FONT_RE.sub(_fix_mono_font, part)
                part = _CSS_SANS_FONT_RE.sub(_fix_sans_font, part)
            parts[idx] = part
        elif part[:7].lower() == "<script" and "data-forge-lib=" not in part[:80].lower():
            # Also heal dynamically created SVG/HTML monospace strings inside page scripts
            if "font-family" in part.lower() and "monospace" in part.lower():
                part = _SVG_MONO_ATTR_RE.sub(_fix_svg_mono_attr, part)
            parts[idx] = part
    return "".join(parts)


def detect_required_libs(html: str) -> list[str]:
    """Detect which approved offline local libraries are required by source_html."""
    libs: list[str] = []
    if _UI_USAGE_RE.search(html):
        libs.append("lab_ui")
    if _KATEX_USAGE_RE.search(html):
        libs.append("katex")
    if _ECHARTS_USAGE_RE.search(html):
        libs.append("echarts")
    return libs


@lru_cache(maxsize=1)
def _load_lab_ui_inline_snippet() -> str:
    if not _LAB_UI_CSS_PATH.exists():
        return ""
    css = _LAB_UI_CSS_PATH.read_text(encoding="utf-8").strip()
    if not css:
        return ""
    return f'<style data-forge-lib="lab_ui">\n{css}\n</style>'


@lru_cache(maxsize=1)
def _load_katex_inline_snippet() -> str:
    katex_dir = FRONTEND_NODE_MODULES / "katex" / "dist"
    css_path = katex_dir / "katex.min.css"
    js_path = katex_dir / "katex.min.js"
    auto_path = katex_dir / "contrib" / "auto-render.min.js"
    fonts_dir = katex_dir / "fonts"
    if not (css_path.exists() and js_path.exists()):
        return ""

    raw_css = css_path.read_text(encoding="utf-8")

    # Inline only .woff2 fonts as base64 data URIs and strip redundant .woff/.ttf URLs to keep output lean.
    def _replace_font(match: re.Match[str]) -> str:
        fname = match.group(2)
        if not fname.lower().endswith(".woff2"):
            return "url(data:application/octet-stream;base64,)"
        fpath = fonts_dir / fname
        if not fpath.exists():
            return "url(data:application/octet-stream;base64,)"
        b64 = base64.b64encode(fpath.read_bytes()).decode("ascii")
        return f"url(data:font/woff2;base64,{b64})"

    inlined_css = _FONT_FACE_URL_RE.sub(_replace_font, raw_css)
    # Remove empty fallback url() entries so browsers only parse the woff2 data URI cleanly
    inlined_css = re.sub(
        r",url\(data:application/octet-stream;base64,\)\s*format\(['\"](?:woff|truetype)['\"]\)",
        "",
        inlined_css,
    )
    katex_js = js_path.read_text(encoding="utf-8")
    auto_js = auto_path.read_text(encoding="utf-8") if auto_path.exists() else ""

    auto_hook = (
        "document.addEventListener('DOMContentLoaded',function(){"
        "try{if(window.renderMathInElement&&!document.querySelector('.katex')){"
        "window.renderMathInElement(document.body,{"
        "delimiters:[{left:'$$',right:'$$',display:true},{left:'$',right:'$',display:false},"
        "{left:'\\\\(',right:'\\\\)',display:false},{left:'\\\\[',right:'\\\\]',display:true}],"
        "throwOnError:false});}}catch(e){}});"
    )
    return (
        f"<style data-forge-lib=\"katex\">{inlined_css}</style>\n"
        f"<script data-forge-lib=\"katex\">{katex_js}\n{auto_js}\n{auto_hook}</script>"
    )


@lru_cache(maxsize=1)
def _load_echarts_inline_snippet() -> str:
    js_path = FRONTEND_NODE_MODULES / "echarts" / "dist" / "echarts.min.js"
    if not js_path.exists():
        js_path = FRONTEND_NODE_MODULES / "echarts" / "dist" / "echarts.simple.min.js"
    if not js_path.exists():
        return ""
    echarts_js = js_path.read_text(encoding="utf-8")
    return f"<script data-forge-lib=\"echarts\">{echarts_js}</script>"


# Touch events inside an opaque-origin frame never reach the host reader.
# Keep the gesture inside the preview, without a parent command or DOM access.
_PREVIEW_PINCH = """
document.addEventListener('DOMContentLoaded',function(){
  const body=document.body, root=document.documentElement;
  root.style.touchAction='pan-x pan-y';
  let z=1, drag=null, frame=0;
  function pair(t){
    const a=t[0], b=t[1];
    return {x:(a.clientX+b.clientX)/2,y:(a.clientY+b.clientY)/2,
      d:Math.max(1,Math.hypot(a.clientX-b.clientX,a.clientY-b.clientY))};
  }
  function end(){
    if(!drag)return;
    cancelAnimationFrame(frame);frame=0;
    const {u,v,x,y,next}=drag;
    drag=null;z=next;
    body.style.transform=z===1?'':'scale('+z+')';
    root.style.overflowX=z===1?'':'auto';
    const r=body.getBoundingClientRect();
    window.scrollBy(r.left+u*z-x,r.top+v*z-y);
  }
  document.addEventListener('touchstart',e=>{
    if(e.touches.length!==2){end();return;}
    e.preventDefault();
    const p=pair(e.touches), r=body.getBoundingClientRect();
    body.style.transformOrigin='0 0';
    drag={...p,p,u:(p.x-r.left)/z,v:(p.y-r.top)/z,next:z};
  },{passive:false,capture:true});
  document.addEventListener('touchmove',e=>{
    if(!drag||e.touches.length!==2)return;
    e.preventDefault();
    const {x,y,d}=pair(e.touches);
    Object.assign(drag,{x,y,next:Math.min(4,Math.max(1,z*d/drag.d))});
    if(!frame)frame=requestAnimationFrame(()=>{
      frame=0;
      const {x,y,u,v,p,next}=drag;
      body.style.transform='translate('+(x-p.x+u*(z-next))+'px,'+(y-p.y+v*(z-next))+'px) scale('+next+')';
    });
  },{passive:false,capture:true});
  for(const name of ['touchend','touchcancel'])document.addEventListener(name,end,true);
  document.addEventListener('dblclick',e=>{
    if(z===1||e.target.closest('button,input,a,select,textarea'))return;
    const r=body.getBoundingClientRect(), x=e.clientX,y=e.clientY;
    drag={x,y,next:1,u:(x-r.left)/z,v:(y-r.top)/z};end();
  });
});
"""


def _build_preview_bridge(initial_theme: Literal["light", "dark"]) -> str:
    safe_theme = "dark" if initial_theme == "dark" else "light"
    return (
        "<script data-forge-bridge=\"1\">"
        "(function(){"
        f"{_PREVIEW_PINCH}"
        f"try{{document.documentElement.setAttribute('data-theme','{safe_theme}');}}catch(e){{}}"
        "window.addEventListener('message',function(ev){"
        "if(!ev||!ev.data||typeof ev.data!=='object')return;"
        "if(ev.data.type==='forge-theme'){"
        "var t=ev.data.theme==='dark'?'dark':'light';"
        "try{document.documentElement.setAttribute('data-theme',t);}catch(e){}"
        "}"
        "});"
        "window.addEventListener('error',function(ev){"
        "try{window.parent.postMessage({type:'forge-html-error',message:String((ev&&ev.message)||'Script error')},'*');}catch(e){}"
        "});"
        "window.addEventListener('unhandledrejection',function(ev){"
        "try{window.parent.postMessage({type:'forge-html-error',message:String((ev&&ev.reason)||'Unhandled rejection')},'*');}catch(e){}"
        "});"
        "})();"
        "</script>"
    )


def _inject_into_head_start(html: str, snippet: str) -> str:
    m = re.search(r"<head\b[^>]*>", html, flags=re.IGNORECASE)
    if m:
        return html[: m.end()] + "\n" + snippet + "\n" + html[m.end() :]
    m_html = re.search(r"<html\b[^>]*>", html, flags=re.IGNORECASE)
    if m_html:
        return html[: m_html.end()] + "\n<head>\n" + snippet + "\n</head>\n" + html[m_html.end() :]
    return f"<head>\n{snippet}\n</head>\n{html}"


def _inject_before_head_end(html: str, snippet: str) -> str:
    m = re.search(r"</head\s*>", html, flags=re.IGNORECASE)
    if m:
        return html[: m.start()] + "\n" + snippet + "\n" + html[m.start() :]
    return _inject_into_head_start(html, snippet)


def _apply_html_visual_style(html: str, visual_style: str | None) -> str:
    style = (visual_style or "").strip().lower()
    if style not in ("lab", "editorial", "studio"):
        return html
    m = re.search(r"<html\b([^>]*)>", html, flags=re.IGNORECASE)
    if not m:
        return html
    attrs = m.group(1)
    if re.search(r"\bdata-style\s*=", attrs, flags=re.IGNORECASE):
        new_attrs = re.sub(
            r'\bdata-style\s*=\s*(?:"[^"]*"|\'[^\']*\'|[^\s>]+)',
            f'data-style="{style}"',
            attrs,
            count=1,
            flags=re.IGNORECASE,
        )
    else:
        new_attrs = f'{attrs} data-style="{style}"'
    return html[: m.start()] + f"<html{new_attrs}>" + html[m.end() :]


def bundle_interactive_html(
    source_html: str,
    *,
    mode: Literal["preview", "export"] = "preview",
    initial_theme: Literal["light", "dark"] = "light",
    visual_style: str | None = None,
    default_code_lang: str | None = None,
) -> BundledHtmlResult:
    """Deterministically sanitize, auto-heal, and bundle local offline libraries into preview or export HTML."""
    clean_source, warnings = sanitize_source_html(extract_html_document(source_html))
    clean_source = heal_source_html(clean_source)
    libs = detect_required_libs(clean_source)
    bundled = _apply_html_visual_style(clean_source, visual_style)
    libs_inlined: list[str] = []

    if "lab_ui" in libs:
        ui_snippet = _load_lab_ui_inline_snippet()
        if ui_snippet:
            if _UI_PLACEHOLDER_RE.search(bundled):
                bundled = _UI_PLACEHOLDER_RE.sub(lambda _: ui_snippet, bundled, count=1)
            else:
                bundled = _inject_into_head_start(bundled, ui_snippet)
            libs_inlined.append("lab_ui")
    if "katex" in libs:
        snippet = _load_katex_inline_snippet()
        if snippet:
            if _KATEX_PLACEHOLDER_RE.search(bundled):
                bundled = _KATEX_PLACEHOLDER_RE.sub(lambda _: snippet, bundled, count=1)
            else:
                bundled = _inject_before_head_end(bundled, snippet)
            libs_inlined.append("katex")
    if "echarts" in libs:
        snippet = _load_echarts_inline_snippet()
        if snippet:
            if _ECHARTS_PLACEHOLDER_RE.search(bundled):
                bundled = _ECHARTS_PLACEHOLDER_RE.sub(lambda _: snippet, bundled, count=1)
            else:
                bundled = _inject_before_head_end(bundled, snippet)
            libs_inlined.append("echarts")

    # Strip any duplicate placeholders
    bundled = _UI_PLACEHOLDER_RE.sub("", bundled)
    bundled = _KATEX_PLACEHOLDER_RE.sub("", bundled)
    bundled = _ECHARTS_PLACEHOLDER_RE.sub("", bundled)

    # Zero-prompt-cost static + dynamic code syntax highlighting (respects course code language)
    bundled, code_hl_applied = apply_html_code_highlighting(
        bundled,
        default_code_lang=default_code_lang,
    )
    if code_hl_applied:
        libs_inlined.append("code_hl")

    # Inject deterministic overflow guard + strict CSP as first tag in <head>
    csp_meta = f'<meta http-equiv="Content-Security-Policy" content="{STRICT_PREVIEW_CSP}">'
    head_prefix = csp_meta + "\n" + _OVERFLOW_GUARD_STYLE
    if mode == "preview":
        head_prefix = (
            csp_meta + "\n" + document_policy_bootstrap(STRICT_PREVIEW_CSP) + "\n"
            + _build_preview_bridge(initial_theme) + "\n" + _OVERFLOW_GUARD_STYLE
        )
    bundled = _inject_into_head_start(bundled, head_prefix)

    return BundledHtmlResult(
        source_html=clean_source,
        bundled_html=bundled,
        libs_inlined=libs_inlined,
        security_warnings=warnings,
    )


class _ReadableTextExtractor(HTMLParser):
    _SKIP_TAGS = frozenset({"script", "style", "noscript", "template"})
    _HEADING_MAP = {"h1": "# ", "h2": "## ", "h3": "### ", "h4": "#### "}
    _BLOCK_TAGS = frozenset({"p", "div", "section", "article", "li", "tr", "blockquote", "figcaption", "dt", "dd"})

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._skip_depth = 0
        self._chunks: list[str] = []
        self._in_heading: str | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t in self._SKIP_TAGS:
            self._skip_depth += 1
            return
        if self._skip_depth > 0:
            return
        if t in self._HEADING_MAP:
            self._chunks.append("\n\n" + self._HEADING_MAP[t])
            self._in_heading = t
        elif t == "li":
            self._chunks.append("\n- ")
        elif t in self._BLOCK_TAGS:
            self._chunks.append("\n")
        elif t == "br":
            self._chunks.append("\n")

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in self._SKIP_TAGS and self._skip_depth > 0:
            self._skip_depth -= 1
            return
        if self._skip_depth > 0:
            return
        if t == self._in_heading:
            self._chunks.append("\n")
            self._in_heading = None

    def handle_data(self, data: str) -> None:
        if self._skip_depth > 0:
            return
        txt = re.sub(r"[ \t\r\f\v]+", " ", data)
        if txt.strip():
            self._chunks.append(txt)

    def get_markdown(self) -> str:
        raw = "".join(self._chunks)
        lines = [line.strip() for line in raw.splitlines()]
        compact: list[str] = []
        prev_blank = False
        for line in lines:
            if not line:
                if not prev_blank:
                    compact.append("")
                prev_blank = True
            else:
                compact.append(line)
                prev_blank = False
        return "\n".join(compact).strip()


def extract_searchable_markdown_from_html(
    source_html: str,
    *,
    title: str,
    prompt: str = "",
    revision: int = 1,
) -> str:
    """Extract safe, script-free educational text from Interactive HTML for RAG source indexing."""
    parser = _ReadableTextExtractor()
    try:
        parser.feed(source_html)
        parser.close()
    except Exception:
        pass
    body = parser.get_markdown()
    header = [f"# {title}（交互式网页 · v{revision}）"]
    if prompt.strip():
        header.append(f"> 生成主题：{prompt.strip()[:240]}")
    if body:
        header.append("")
        header.append(body[:45_000])
    return "\n".join(header).strip()
