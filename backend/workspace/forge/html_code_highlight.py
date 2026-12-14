"""Zero-prompt-cost deterministic syntax highlighter for Forge Interactive HTML bundles.

Highlights static <pre> / <code> blocks at bundle time (<10ms, zero external dependencies)
and optionally injects a tiny (~2.5KB) offline runtime hook for dynamically updated <pre>
elements in interactive coding labs.
"""

from __future__ import annotations

import html as html_lib
import json
import re

_SUPPORTED_LANG_ALIASES: dict[str, str] = {
    "py": "python",
    "python": "python",
    "js": "javascript",
    "jsx": "javascript",
    "javascript": "javascript",
    "ts": "javascript",
    "tsx": "javascript",
    "typescript": "javascript",
    "sql": "sql",
    "sqlite": "sql",
    "mysql": "sql",
    "postgres": "sql",
    "postgresql": "sql",
    "c": "c_like",
    "h": "c_like",
    "cpp": "c_like",
    "c++": "c_like",
    "cc": "c_like",
    "cxx": "c_like",
    "hpp": "c_like",
    "java": "c_like",
    "csharp": "c_like",
    "cs": "c_like",
    "go": "c_like",
    "golang": "c_like",
    "rust": "c_like",
    "rs": "c_like",
    "kotlin": "c_like",
    "swift": "c_like",
    "sh": "bash",
    "bash": "bash",
    "shell": "bash",
    "zsh": "bash",
    "powershell": "bash",
    "ps1": "bash",
    "json": "json",
    "jsonc": "json",
}

_KEYWORDS: dict[str, frozenset[str]] = {
    "python": frozenset({
        "False", "None", "True", "and", "as", "assert", "async", "await", "break",
        "class", "continue", "def", "del", "elif", "else", "except", "finally",
        "for", "from", "global", "if", "import", "in", "is", "lambda", "nonlocal",
        "not", "or", "pass", "raise", "return", "try", "while", "with", "yield",
    }),
    "javascript": frozenset({
        "async", "await", "break", "case", "catch", "class", "const", "continue",
        "default", "delete", "do", "else", "export", "extends", "false", "finally",
        "for", "from", "function", "if", "import", "in", "instanceof", "interface",
        "let", "new", "null", "of", "return", "static", "super", "switch", "this",
        "throw", "true", "try", "type", "typeof", "undefined", "var", "void", "while",
    }),
    "sql": frozenset({
        "SELECT", "FROM", "WHERE", "JOIN", "INNER", "LEFT", "RIGHT", "FULL", "OUTER",
        "ON", "GROUP", "BY", "HAVING", "ORDER", "ASC", "DESC", "LIMIT", "OFFSET",
        "INSERT", "INTO", "VALUES", "UPDATE", "SET", "DELETE", "CREATE", "ALTER",
        "DROP", "TABLE", "VIEW", "INDEX", "PRIMARY", "KEY", "FOREIGN", "REFERENCES",
        "AS", "AND", "OR", "NOT", "IN", "IS", "NULL", "LIKE", "BETWEEN", "CASE",
        "WHEN", "THEN", "ELSE", "END", "DISTINCT", "UNION", "ALL", "EXISTS", "WITH",
    }),
    "c_like": frozenset({
        "auto", "bool", "boolean", "break", "case", "catch", "char", "class", "const",
        "continue", "default", "delete", "do", "double", "else", "enum", "extends",
        "false", "final", "float", "fn", "for", "func", "if", "impl", "import",
        "include", "int", "interface", "let", "long", "mut", "namespace", "new",
        "null", "nullptr", "override", "package", "private", "protected", "pub",
        "public", "return", "short", "signed", "sizeof", "static", "string", "struct",
        "switch", "template", "this", "throw", "true", "try", "typedef", "typename",
        "unsigned", "use", "using", "var", "virtual", "void", "while",
    }),
    "bash": frozenset({
        "if", "then", "else", "elif", "fi", "for", "in", "do", "done", "while",
        "case", "esac", "function", "return", "export", "local", "echo", "printf",
        "cd", "pwd", "ls", "grep", "sed", "awk", "cat", "chmod", "mkdir", "rm", "cp",
        "mv", "git", "python", "pip", "npm", "curl",
    }),
    "json": frozenset({"true", "false", "null"}),
}

_BUILTINS: dict[str, frozenset[str]] = {
    "python": frozenset({
        "abs", "all", "any", "bool", "dict", "enumerate", "filter", "float", "int",
        "isinstance", "len", "list", "map", "max", "min", "open", "print", "range",
        "repr", "reversed", "round", "set", "slice", "sorted", "str", "sum", "tuple",
        "type", "zip", "pd", "np", "plt", "df", "copy", "deepcopy",
    }),
    "sql": frozenset({"COUNT", "SUM", "AVG", "MIN", "MAX", "COALESCE", "CAST", "ROUND"}),
}

_CODE_HIGHLIGHT_STYLE = (
    '<style data-forge-lib="code-hl">'
    ":root{"
    "--fhl-kw:#7c3aed;--fhl-str:#0f766e;--fhl-num:#c2410c;--fhl-fn:#1d4ed8;"
    "--fhl-cm:#64748b;--fhl-bi:#0369a1;--fhl-op:#475569;"
    "}"
    '[data-theme="dark"],[data-style="studio"]{'
    "--fhl-kw:#c084fc;--fhl-str:#34d399;--fhl-num:#fb923c;--fhl-fn:#60a5fa;"
    "--fhl-cm:#94a3b8;--fhl-bi:#38bdf8;--fhl-op:#cbd5e1;"
    "}"
    ".fhl-kw{color:var(--fhl-kw);font-weight:600;}"
    ".fhl-str{color:var(--fhl-str);}"
    ".fhl-num{color:var(--fhl-num);}"
    ".fhl-fn{color:var(--fhl-fn);}"
    ".fhl-cm{color:var(--fhl-cm);font-style:italic;}"
    ".fhl-bi{color:var(--fhl-bi);}"
    ".fhl-op{color:var(--fhl-op);}"
    "</style>"
)

_TOKEN_RE = re.compile(
    r"(?P<cm_hash>#[^\n]*)"
    r"|(?P<cm_slash>//[^\n]*|/\*[\s\S]*?\*/)"
    r"|(?P<cm_sql>--[^\n]*)"
    r"|(?P<str_tri>\"\"\"[\s\S]*?\"\"\"|'''[\s\S]*?''')"
    r"|(?P<str>(?:[fFrRbBuU]{1,2})?(?:\"(?:\\.|[^\"\\\n])*\"|'(?:\\.|[^'\\\n])*'))"
    r"|(?P<num>\b0[xXoObB][0-9a-fA-F_]+\b|\b\d+(?:\.\d+)?(?:[eE][+-]?\d+)?\b)"
    r"|(?P<ident>\b[A-Za-z_][A-Za-z0-9_]*\b)"
)

_LANG_ATTR_RE = re.compile(
    r"""(?:class\s*=\s*["'][^"']*\b(?:language-|lang-)([A-Za-z0-9_+#-]+)|data-lang\s*=\s*["']([A-Za-z0-9_+#-]+)["'])""",
    re.IGNORECASE,
)

_PRE_CODE_RE = re.compile(
    r"(<pre\b[^>]*>\s*<code\b[^>]*>)([\s\S]*?)(</code\s*>\s*</pre\s*>)",
    re.IGNORECASE,
)
_PRE_BARE_RE = re.compile(
    r"(<pre\b[^>]*>)([\s\S]*?)(</pre\s*>)",
    re.IGNORECASE,
)
_INLINE_CODE_RE = re.compile(
    r"(<code\b[^>]*>)([^<>]{2,180})(</code\s*>)",
    re.IGNORECASE,
)


def normalize_highlight_lang(raw: str | None) -> str | None:
    if not raw:
        return None
    cleaned = raw.strip().lower()
    return _SUPPORTED_LANG_ALIASES.get(cleaned)


def _infer_block_lang_from_snippet(code: str) -> str | None:
    sample = code.strip()
    if not sample:
        return None
    if re.search(r"(?:^|\n)\s*(?:def |import |from \w+ import |elif |lambda |print\(|df\.|pd\.)", sample):
        return "python"
    if re.search(r"\b(?:SELECT|INSERT INTO|CREATE TABLE|UPDATE\s+\w+\s+SET)\b", sample, re.IGNORECASE):
        return "sql"
    if re.search(r"(?:^|\n)\s*(?:function |const |let |export |=>\s*\{)", sample):
        return "javascript"
    if re.search(r"(?:^|\n)\s*(?:#include\s*<|int\s+main\s*\(|public\s+static\s+void\s+main)", sample):
        return "c_like"
    return None


def highlight_code_to_spans(code: str, lang_family: str) -> str:
    """Convert plain code text to safe HTML span tokens (never injects raw HTML)."""
    keywords = _KEYWORDS.get(lang_family, frozenset())
    builtins = _BUILTINS.get(lang_family, frozenset())
    out: list[str] = []
    pos = 0
    length = len(code)

    for m in _TOKEN_RE.finditer(code):
        start, end = m.span()
        if start > pos:
            out.append(html_lib.escape(code[pos:start]))
        val = m.group(0)
        kind = m.lastgroup
        cls: str | None = None

        if kind == "cm_hash":
            if lang_family in ("python", "bash"):
                cls = "fhl-cm"
        elif kind == "cm_slash":
            if lang_family in ("javascript", "c_like"):
                cls = "fhl-cm"
        elif kind == "cm_sql":
            if lang_family == "sql":
                cls = "fhl-cm"
        elif kind in ("str_tri", "str"):
            cls = "fhl-str"
        elif kind == "num":
            cls = "fhl-num"
        elif kind == "ident":
            if lang_family == "sql" and val.upper() in keywords:
                cls = "fhl-kw"
            elif lang_family == "sql" and val.upper() in builtins:
                cls = "fhl-bi"
            elif val in keywords:
                cls = "fhl-kw"
            elif end < length and code[end] == "(" and lang_family in ("python", "javascript", "c_like"):
                cls = "fhl-bi" if val in builtins else "fhl-fn"
            elif val in builtins:
                cls = "fhl-bi"

        escaped = html_lib.escape(val)
        if cls:
            out.append(f'<span class="{cls}">{escaped}</span>')
        else:
            out.append(escaped)
        pos = end

    if pos < length:
        out.append(html_lib.escape(code[pos:]))
    return "".join(out)


def _extract_tag_lang(open_tags: str) -> str | None:
    m = _LANG_ATTR_RE.search(open_tags)
    if not m:
        return None
    raw = m.group(1) or m.group(2)
    return normalize_highlight_lang(raw)


def _build_dynamic_runtime_hook(default_family: str) -> str:
    kw_list = sorted(_KEYWORDS.get(default_family, frozenset()))
    bi_list = sorted(_BUILTINS.get(default_family, frozenset()))
    cfg_json = json.dumps(
        {
            "fam": default_family,
            "kw": kw_list,
            "bi": bi_list,
        },
        ensure_ascii=False,
    )
    return (
        '<script data-forge-lib="code-hl">'
        "(function(){"
        f"var C={cfg_json};"
        "var KW=new Set(C.kw),BI=new Set(C.bi),FAM=C.fam;"
        "var RE=/(#[^\\n]*|\\/\\/[^\\n]*|--[^\\n]*|(?:[fFrRbBuU]{1,2})?(?:\"(?:\\\\.|[^\"\\\\\\n])*\"|'(?:\\\\.|[^'\\\\\\n])*')|\\b\\d+(?:\\.\\d+)?\\b|\\b[A-Za-z_][A-Za-z0-9_]*\\b)/g;"
        "function esc(s){return s.replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;');}"
        "function hl(src){"
        "var out='',pos=0,m;RE.lastIndex=0;"
        "while((m=RE.exec(src))!==null){"
        "var i=m.index,v=m[0],c='';"
        "if(i>pos)out+=esc(src.slice(pos,i));"
        "if((v[0]==='#'&&(FAM==='python'||FAM==='bash'))||(v.slice(0,2)==='//'&&(FAM==='javascript'||FAM==='c_like'))||(v.slice(0,2)==='--'&&FAM==='sql'))c='fhl-cm';"
        "else if(v[0]==='\"'||v[0]===\"'\"||(/^[fFrRbBuU]{1,2}[\"']/.test(v)))c='fhl-str';"
        "else if(/^\\d/.test(v))c='fhl-num';"
        "else if(FAM==='sql'&&KW.has(v.toUpperCase()))c='fhl-kw';"
        "else if(FAM==='sql'&&BI.has(v.toUpperCase()))c='fhl-bi';"
        "else if(KW.has(v))c='fhl-kw';"
        "else if(src[i+v.length]==='('&&(FAM==='python'||FAM==='javascript'||FAM==='c_like'))c=BI.has(v)?'fhl-bi':'fhl-fn';"
        "else if(BI.has(v))c='fhl-bi';"
        "out+=c?'<span class=\"'+c+'\">'+esc(v)+'</span>':esc(v);pos=i+v.length;}"
        "if(pos<src.length)out+=esc(src.slice(pos));return out;}"
        "function apply(el){"
        "if(!el||el.closest('.katex,.katex-display,svg'))return;"
        "var txt=el.textContent||'';if(!txt.trim()||txt.length>12000)return;"
        "if(el.dataset.fhlSrc===txt&&el.querySelector('.fhl-kw,.fhl-str,.fhl-fn,.fhl-num,.fhl-cm,.fhl-bi'))return;"
        "if(el.children.length>0&&!el.dataset.fhlSrc)return;"
        "el.dataset.fhlSrc=txt;el.innerHTML=hl(txt);}"
        "function scan(){document.querySelectorAll('pre > code, pre').forEach(function(el){"
        "if(el.tagName==='PRE'&&el.querySelector('code'))return;apply(el);});}"
        "if(document.readyState==='loading'){document.addEventListener('DOMContentLoaded',scan,{once:true});}else{scan();}"
        "if(typeof MutationObserver!=='undefined'){"
        "var mo=new MutationObserver(function(muts){"
        "for(var i=0;i<muts.length;i++){var t=muts[i].target;"
        "var host=t&&t.nodeType===1?t.closest('pre,code'):t&&t.parentElement?t.parentElement.closest('pre,code'):null;"
        "if(host&&(host.tagName==='PRE'||(host.parentElement&&host.parentElement.tagName==='PRE'))){apply(host);}}});"
        "var start=function(){if(document.body)mo.observe(document.body,{childList:true,characterData:true,subtree:true});};"
        "if(document.body)start();else document.addEventListener('DOMContentLoaded',start,{once:true});"
        "}})();</script>"
    )


def apply_html_code_highlighting(
    html: str,
    *,
    default_code_lang: str | None = None,
) -> tuple[str, bool]:
    """Deterministically syntax-highlight static and dynamic code in bundled Interactive HTML.

    Returns (updated_html, applied_any_highlighting).
    """
    if not html or ("<pre" not in html.lower() and "<code" not in html.lower()):
        return html, False

    default_family = normalize_highlight_lang(default_code_lang)
    detected_families: list[str] = []
    highlighted_any = False

    def _replace_pre_code(m: re.Match[str]) -> str:
        nonlocal highlighted_any
        open_tag, inner, close_tag = m.group(1), m.group(2), m.group(3)
        if "<" in inner and ">" in inner:
            return m.group(0)
        plain = html_lib.unescape(inner)
        if not plain.strip() or len(plain) > 20_000:
            return m.group(0)
        fam = _extract_tag_lang(open_tag) or default_family or _infer_block_lang_from_snippet(plain)
        if not fam:
            return m.group(0)
        detected_families.append(fam)
        highlighted_any = True
        return f"{open_tag}{highlight_code_to_spans(plain, fam)}{close_tag}"

    def _replace_pre_bare(m: re.Match[str]) -> str:
        nonlocal highlighted_any
        open_tag, inner, close_tag = m.group(1), m.group(2), m.group(3)
        if "<" in inner and ">" in inner:
            return m.group(0)
        plain = html_lib.unescape(inner)
        if not plain.strip() or len(plain) > 20_000:
            return m.group(0)
        fam = _extract_tag_lang(open_tag) or default_family or _infer_block_lang_from_snippet(plain)
        if not fam:
            return m.group(0)
        detected_families.append(fam)
        highlighted_any = True
        return f"{open_tag}{highlight_code_to_spans(plain, fam)}{close_tag}"

    def _replace_inline_code(m: re.Match[str]) -> str:
        nonlocal highlighted_any
        open_tag, inner, close_tag = m.group(1), m.group(2), m.group(3)
        fam = _extract_tag_lang(open_tag) or default_family
        if not fam:
            return m.group(0)
        plain = html_lib.unescape(inner)
        if not plain.strip() or not re.search(r"[A-Za-z0-9_()\[\].=:'\"]", plain):
            return m.group(0)
        rendered = highlight_code_to_spans(plain, fam)
        if "fhl-" not in rendered:
            return m.group(0)
        detected_families.append(fam)
        highlighted_any = True
        return f"{open_tag}{rendered}{close_tag}"

    # Only process HTML outside <script>, <style>, and <svg>
    parts = re.split(
        r"(<script\b[\s\S]*?</script\s*>|<style\b[\s\S]*?</style\s*>|<svg\b[\s\S]*?</svg\s*>)",
        html,
        flags=re.IGNORECASE,
    )
    has_script = False
    has_pre = False
    for idx, part in enumerate(parts):
        if idx % 2 == 1:
            if part[:7].lower() == "<script":
                has_script = True
            continue
        low = part.lower()
        if "<pre" in low:
            has_pre = True
            part = _PRE_CODE_RE.sub(_replace_pre_code, part)
            part = _PRE_BARE_RE.sub(_replace_pre_bare, part)
        if "<code" in low:
            # Split around <pre>...</pre> so inline code pass doesn't re-touch highlighted <pre>
            subparts = re.split(r"(<pre\b[\s\S]*?</pre\s*>)", part, flags=re.IGNORECASE)
            for sidx in range(0, len(subparts), 2):
                if "<code" in subparts[sidx].lower():
                    subparts[sidx] = _INLINE_CODE_RE.sub(_replace_inline_code, subparts[sidx])
            part = "".join(subparts)
        parts[idx] = part

    updated = "".join(parts)
    effective_family = default_family or (detected_families[0] if detected_families else None)
    need_runtime = bool(has_script and has_pre and effective_family)
    if not highlighted_any and not need_runtime:
        return html, False

    if 'data-forge-lib="code-hl"' not in updated:
        m_head = re.search(r"</head\s*>", updated, flags=re.IGNORECASE)
        if m_head:
            updated = updated[: m_head.start()] + "\n" + _CODE_HIGHLIGHT_STYLE + "\n" + updated[m_head.start() :]
        else:
            updated = _CODE_HIGHLIGHT_STYLE + "\n" + updated

    if need_runtime and effective_family:
        hook = _build_dynamic_runtime_hook(effective_family)
        m_body = re.search(r"</body\s*>", updated, flags=re.IGNORECASE)
        if m_body:
            updated = updated[: m_body.start()] + "\n" + hook + "\n" + updated[m_body.start() :]
        else:
            updated = updated + "\n" + hook

    return updated, True
