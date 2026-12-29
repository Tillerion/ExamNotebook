"""V2-6d v3 Triple exporter for Forge Presentations:
1. Strictly ECMA-376 validated native MS Office / WPS 16:9 .pptx with AiPPT-inspired anti-void
   layouts, 3-part structured cards, aspect-ratio-aware theme-matched visuals, smooth OOXML
   <p:transition>, and top-down monotonic <p:timing> click-by-click animations.
2. Matching HD 16:9 vector PDF handout via offline zero-network Chromium (Typst fallback).
3. Source-grounded deep Markdown PPT blueprint (.md) for AiPPT / Gamma / Kimi / professional PPT Agents.
"""

from __future__ import annotations

from datetime import datetime, timezone
import base64
import html
import io
import posixpath
import re
import tempfile
import zipfile
from pathlib import Path
from typing import Any

from lxml import etree
from PIL import Image
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE
from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
from pptx.oxml.ns import qn
from pptx.util import Emu, Inches, Pt
import typst

from .ppt_service import (
    PptTheme,
    PresentationResponse,
    SlideCard,
    SlideItem,
    render_presentation_markdown,
)
from .visual_rasterizer import (
    VisualBlockSpec,
    rasterize_visual_blocks,
    render_html_to_slides_pdf,
    sanitize_svg_markup,
)

# Standard exact 16:9 PowerPoint widescreen dimensions (13.3333...in x 7.5in)
_SLIDE_W_EMU = 12192000
_SLIDE_H_EMU = 6858000
_SLIDE_W_IN = _SLIDE_W_EMU / 914400.0
_SLIDE_H_IN = _SLIDE_H_EMU / 914400.0

_XML_ILLEGAL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_INLINE_TOKEN_RE = re.compile(r"(\*\*[^*]+\*\*|`[^`]+`|\$[^$\n]+\$)")

_P_NS = "http://schemas.openxmlformats.org/presentationml/2006/main"
_A_NS = "http://schemas.openxmlformats.org/drawingml/2006/main"
_R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
_CT_NS = "http://schemas.openxmlformats.org/package/2006/content-types"

_THEME_PALETTES: dict[PptTheme, dict[str, str]] = {
    "academic_blue": {
        "bg": "#EFF4FA",
        "card": "#FFFFFF",
        "card_alt": "#F4F8FF",
        "border": "#D2DFEE",
        "accent": "#1D4ED8",
        "accent_alt": "#0284C7",
        "accent_soft": "#DBEAFE",
        "highlight_bg": "#EFF6FF",
        "success": "#047857",
        "success_soft": "#ECFDF5",
        "text": "#0F172A",
        "muted": "#475569",
        "cover_bg": "#0B2244",
        "cover_accent": "#3B82F6",
        "cover_band": "#173B72",
        "cover_text": "#FFFFFF",
        "cover_sub": "#BFDBFE",
        "is_dark": "0",
    },
    "ink_minimal": {
        "bg": "#F4F4F5",
        "card": "#FFFFFF",
        "card_alt": "#FAFAFA",
        "border": "#E4E4E7",
        "accent": "#18181B",
        "accent_alt": "#52525B",
        "accent_soft": "#E4E4E7",
        "highlight_bg": "#F4F4F5",
        "success": "#15803D",
        "success_soft": "#F0FDF4",
        "text": "#09090B",
        "muted": "#52525B",
        "cover_bg": "#111113",
        "cover_accent": "#A1A1AA",
        "cover_band": "#27272A",
        "cover_text": "#FAFAFA",
        "cover_sub": "#D4D4D8",
        "is_dark": "0",
    },
    "warm_editorial": {
        "bg": "#F7F1E8",
        "card": "#FFFFFF",
        "card_alt": "#FAF5EE",
        "border": "#E4D5C3",
        "accent": "#9A3412",
        "accent_alt": "#B45309",
        "accent_soft": "#FFEDD5",
        "highlight_bg": "#FFF7ED",
        "success": "#166534",
        "success_soft": "#F0FDF4",
        "text": "#1C1917",
        "muted": "#57534E",
        "cover_bg": "#3A1508",
        "cover_accent": "#EA580C",
        "cover_band": "#5A2411",
        "cover_text": "#FFFBEB",
        "cover_sub": "#FED7AA",
        "is_dark": "0",
    },
    "dark_tech": {
        "bg": "#0B1220",
        "card": "#131F33",
        "card_alt": "#1A2942",
        "border": "#2B3D5B",
        "accent": "#38BDF8",
        "accent_alt": "#818CF8",
        "accent_soft": "#0C3554",
        "highlight_bg": "#112842",
        "success": "#34D399",
        "success_soft": "#0B3227",
        "text": "#F8FAFC",
        "muted": "#CBD5E1",
        "cover_bg": "#030712",
        "cover_accent": "#38BDF8",
        "cover_band": "#0F2744",
        "cover_text": "#F8FAFC",
        "cover_sub": "#7DD3FC",
        "is_dark": "1",
    },
}


def _clean_xml_text(text: str) -> str:
    return _XML_ILLEGAL_RE.sub("", str(text or "")).strip()


def _hex_rgb(hex_str: str) -> RGBColor:
    h = hex_str.lstrip("#")
    return RGBColor(int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))


def _safe_filename(title: str, ext: str) -> str:
    clean = re.sub(r'[\\/:*?"<>|\r\n]+', "_", (title or "presentation").strip())[:80].strip(" ._")
    return f"{clean or 'presentation'}.{ext}"


def _set_bg(slide: Any, color_hex: str) -> None:
    fill = slide.background.fill
    fill.solid()
    fill.fore_color.rgb = _hex_rgb(color_hex)


def _set_bilingual_font(
    run: Any,
    *,
    size: float,
    bold: bool = False,
    color_hex: str = "#0F172A",
    mono: bool = False,
) -> None:
    run.font.name = "Consolas" if mono else "Microsoft YaHei"
    run.font.size = Pt(size)
    run.font.bold = bold
    run.font.color.rgb = _hex_rgb(color_hex)
    rPr = run._r.get_or_add_rPr()
    for tag, face in (
        ("a:latin", "Consolas" if mono else "Segoe UI"),
        ("a:ea", "Microsoft YaHei"),
    ):
        el = rPr.find(qn(tag))
        if el is None:
            el = etree.SubElement(rPr, qn(tag))
        el.set("typeface", face)


def _pretty_inline_latex(inner: str) -> str:
    """Convert common inline LaTeX commands into crisp Unicode for native PowerPoint & HTML text runs."""
    s = inner.strip()
    s = re.sub(r"\\(?:text|mathrm|mathbf|mathit|mathsf|operatorname)\{([^{}]+)\}", r"\1", s)
    for src, dst in (
        (r"\times", "×"),
        (r"\cdot", "·"),
        (r"\le", "≤"),
        (r"\leq", "≤"),
        (r"\ge", "≥"),
        (r"\geq", "≥"),
        (r"\neq", "≠"),
        (r"\approx", "≈"),
        (r"\pm", "±"),
        (r"\to", "→"),
        (r"\rightarrow", "→"),
        (r"\leftarrow", "←"),
        (r"\Rightarrow", "⇒"),
        (r"\infty", "∞"),
        (r"\min", "min"),
        (r"\max", "max"),
        (r"\log", "log"),
        (r"\ln", "ln"),
        (r"\alpha", "α"),
        (r"\beta", "β"),
        (r"\gamma", "γ"),
        (r"\delta", "δ"),
        (r"\Delta", "Δ"),
        (r"\theta", "θ"),
        (r"\lambda", "λ"),
        (r"\mu", "μ"),
        (r"\sigma", "σ"),
        (r"\Sigma", "Σ"),
        (r"\pi", "π"),
        (r"\omega", "ω"),
    ):
        s = s.replace(src, dst)
    s = s.replace(r"\{", "{").replace(r"\}", "}").replace(r"\_", "_")
    return s


def _append_rich_runs(
    p: Any,
    text: str,
    *,
    font_size: float,
    color_hex: str,
    accent_hex: str,
    base_bold: bool = False,
) -> None:
    """Parse **bold**, `code`, and inline $math$ into true native PowerPoint styled runs."""
    clean = _clean_xml_text(text)
    if not clean:
        return
    pos = 0
    for m in _INLINE_TOKEN_RE.finditer(clean):
        if m.start() > pos:
            r = p.add_run()
            r.text = clean[pos : m.start()]
            _set_bilingual_font(r, size=font_size, bold=base_bold, color_hex=color_hex)
        tok = m.group(0)
        if tok.startswith("**") and tok.endswith("**"):
            r = p.add_run()
            r.text = tok[2:-2]
            _set_bilingual_font(r, size=font_size, bold=True, color_hex=color_hex)
        elif tok.startswith("`") and tok.endswith("`"):
            r = p.add_run()
            r.text = tok[1:-1]
            _set_bilingual_font(r, size=max(10.0, font_size - 0.5), bold=True, color_hex=accent_hex, mono=True)
        elif tok.startswith("$") and tok.endswith("$"):
            inner = _pretty_inline_latex(tok[1:-1])
            r = p.add_run()
            r.text = inner
            _set_bilingual_font(r, size=font_size, bold=base_bold, color_hex=accent_hex)
        pos = m.end()
    if pos < len(clean):
        r = p.add_run()
        r.text = clean[pos:]
        _set_bilingual_font(r, size=font_size, bold=base_bold, color_hex=color_hex)


def _add_textbox(
    slide: Any,
    left: float,
    top: float,
    width: float,
    height: float,
    text: str,
    *,
    font_size: float = 15,
    bold: bool = False,
    color_hex: str = "#0F172A",
    accent_hex: str = "#1D4ED8",
    align: Any = PP_ALIGN.LEFT,
    valign: Any = MSO_ANCHOR.TOP,
    rich: bool = True,
    line_spacing: float = 1.25,
) -> Any:
    tb = slide.shapes.add_textbox(Inches(left), Inches(top), Inches(max(0.2, width)), Inches(max(0.18, height)))
    tf = tb.text_frame
    tf.word_wrap = True
    tf.vertical_anchor = valign
    tf.margin_left = Inches(0.04)
    tf.margin_right = Inches(0.04)
    tf.margin_top = Inches(0.02)
    tf.margin_bottom = Inches(0.02)
    p = tf.paragraphs[0]
    p.alignment = align
    p.line_spacing = line_spacing
    if rich:
        _append_rich_runs(p, text, font_size=font_size, color_hex=color_hex, accent_hex=accent_hex, base_bold=bold)
    else:
        r = p.add_run()
        r.text = _clean_xml_text(text)
        _set_bilingual_font(r, size=font_size, bold=bold, color_hex=color_hex)
    return tb


def _add_rect(
    slide: Any,
    left: float,
    top: float,
    width: float,
    height: float,
    *,
    fill_hex: str,
    border_hex: str | None = None,
    border_pt: float = 1.0,
    rounded: bool = False,
    radius: float = 0.08,
) -> Any:
    shape_type = MSO_SHAPE.ROUNDED_RECTANGLE if rounded else MSO_SHAPE.RECTANGLE
    shape = slide.shapes.add_shape(
        shape_type,
        Inches(left),
        Inches(top),
        Inches(max(0.04, width)),
        Inches(max(0.02, height)),
    )
    if rounded and shape.adjustments:
        shape.adjustments[0] = min(radius, 0.05) if radius < 0.2 else radius
    shape.fill.solid()
    shape.fill.fore_color.rgb = _hex_rgb(fill_hex)
    if border_hex:
        shape.line.color.rgb = _hex_rgb(border_hex)
        shape.line.width = Pt(border_pt)
    else:
        shape.line.fill.background()
    shape.shadow.inherit = False
    return shape


def _add_oval_badge(
    slide: Any,
    left: float,
    top: float,
    size: float,
    text: str,
    *,
    bg_hex: str,
    fg_hex: str = "#FFFFFF",
    font_size: float = 12,
) -> Any:
    ov = slide.shapes.add_shape(MSO_SHAPE.OVAL, Inches(left), Inches(top), Inches(size), Inches(size))
    ov.fill.solid()
    ov.fill.fore_color.rgb = _hex_rgb(bg_hex)
    ov.line.fill.background()
    ov.shadow.inherit = False
    tf = ov.text_frame
    tf.word_wrap = False
    tf.margin_left = 0
    tf.margin_right = 0
    tf.margin_top = 0
    tf.margin_bottom = 0
    tf.vertical_anchor = MSO_ANCHOR.MIDDLE
    p = tf.paragraphs[0]
    p.alignment = PP_ALIGN.CENTER
    r = p.add_run()
    r.text = _clean_xml_text(text)
    _set_bilingual_font(r, size=font_size, bold=True, color_hex=fg_hex)
    return ov


def _add_pill(
    slide: Any,
    left: float,
    top: float,
    width: float,
    height: float,
    text: str,
    *,
    bg_hex: str,
    fg_hex: str,
    font_size: float = 10.5,
    bold: bool = True,
) -> Any:
    shape = _add_rect(slide, left, top, width, height, fill_hex=bg_hex, rounded=True, radius=0.45)
    tf = shape.text_frame
    tf.word_wrap = False
    tf.vertical_anchor = MSO_ANCHOR.MIDDLE
    tf.margin_left = Inches(0.08)
    tf.margin_right = Inches(0.08)
    tf.margin_top = Inches(0.01)
    tf.margin_bottom = Inches(0.01)
    p = tf.paragraphs[0]
    p.alignment = PP_ALIGN.CENTER
    r = p.add_run()
    r.text = _clean_xml_text(text)
    _set_bilingual_font(r, size=font_size, bold=bold, color_hex=fg_hex)
    return shape


def _add_bullets_box(
    slide: Any,
    left: float,
    top: float,
    width: float,
    height: float,
    bullets: list[str],
    *,
    font_size: float = 14.5,
    color_hex: str = "#0F172A",
    accent_hex: str = "#1D4ED8",
    space_after_pt: float = 9.0,
    marker: str = "▸  ",
) -> Any:
    tb = slide.shapes.add_textbox(Inches(left), Inches(top), Inches(max(0.2, width)), Inches(max(0.2, height)))
    tf = tb.text_frame
    tf.word_wrap = True
    tf.margin_left = Inches(0.04)
    tf.margin_right = Inches(0.04)
    tf.margin_top = Inches(0.02)
    tf.margin_bottom = Inches(0.02)
    items = [b for b in bullets if _clean_xml_text(b)] or ["核心要点梳理"]
    for i, item in enumerate(items):
        p = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
        p.space_after = Pt(space_after_pt)
        p.line_spacing = 1.28
        r_dot = p.add_run()
        r_dot.text = marker
        _set_bilingual_font(r_dot, size=font_size, bold=True, color_hex=accent_hex)
        _append_rich_runs(p, item, font_size=font_size, color_hex=color_hex, accent_hex=accent_hex)
    return tb


def _image_aspect_ratio(img_path: Path | None) -> float:
    if not img_path or not img_path.exists():
        return 1.5
    try:
        with Image.open(img_path) as im:
            iw, ih = im.size
        if iw > 0 and ih > 0:
            return iw / float(ih)
    except Exception:
        pass
    return 1.5


def _add_picture_fit(slide: Any, img_path: Path, left: float, top: float, max_w: float, max_h: float) -> Any | None:
    try:
        with Image.open(img_path) as im:
            iw, ih = im.size
    except Exception:
        return None
    if iw <= 0 or ih <= 0:
        return None
    ratio = min(max_w / iw, max_h / ih)
    w = iw * ratio
    h = ih * ratio
    x = left + (max_w - w) / 2.0
    y = top + (max_h - h) / 2.0
    return slide.shapes.add_picture(str(img_path), Inches(x), Inches(y), width=Inches(w), height=Inches(h))


def _insert_slide_child_in_schema_order(sld_el: Any, new_el: Any, tag_local: str) -> None:
    """Insert <p:transition> or <p:timing> strictly in ECMA-376 CT_Slide order:
    cSld -> clrMapOvr -> transition -> timing -> extLst."""
    order = ["cSld", "clrMapOvr", "transition", "timing", "extLst"]
    target_rank = order.index(tag_local)
    existing = sld_el.find(qn(f"p:{tag_local}"))
    if existing is not None:
        sld_el.remove(existing)
    insert_at = len(sld_el)
    for idx, child in enumerate(list(sld_el)):
        local = etree.QName(child).localname
        if local in order and order.index(local) > target_rank:
            insert_at = idx
            break
    sld_el.insert(insert_at, new_el)


def _apply_slide_transition(slide: Any, kind: str = "fade") -> None:
    """Attach a standard OOXML smooth slide transition (<p:transition>)."""
    if kind == "push":
        xml = (
            f'<p:transition xmlns:p="{_P_NS}" spd="med">'
            '<p:push dir="l"/>'
            "</p:transition>"
        )
    else:
        xml = (
            f'<p:transition xmlns:p="{_P_NS}" spd="med">'
            "<p:fade/>"
            "</p:transition>"
        )
    _insert_slide_child_in_schema_order(slide._element, etree.fromstring(xml), "transition")


def _apply_stepwise_entrance_animations(slide: Any, anim_groups: list[list[int]]) -> None:
    """Write strictly ECMA-376 & Office Protected-View compliant <p:timing> click-by-click fade-in animations.
    Assigns cTn IDs strictly top-down (tmRoot=1, mainSeq=2, step=3...) with ZERO orphan grpId attributes.
    """
    valid_groups = [[sid for sid in grp if isinstance(sid, int) and sid > 1] for grp in anim_groups]
    valid_groups = [grp for grp in valid_groups if grp]
    if not valid_groups:
        return

    nid = 1

    def next_id() -> str:
        nonlocal nid
        cur = nid
        nid += 1
        return str(cur)

    # Strictly allocate parent IDs BEFORE descendant IDs (matches native MS PowerPoint output!)
    root_id = next_id()  # 1
    seq_id = next_id()   # 2

    click_pars: list[str] = []
    for grp in valid_groups:
        step_outer_id = next_id()
        step_inner_id = next_id()
        inner_effects: list[str] = []
        for idx_in_grp, spid in enumerate(grp):
            node_type = "clickEffect" if idx_in_grp == 0 else "withEffect"
            par_id = next_id()
            set_id = next_id()
            eff_id = next_id()
            inner_effects.append(
                f'<p:par><p:cTn id="{par_id}" presetID="10" presetClass="entr" presetSubtype="0" '
                f'fill="hold" nodeType="{node_type}">'
                f'<p:stCondLst><p:cond delay="0"/></p:stCondLst>'
                f"<p:childTnLst>"
                f'<p:set><p:cBhvr><p:cTn id="{set_id}" dur="1" fill="hold">'
                f'<p:stCondLst><p:cond delay="0"/></p:stCondLst></p:cTn>'
                f'<p:tgtEl><p:spTgt spid="{spid}"/></p:tgtEl>'
                f"<p:attrNameLst><p:attrName>style.visibility</p:attrName></p:attrNameLst>"
                f'</p:cBhvr><p:to><p:strVal val="visible"/></p:to></p:set>'
                f'<p:animEffect transition="in" filter="fade"><p:cBhvr>'
                f'<p:cTn id="{eff_id}" dur="350"/>'
                f'<p:tgtEl><p:spTgt spid="{spid}"/></p:tgtEl>'
                f"</p:cBhvr></p:animEffect>"
                f"</p:childTnLst></p:cTn></p:par>"
            )
        click_pars.append(
            f'<p:par><p:cTn id="{step_outer_id}" fill="hold">'
            f'<p:stCondLst><p:cond delay="indefinite"/></p:stCondLst>'
            f"<p:childTnLst>"
            f'<p:par><p:cTn id="{step_inner_id}" fill="hold">'
            f'<p:stCondLst><p:cond delay="0"/></p:stCondLst>'
            f"<p:childTnLst>{''.join(inner_effects)}</p:childTnLst>"
            f"</p:cTn></p:par>"
            f"</p:childTnLst></p:cTn></p:par>"
        )

    timing_xml = (
        f'<p:timing xmlns:p="{_P_NS}"><p:tnLst>'
        f'<p:par><p:cTn id="{root_id}" dur="indefinite" restart="never" nodeType="tmRoot">'
        f"<p:childTnLst>"
        f'<p:seq concurrent="1" nextAc="seek">'
        f'<p:cTn id="{seq_id}" dur="indefinite" nodeType="mainSeq">'
        f"<p:childTnLst>{''.join(click_pars)}</p:childTnLst>"
        f"</p:cTn>"
        f'<p:prevCondLst><p:cond evt="onPrev" delay="0"><p:tgtEl><p:sldTgt/></p:tgtEl></p:cond></p:prevCondLst>'
        f'<p:nextCondLst><p:cond evt="onNext" delay="0"><p:tgtEl><p:sldTgt/></p:tgtEl></p:cond></p:nextCondLst>'
        f"</p:seq>"
        f"</p:childTnLst></p:cTn></p:par>"
        f"</p:tnLst></p:timing>"
    )
    _insert_slide_child_in_schema_order(slide._element, etree.fromstring(timing_xml), "timing")


def _sanitize_pptx_ooxml_package(raw_bytes: bytes, *, slide_count: int, title: str) -> bytes:
    """Fix known python-pptx OOXML omissions that trigger MS Office Protected View / Repair warnings:
    1. Register <p:notesMasterIdLst> in ppt/presentation.xml whenever notesMaster1.xml is referenced.
    2. Strip broken python-pptx placeholder shapes from ppt/notesMasters/notesMaster1.xml.
    3. Remove legacy Mac PowerPoint printerSettings1.bin and its dangling rel / Content_Types entry.
    4. Refresh docProps/app.xml (Widescreen + accurate slide/notes counts) and docProps/core.xml.
    """
    in_buf = io.BytesIO(raw_bytes)
    out_buf = io.BytesIO()
    with zipfile.ZipFile(in_buf, "r") as zin:
        entries: dict[str, bytes] = {info.filename: zin.read(info.filename) for info in zin.infolist()}

    # 1. Remove obsolete printerSettings*.bin files and track removed targets
    removed_bins = [k for k in list(entries.keys()) if k.startswith("ppt/printerSettings/")]
    for k in removed_bins:
        entries.pop(k, None)

    # 2. Clean ppt/_rels/presentation.xml.rels & find notesMaster rId
    notes_master_rid: str | None = None
    if "ppt/_rels/presentation.xml.rels" in entries:
        rels_root = etree.fromstring(entries["ppt/_rels/presentation.xml.rels"])
        for rel in list(rels_root):
            rtype = rel.get("Type") or ""
            target = rel.get("Target") or ""
            if rtype.endswith("/printerSettings") or "printerSettings/" in target:
                rels_root.remove(rel)
                continue
            if rtype.endswith("/notesMaster"):
                notes_master_rid = rel.get("Id")
        entries["ppt/_rels/presentation.xml.rels"] = etree.tostring(
            rels_root, xml_declaration=True, encoding="UTF-8", standalone=True
        )

    # 3. Clean [Content_Types].xml if no .bin files remain
    if "[Content_Types].xml" in entries and not any(k.endswith(".bin") for k in entries):
        ct_root = etree.fromstring(entries["[Content_Types].xml"])
        for el in list(ct_root):
            local = etree.QName(el).localname
            if local == "Default" and el.get("Extension") == "bin":
                ct_root.remove(el)
            elif local == "Override" and "printerSettings" in (el.get("PartName") or ""):
                ct_root.remove(el)
        entries["[Content_Types].xml"] = etree.tostring(
            ct_root, xml_declaration=True, encoding="UTF-8", standalone=True
        )

    # 4. Ensure <p:notesMasterIdLst> exists in strict CT_Presentation order in ppt/presentation.xml
    if notes_master_rid and "ppt/presentation.xml" in entries:
        pres_root = etree.fromstring(entries["ppt/presentation.xml"])
        if pres_root.find(f"{{{_P_NS}}}notesMasterIdLst") is None:
            nm_lst = etree.Element(f"{{{_P_NS}}}notesMasterIdLst")
            nm_id = etree.SubElement(nm_lst, f"{{{_P_NS}}}notesMasterId")
            nm_id.set(f"{{{_R_NS}}}id", notes_master_rid)
            # Insert right after sldMasterIdLst (ECMA-376 CT_Presentation sequence)
            insert_idx = 0
            for idx, child in enumerate(list(pres_root)):
                if etree.QName(child).localname == "sldMasterIdLst":
                    insert_idx = idx + 1
                    break
            pres_root.insert(insert_idx, nm_lst)
            entries["ppt/presentation.xml"] = etree.tostring(
                pres_root, xml_declaration=True, encoding="UTF-8", standalone=True
            )

    # 5. Clean python-pptx broken default placeholders in ppt/notesMasters/notesMaster1.xml
    if "ppt/notesMasters/notesMaster1.xml" in entries:
        nm_root = etree.fromstring(entries["ppt/notesMasters/notesMaster1.xml"])
        sp_tree = nm_root.find(f".//{{{_P_NS}}}spTree")
        if sp_tree is not None:
            for sp in list(sp_tree.findall(f"{{{_P_NS}}}sp")):
                sp_tree.remove(sp)
            entries["ppt/notesMasters/notesMaster1.xml"] = etree.tostring(
                nm_root, xml_declaration=True, encoding="UTF-8", standalone=True
            )

    # 6. Update docProps/app.xml to genuine Widescreen + accurate counts
    notes_count = sum(1 for k in entries if k.startswith("ppt/notesSlides/notesSlide") and k.endswith(".xml"))
    if "docProps/app.xml" in entries:
        app_root = etree.fromstring(entries["docProps/app.xml"])
        ep_ns = "http://schemas.openxmlformats.org/officeDocument/2006/extended-properties"
        updates = {
            "Application": "Microsoft Office PowerPoint",
            "PresentationFormat": "Widescreen",
            "Slides": str(slide_count),
            "Notes": str(notes_count),
        }
        for tag, val in updates.items():
            el = app_root.find(f"{{{ep_ns}}}{tag}")
            if el is not None:
                el.text = val
        entries["docProps/app.xml"] = etree.tostring(
            app_root, xml_declaration=True, encoding="UTF-8", standalone=True
        )

    # 7. Update docProps/core.xml metadata
    if "docProps/core.xml" in entries:
        core_root = etree.fromstring(entries["docProps/core.xml"])
        now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        dc_ns = "http://purl.org/dc/elements/1.1/"
        cp_ns = "http://schemas.openxmlformats.org/package/2006/metadata/core-properties"
        dt_ns = "http://purl.org/dc/terms/"
        t_el = core_root.find(f"{{{dc_ns}}}title")
        if t_el is not None:
            t_el.text = _clean_xml_text(title)
        m_el = core_root.find(f"{{{cp_ns}}}lastModifiedBy")
        if m_el is not None:
            m_el.text = "ExamNotebook Forge"
        mod_el = core_root.find(f"{{{dt_ns}}}modified")
        if mod_el is not None:
            mod_el.text = now_iso
        entries["docProps/core.xml"] = etree.tostring(
            core_root, xml_declaration=True, encoding="UTF-8", standalone=True
        )

    with zipfile.ZipFile(out_buf, "w", compression=zipfile.ZIP_DEFLATED) as zout:
        for fname, payload in entries.items():
            zout.writestr(fname, payload)
    return out_buf.getvalue()


def validate_pptx_ooxml(pptx_bytes: bytes) -> list[str]:
    """Strict ECMA-376 & MS Office compatibility audit for exported .pptx bytes.
    Returns an empty list when all checks pass.
    """
    issues: list[str] = []
    with zipfile.ZipFile(io.BytesIO(pptx_bytes), "r") as z:
        if z.testzip() is not None:
            issues.append("ZIP CRC check failed")
            return issues
        names = set(z.namelist())
        if any(n.startswith("ppt/printerSettings/") for n in names):
            issues.append("Legacy printerSettings.bin still present")

        # 1. Check all .rels targets via POSIX path resolution
        for name in sorted(names):
            if not name.endswith(".rels"):
                continue
            root = etree.fromstring(z.read(name))
            base_dir = posixpath.dirname(posixpath.dirname(name)) if "/_rels/" in name else ""
            for rel in root:
                if rel.get("TargetMode", "") == "External":
                    continue
                target = rel.get("Target") or ""
                resolved = target.lstrip("/") if target.startswith("/") else posixpath.normpath(posixpath.join(base_dir, target))
                if resolved not in names:
                    issues.append(f"Broken rel {name} -> {target} ({resolved})")

        # 2. Check presentation.xml: 16:9 size, no screen4x3, notesMasterIdLst if notesMaster rel exists
        p_xml = etree.fromstring(z.read("ppt/presentation.xml"))
        sld_sz = p_xml.find(f"{{{_P_NS}}}sldSz")
        if sld_sz is None or sld_sz.get("cx") != str(_SLIDE_W_EMU) or sld_sz.get("cy") != str(_SLIDE_H_EMU):
            issues.append("Invalid sldSz dimensions")
        if sld_sz is not None and sld_sz.get("type") == "screen4x3":
            issues.append("Conflicting screen4x3 type on 16:9 sldSz")
        p_rels = etree.fromstring(z.read("ppt/_rels/presentation.xml.rels"))
        has_notes_rel = any((r.get("Type") or "").endswith("/notesMaster") for r in p_rels)
        has_notes_lst = p_xml.find(f"{{{_P_NS}}}notesMasterIdLst") is not None
        if has_notes_rel and not has_notes_lst:
            issues.append("notesMaster rel exists without <p:notesMasterIdLst> in presentation.xml")

        # 3. Check docProps/app.xml format
        if "docProps/app.xml" in names:
            app_txt = z.read("docProps/app.xml").decode("utf-8", errors="ignore")
            if "4:3" in app_txt:
                issues.append("docProps/app.xml still declares 4:3 format")

        # 4. Check every slide for child order, unique cNvPr IDs, top-down timing cTn IDs, no orphan grpId
        sld_order = ["cSld", "clrMapOvr", "transition", "timing", "extLst"]
        for name in sorted(n for n in names if n.startswith("ppt/slides/slide") and n.endswith(".xml")):
            sr = etree.fromstring(z.read(name))
            tags = [etree.QName(c).localname for c in sr]
            idxs = [sld_order.index(t) if t in sld_order else -1 for t in tags]
            if idxs != sorted(idxs) or -1 in idxs:
                issues.append(f"{name}: invalid <p:sld> child order {tags}")
            spids = [el.get("id") for el in sr.iter(f"{{{_P_NS}}}cNvPr")]
            if len(spids) != len(set(spids)):
                issues.append(f"{name}: duplicate cNvPr ids")
            spid_set = set(spids)
            timing = sr.find(f"{{{_P_NS}}}timing")
            if timing is not None:
                has_bld = timing.find(f"{{{_P_NS}}}bldLst") is not None
                ctn_ids: list[int] = []
                for ctn in timing.iter(f"{{{_P_NS}}}cTn"):
                    cid_str = ctn.get("id") or ""
                    if not cid_str.isdigit():
                        issues.append(f"{name}: non-numeric cTn id {cid_str}")
                    else:
                        ctn_ids.append(int(cid_str))
                    if ctn.get("grpId") is not None and not has_bld:
                        issues.append(f"{name}: orphan grpId without bldLst")
                if ctn_ids != sorted(ctn_ids) or (ctn_ids and ctn_ids[0] != 1):
                    issues.append(f"{name}: non-monotonic or inverted timing cTn ids {ctn_ids[:6]}")
                for tgt in timing.iter(f"{{{_P_NS}}}spTgt"):
                    if tgt.get("spid") not in spid_set:
                        issues.append(f"{name}: spTgt references missing spid={tgt.get('spid')}")
    return issues


def _cards_from_slide(s: SlideItem) -> list[SlideCard]:
    """Use explicit slide.cards or upgrade '关键词：说明' bullets into structured cards."""
    if s.cards:
        return s.cards[:4]
    out: list[SlideCard] = []
    for i, b in enumerate(s.bullets[:4], 1):
        clean = _clean_xml_text(b)
        m = re.match(r"^(?:\*\*)?([^：:]{2,26})(?:\*\*)?[：:]\s*(?:\*\*)?\s*(.+)$", clean)
        if m:
            raw_t = m.group(1).replace("**", "").strip()
            raw_b = re.sub(r"^\*\*\s*", "", m.group(2).strip())
            out.append(SlideCard(tag=f"0{i}", title=raw_t or f"要点 0{i}", body=raw_b))
        else:
            out.append(SlideCard(tag=f"0{i}", title=f"要点 0{i}", body=clean))
    return out


def _cards_are_rich(cards: list[SlideCard]) -> bool:
    return any(bool(c.points) or bool(c.highlight.strip()) or len(c.body.strip()) >= 58 for c in cards)


def _add_slide_header_and_footer(
    slide: Any,
    s: SlideItem,
    pres: PresentationResponse,
    pal: dict[str, str],
    idx: int,
    total: int,
) -> tuple[float, float]:
    """Render clean editorial slide chrome and return (content_top_in, content_bottom_in)."""
    _set_bg(slide, pal["bg"])
    _add_rect(slide, 0, 0, _SLIDE_W_IN, 0.06, fill_hex=pal["accent"])
    _add_rect(slide, _SLIDE_W_IN - 0.65, 0.06, 0.65, 0.14, fill_hex=pal["accent_soft"])

    eyebrow = s.section_tag.strip() or (
        "课程路线图"
        if s.layout == "agenda"
        else "随堂自测"
        if s.layout == "quiz_check"
        else "本讲收束"
        if s.layout == "summary"
        else f"SECTION {idx:02d}"
    )
    pill_w = min(2.7, max(1.3, 0.36 + len(eyebrow) * 0.125))
    _add_pill(slide, 0.62, 0.22, pill_w, 0.28, eyebrow, bg_hex=pal["accent_soft"], fg_hex=pal["accent"], font_size=10)

    _add_textbox(
        slide,
        0.62,
        0.54,
        12.05,
        0.54,
        s.title,
        font_size=24,
        bold=True,
        color_hex=pal["text"],
        accent_hex=pal["accent"],
        rich=False,
    )
    if s.subtitle:
        _add_textbox(
            slide,
            0.62,
            1.08,
            12.05,
            0.34,
            s.subtitle,
            font_size=13,
            color_hex=pal["muted"],
            accent_hex=pal["accent"],
            rich=False,
        )
        rule_y = 1.46
    else:
        rule_y = 1.15

    _add_rect(slide, 0.62, rule_y, _SLIDE_W_IN - 1.24, 0.014, fill_hex=pal["border"])

    content_top = rule_y + 0.16
    content_bottom = 6.72

    if s.takeaway.strip() and s.layout != "quiz_check":
        strip_y = 6.18
        _add_rect(
            slide,
            0.62,
            strip_y,
            _SLIDE_W_IN - 1.24,
            0.46,
            fill_hex=pal["accent_soft"],
            border_hex=pal["border"],
            border_pt=0.75,
            rounded=True,
            radius=0.14,
        )
        _add_rect(slide, 0.62, strip_y + 0.06, 0.08, 0.34, fill_hex=pal["accent"])
        _add_textbox(
            slide,
            0.82,
            strip_y + 0.04,
            _SLIDE_W_IN - 1.62,
            0.38,
            f"**核心提示**：{s.takeaway.strip()}",
            font_size=12.5,
            color_hex=pal["text"],
            accent_hex=pal["accent"],
            valign=MSO_ANCHOR.MIDDLE,
        )
        content_bottom = strip_y - 0.16

    foot_y = 6.94
    _add_textbox(slide, 0.62, foot_y, 6.2, 0.3, pres.title, font_size=10, color_hex=pal["muted"], rich=False)
    bar_w = 2.6
    bar_x = _SLIDE_W_IN - 0.62 - 0.85 - bar_w - 0.18
    _add_rect(slide, bar_x, foot_y + 0.12, bar_w, 0.055, fill_hex=pal["border"], rounded=True, radius=0.4)
    prog_w = max(0.18, bar_w * (idx / max(1, total)))
    _add_rect(slide, bar_x, foot_y + 0.12, prog_w, 0.055, fill_hex=pal["accent"], rounded=True, radius=0.4)
    _add_textbox(
        slide,
        _SLIDE_W_IN - 1.48,
        foot_y,
        0.86,
        0.3,
        f"{idx:02d} / {total:02d}",
        font_size=10.5,
        bold=True,
        color_hex=pal["muted"],
        align=PP_ALIGN.RIGHT,
        rich=False,
    )
    return content_top, content_bottom


def _render_horizontal_banner_stack(
    slide: Any,
    cards: list[SlideCard],
    *,
    left: float,
    top: float,
    width: float,
    avail_h: float,
    pal: dict[str, str],
    anim_groups: list[list[int]],
) -> None:
    """AiPPT-inspired compact horizontal stacked banner cards (eliminates vertical card voids!)."""
    n = len(cards)
    gap = 0.16
    row_h = min(1.32, max(0.92, (avail_h - gap * (n - 1)) / max(1, n)))
    total_h = n * row_h + (n - 1) * gap
    y_start = top + max(0.0, (avail_h - total_h) / 2.0)

    for ci, card in enumerate(cards):
        ry = y_start + ci * (row_h + gap)
        acc = pal["accent"] if ci % 2 == 0 else pal["accent_alt"]
        bg = _add_rect(slide, left, ry, width, row_h, fill_hex=pal["card"], border_hex=pal["border"], rounded=True, radius=0.08)
        bar = _add_rect(slide, left, ry + 0.12, 0.08, row_h - 0.24, fill_hex=acc)
        badge = _add_oval_badge(slide, left + 0.22, ry + (row_h - 0.48) / 2.0, 0.48, f"{ci + 1:02d}", bg_hex=acc, font_size=12.5)
        grp = [bg.shape_id, bar.shape_id, badge.shape_id]

        # Right-side highlight pill if present
        has_hl = bool(card.highlight.strip())
        body_w = width - (2.85 if has_hl else 1.02)
        t_box = _add_textbox(
            slide,
            left + 0.84,
            ry + 0.12,
            body_w,
            0.34,
            card.title,
            font_size=15.5,
            bold=True,
            color_hex=pal["text"],
            accent_hex=acc,
        )
        grp.append(t_box.shape_id)

        summary_text = card.body.strip()
        if card.points:
            extra_pts = " · ".join(p.strip() for p in card.points[:2] if p.strip())
            summary_text = f"{summary_text}  {extra_pts}".strip() if summary_text else extra_pts
        b_box = _add_textbox(
            slide,
            left + 0.84,
            ry + 0.46,
            body_w,
            max(0.36, row_h - 0.56),
            summary_text,
            font_size=12.5,
            color_hex=pal["muted"],
            accent_hex=acc,
            line_spacing=1.24,
        )
        grp.append(b_box.shape_id)

        if has_hl:
            hl_w = 1.85
            hl_h = min(0.56, row_h - 0.28)
            hl_bg = _add_rect(
                slide,
                left + width - hl_w - 0.16,
                ry + (row_h - hl_h) / 2.0,
                hl_w,
                hl_h,
                fill_hex=pal["highlight_bg"],
                border_hex=pal["accent_soft"],
                rounded=True,
                radius=0.14,
            )
            hl_txt = _add_textbox(
                slide,
                left + width - hl_w - 0.1,
                ry + (row_h - hl_h) / 2.0 + 0.03,
                hl_w - 0.12,
                hl_h - 0.06,
                card.highlight.strip(),
                font_size=10.5,
                bold=True,
                color_hex=acc,
                align=PP_ALIGN.CENTER,
                valign=MSO_ANCHOR.MIDDLE,
            )
            grp.extend([hl_bg.shape_id, hl_txt.shape_id])

        anim_groups.append(grp)


def _render_three_part_column_cards(
    slide: Any,
    cards: list[SlideCard],
    *,
    left: float,
    top: float,
    width: float,
    avail_h: float,
    pal: dict[str, str],
    anim_groups: list[list[int]],
) -> None:
    """Render 2 or 3 rich 3-part editorial cards (tinted header + body/points + footer highlight strip)
    with content-matched height vertically centered so cards never look hollow.
    """
    n = len(cards)
    gap = 0.24
    cw = (width - gap * (n - 1)) / max(1, n)
    # Match height to actual content richness instead of stretching to 4.6in unconditionally
    max_pts = max((len(c.points) for c in cards), default=0)
    has_any_hl = any(bool(c.highlight.strip()) for c in cards)
    ideal_h = 2.45 + min(3, max_pts) * 0.46 + (0.52 if has_any_hl else 0.0)
    ch = min(avail_h, max(2.85, ideal_h))
    cy = top + max(0.0, (avail_h - ch) / 2.0)

    for ci, card in enumerate(cards):
        cx = left + ci * (cw + gap)
        acc = pal["accent"] if ci % 2 == 0 else pal["accent_alt"]
        cb = _add_rect(slide, cx, cy, cw, ch, fill_hex=pal["card"], border_hex=pal["border"], rounded=True, radius=0.07)
        # Tinted header band
        head_h = 0.92
        chd_bg = _add_rect(slide, cx + 0.01, cy + 0.01, cw - 0.02, head_h, fill_hex=pal["card_alt"], rounded=True, radius=0.06)
        ctop = _add_rect(slide, cx, cy, cw, 0.08, fill_hex=acc)
        ctag = _add_pill(
            slide,
            cx + 0.18,
            cy + 0.16,
            min(cw - 0.36, max(0.76, 0.34 + len(card.tag or f"0{ci+1}") * 0.12)),
            0.26,
            card.tag or f"0{ci+1}",
            bg_hex=pal["accent_soft"],
            fg_hex=acc,
            font_size=10,
        )
        ctitle = _add_textbox(
            slide,
            cx + 0.18,
            cy + 0.48,
            cw - 0.36,
            0.4,
            card.title,
            font_size=16,
            bold=True,
            color_hex=pal["text"],
            accent_hex=acc,
        )
        grp = [cb.shape_id, chd_bg.shape_id, ctop.shape_id, ctag.shape_id, ctitle.shape_id]

        # Footer anchor bar if highlight present
        foot_reserve = 0.56 if card.highlight.strip() else 0.14
        body_top = cy + head_h + 0.12
        body_avail = max(0.9, ch - head_h - foot_reserve - 0.16)

        if card.body.strip():
            b_h = min(0.86, body_avail * (0.42 if card.points else 1.0))
            cbody = _add_textbox(
                slide,
                cx + 0.18,
                body_top,
                cw - 0.36,
                b_h,
                card.body.strip(),
                font_size=13.0,
                color_hex=pal["text"] if not card.points else pal["muted"],
                accent_hex=acc,
                line_spacing=1.28,
            )
            grp.append(cbody.shape_id)
            pts_top = body_top + b_h + 0.06
        else:
            pts_top = body_top

        if card.points:
            pts_h = max(0.65, (cy + ch - foot_reserve - 0.08) - pts_top)
            cpts = _add_bullets_box(
                slide,
                cx + 0.18,
                pts_top,
                cw - 0.36,
                pts_h,
                card.points[:3],
                font_size=12.5,
                color_hex=pal["text"],
                accent_hex=acc,
                space_after_pt=6.0,
                marker="• ",
            )
            grp.append(cpts.shape_id)

        if card.highlight.strip():
            hy = cy + ch - 0.46
            h_bg = _add_rect(
                slide,
                cx + 0.14,
                hy,
                cw - 0.28,
                0.34,
                fill_hex=pal["highlight_bg"],
                border_hex=pal["accent_soft"],
                rounded=True,
                radius=0.16,
            )
            h_txt = _add_textbox(
                slide,
                cx + 0.22,
                hy + 0.02,
                cw - 0.44,
                0.3,
                card.highlight.strip(),
                font_size=11,
                bold=True,
                color_hex=acc,
                valign=MSO_ANCHOR.MIDDLE,
            )
            grp.extend([h_bg.shape_id, h_txt.shape_id])

        anim_groups.append(grp)


def export_presentation_pptx(
    pres: PresentationResponse, *, visual_pages: set[int] | None = None
) -> tuple[bytes, str]:
    """Generate a strictly ECMA-376 validated, MS Office / WPS-ready 16:9 .pptx with AiPPT anti-void layouts."""
    pal = _THEME_PALETTES.get(pres.theme, _THEME_PALETTES["academic_blue"])
    prs = Presentation()
    prs.slide_width = Emu(_SLIDE_W_EMU)
    prs.slide_height = Emu(_SLIDE_H_EMU)
    sld_sz = prs._element.sldSz
    if sld_sz is not None and "type" in sld_sz.attrib:
        del sld_sz.attrib["type"]

    blank_layout = prs.slide_layouts[6]

    with tempfile.TemporaryDirectory(prefix="forge_pptx_") as tmp_dir:
        tmp = Path(tmp_dir)
        specs: list[VisualBlockSpec] = []
        for idx, s in enumerate(pres.slides, 1):
            if s.visual_kind != "none" and s.visual_code.strip():
                code = sanitize_svg_markup(s.visual_code) if s.visual_kind == "svg" else s.visual_code
                if code:
                    is_chart = s.visual_kind == "chart"
                    specs.append(
                        VisualBlockSpec(
                            id=f"vis_{idx}",
                            kind=s.visual_kind,  # type: ignore[arg-type]
                            code=code,
                            width=840 if is_chart else 980,
                            height=470 if is_chart else 460,
                            background=pal["card"],
                            color=pal["text"],
                            accent=pal["accent"],
                            accent_soft=pal["accent_soft"],
                        )
                    )
            if s.formula_latex.strip():
                specs.append(
                    VisualBlockSpec(
                        id=f"eq_{idx}",
                        kind="formula",
                        code=s.formula_latex.strip(),
                        width=860,
                        height=150,
                        background=pal["card"],
                        color=pal["text"],
                        accent=pal["accent"],
                        accent_soft=pal["accent_soft"],
                    )
                )

        rendered = rasterize_visual_blocks(specs, tmp) if specs else {}
        total = len(pres.slides)

        for idx, s in enumerate(pres.slides, 1):
            slide = prs.slides.add_slide(blank_layout)
            if s.speaker_notes.strip():
                notes = slide.notes_slide
                notes.notes_text_frame.text = _clean_xml_text(s.speaker_notes)

            anim_groups: list[list[int]] = []

            # 1. COVER SLIDE (AiPPT layered editorial cover)
            if s.layout == "cover":
                _set_bg(slide, pal["cover_bg"])
                _add_rect(slide, 0, 0, 0.24, _SLIDE_H_IN, fill_hex=pal["cover_accent"])
                _add_rect(slide, _SLIDE_W_IN - 2.65, 0, 2.65, _SLIDE_H_IN, fill_hex=pal["cover_band"])
                _add_rect(slide, _SLIDE_W_IN - 1.35, 0, 1.35, _SLIDE_H_IN, fill_hex=pal["accent"])
                _add_rect(slide, _SLIDE_W_IN - 2.77, 0, 0.12, _SLIDE_H_IN, fill_hex=pal["cover_accent"])

                _add_pill(
                    slide,
                    0.95,
                    1.45,
                    min(3.2, max(2.2, 0.5 + len(s.section_tag or "课程精讲与自测") * 0.15)),
                    0.36,
                    s.section_tag or "课程精讲与自测",
                    bg_hex=pal["cover_accent"],
                    fg_hex="#FFFFFF",
                    font_size=11,
                )
                _add_textbox(
                    slide,
                    0.95,
                    2.05,
                    9.15,
                    1.85,
                    s.title,
                    font_size=38,
                    bold=True,
                    color_hex=pal["cover_text"],
                    rich=False,
                    line_spacing=1.22,
                )
                if s.subtitle:
                    sub_bg = _add_rect(slide, 0.95, 4.12, 8.75, 0.88, fill_hex=pal["cover_band"], rounded=True, radius=0.1)
                    sub_bar = _add_rect(slide, 0.95, 4.12, 0.1, 0.88, fill_hex=pal["cover_accent"])
                    sub_shape = _add_textbox(
                        slide,
                        1.22,
                        4.2,
                        8.3,
                        0.72,
                        s.subtitle,
                        font_size=16.5,
                        color_hex=pal["cover_sub"],
                        valign=MSO_ANCHOR.MIDDLE,
                        rich=False,
                        line_spacing=1.3,
                    )
                    anim_groups.append([sub_bg.shape_id, sub_bar.shape_id, sub_shape.shape_id])
                _add_rect(slide, 0.95, 6.22, 8.75, 0.015, fill_hex=pal["cover_accent"])
                _add_textbox(
                    slide,
                    0.95,
                    6.38,
                    8.75,
                    0.4,
                    f"ExamNotebook Forge · 共 {total} 页教学演示文稿",
                    font_size=11.5,
                    color_hex=pal["cover_sub"],
                    rich=False,
                )
                _apply_slide_transition(slide, "fade")
                if anim_groups:
                    _apply_stepwise_entrance_animations(slide, anim_groups)
                continue

            # 2. SECTION DIVIDER SLIDE
            if s.layout == "section_divider":
                _set_bg(slide, pal["cover_bg"])
                _add_rect(slide, 0, 0, _SLIDE_W_IN, 0.08, fill_hex=pal["cover_accent"])
                _add_rect(slide, _SLIDE_W_IN - 3.2, 0, 3.2, _SLIDE_H_IN, fill_hex=pal["cover_band"])
                _add_textbox(
                    slide,
                    0.92,
                    1.6,
                    4.2,
                    1.05,
                    s.section_tag or f"PART {idx:02d}",
                    font_size=44,
                    bold=True,
                    color_hex=pal["cover_accent"],
                    rich=False,
                )
                _add_rect(slide, 0.92, 2.75, 1.4, 0.08, fill_hex=pal["cover_accent"])
                _add_textbox(
                    slide,
                    0.92,
                    3.05,
                    8.9,
                    1.35,
                    s.title,
                    font_size=34,
                    bold=True,
                    color_hex=pal["cover_text"],
                    rich=False,
                )
                if s.subtitle:
                    sub_sh = _add_textbox(
                        slide,
                        0.92,
                        4.6,
                        8.7,
                        0.9,
                        s.subtitle,
                        font_size=16.5,
                        color_hex=pal["cover_sub"],
                        rich=False,
                    )
                    anim_groups.append([sub_sh.shape_id])
                _add_textbox(
                    slide,
                    _SLIDE_W_IN - 2.9,
                    2.4,
                    2.4,
                    2.2,
                    f"{idx:02d}",
                    font_size=88,
                    bold=True,
                    color_hex=pal["cover_accent"],
                    align=PP_ALIGN.CENTER,
                    valign=MSO_ANCHOR.MIDDLE,
                    rich=False,
                )
                _add_textbox(
                    slide,
                    _SLIDE_W_IN - 1.8,
                    6.85,
                    1.15,
                    0.35,
                    f"{idx:02d} / {total:02d}",
                    font_size=11,
                    bold=True,
                    color_hex=pal["cover_sub"],
                    align=PP_ALIGN.RIGHT,
                    rich=False,
                )
                _apply_slide_transition(slide, "push")
                if anim_groups:
                    _apply_stepwise_entrance_animations(slide, anim_groups)
                continue

            # Standard editorial header & footer
            content_top, content_bottom = _add_slide_header_and_footer(slide, s, pres, pal, idx, total)
            avail_h = max(3.2, content_bottom - content_top)
            vis_png = rendered.get(f"vis_{idx}")
            eq_png = rendered.get(f"eq_{idx}")
            full_w = _SLIDE_W_IN - 1.24

            # 3. QUIZ CHECK (INTERACTIVE SELF-TEST SLIDE)
            if s.layout == "quiz_check" and s.quiz and s.quiz.question:
                qz = s.quiz
                q_h = 1.22 if qz.options else 2.05
                _add_rect(slide, 0.62, content_top, full_w, q_h, fill_hex=pal["card"], border_hex=pal["accent"], border_pt=1.5, rounded=True, radius=0.06)
                _add_rect(slide, 0.62, content_top, 0.1, q_h, fill_hex=pal["accent"])
                _add_textbox(slide, 0.9, content_top + 0.14, full_w - 0.45, q_h - 0.28, qz.question, font_size=16.5, bold=True, color_hex=pal["text"], accent_hex=pal["accent"], valign=MSO_ANCHOR.MIDDLE)

                ans_top = content_top + q_h + 0.18
                if qz.options:
                    opts = qz.options[:4]
                    opt_w = (full_w - 0.24) / 2.0
                    opt_h = 0.82
                    for oi, opt_text in enumerate(opts):
                        col_i = oi % 2
                        row_i = oi // 2
                        ox = 0.62 + col_i * (opt_w + 0.24)
                        oy = content_top + q_h + 0.16 + row_i * (opt_h + 0.14)
                        c_bg = _add_rect(slide, ox, oy, opt_w, opt_h, fill_hex=pal["card"], border_hex=pal["border"], rounded=True, radius=0.1)
                        c_txt = _add_textbox(slide, ox + 0.18, oy + 0.08, opt_w - 0.34, opt_h - 0.16, opt_text, font_size=13.8, color_hex=pal["text"], accent_hex=pal["accent"], valign=MSO_ANCHOR.MIDDLE)
                        anim_groups.append([c_bg.shape_id, c_txt.shape_id])
                    rows_n = (len(opts) + 1) // 2
                    ans_top = content_top + q_h + 0.16 + rows_n * (opt_h + 0.14) + 0.08

                ans_h = min(1.5, max(1.05, content_bottom - ans_top))
                a_bg = _add_rect(slide, 0.62, ans_top, full_w, ans_h, fill_hex=pal["success_soft"], border_hex=pal["success"], border_pt=1.25, rounded=True, radius=0.08)
                a_pill = _add_pill(slide, 0.82, ans_top + 0.16, 1.35, 0.3, "答案与秒解", bg_hex=pal["success"], fg_hex="#FFFFFF", font_size=10.5)
                a_ans = _add_textbox(slide, 2.32, ans_top + 0.14, full_w - 2.6, 0.36, f"**参考答案**：{qz.answer or '见解析'}", font_size=14.5, bold=True, color_hex=pal["success"], accent_hex=pal["success"])
                a_exp = _add_textbox(slide, 0.82, ans_top + 0.54, full_w - 0.4, max(0.45, ans_h - 0.62), qz.explanation or "结合讲义核心概念核对要点。", font_size=13.2, color_hex=pal["text"], accent_hex=pal["success"])
                anim_groups.append([a_bg.shape_id, a_pill.shape_id, a_ans.shape_id, a_exp.shape_id])

            # 4. PROCESS STEPS (HORIZONTAL MILESTONE PIPELINE — NO HOLLOW SKYSCRAPERS!)
            elif s.layout == "process_steps" and s.steps:
                steps = s.steps[:5]
                n = len(steps)
                gap = 0.22
                card_w = (full_w - gap * (n - 1)) / n
                card_h = min(3.25, max(2.55, avail_h - 0.95))
                track_y = content_top + max(0.25, (avail_h - (card_h + 0.72)) / 2.0)
                # Horizontal connecting axis line behind milestone circles
                _add_rect(slide, 0.62 + card_w / 2.0, track_y + 0.23, full_w - card_w, 0.04, fill_hex=pal["accent_soft"])

                card_y = track_y + 0.66
                for si, st in enumerate(steps):
                    x = 0.62 + si * (card_w + gap)
                    acc = pal["accent"] if si % 2 == 0 else pal["accent_alt"]
                    grp: list[int] = []
                    node = _add_oval_badge(slide, x + card_w / 2.0 - 0.25, track_y, 0.5, st.step_no or f"0{si + 1}", bg_hex=acc, font_size=13)
                    bg_s = _add_rect(slide, x, card_y, card_w, card_h, fill_hex=pal["card"], border_hex=pal["border"], rounded=True, radius=0.07)
                    top_b = _add_rect(slide, x, card_y, card_w, 0.08, fill_hex=acc)
                    t_s = _add_textbox(slide, x + 0.16, card_y + 0.2, card_w - 0.32, 0.62, st.title, font_size=15.5, bold=True, color_hex=pal["text"], accent_hex=acc)
                    tag_reserve = 0.52 if st.tag.strip() else 0.16
                    d_s = _add_textbox(slide, x + 0.16, card_y + 0.86, card_w - 0.32, max(0.8, card_h - 0.96 - tag_reserve), st.detail, font_size=13, color_hex=pal["muted"], accent_hex=acc, line_spacing=1.32)
                    grp.extend([node.shape_id, bg_s.shape_id, top_b.shape_id, t_s.shape_id, d_s.shape_id])
                    if st.tag.strip():
                        ty = card_y + card_h - 0.44
                        t_bg = _add_rect(slide, x + 0.12, ty, card_w - 0.24, 0.32, fill_hex=pal["highlight_bg"], border_hex=pal["accent_soft"], rounded=True, radius=0.16)
                        t_tx = _add_textbox(slide, x + 0.18, ty + 0.02, card_w - 0.36, 0.28, st.tag.strip(), font_size=10.5, bold=True, color_hex=acc, align=PP_ALIGN.CENTER, valign=MSO_ANCHOR.MIDDLE)
                        grp.extend([t_bg.shape_id, t_tx.shape_id])
                    anim_groups.append(grp)

            # 5. TWO COLUMN COMPARISON (TINTED HEADER BAND + CONTENT-MATCHED HEIGHT + VS BADGE)
            elif s.layout == "two_column" and (s.left_column or s.right_column):
                col_w = (full_w - 0.54) / 2.0
                max_pts = max(len(s.left_column.points) if s.left_column else 0, len(s.right_column.points) if s.right_column else 0)
                col_h = min(avail_h, max(2.9, 1.35 + max_pts * 0.68))
                col_y = content_top + max(0.0, (avail_h - col_h) / 2.0)
                for ci, col in enumerate((s.left_column, s.right_column)):
                    if not col:
                        continue
                    x = 0.62 + ci * (col_w + 0.54)
                    c_acc = pal["accent"] if ci == 0 else pal["accent_alt"]
                    c_bg = _add_rect(slide, x, col_y, col_w, col_h, fill_hex=pal["card"], border_hex=pal["border"], rounded=True, radius=0.06)
                    c_hbg = _add_rect(slide, x + 0.01, col_y + 0.01, col_w - 0.02, 0.7, fill_hex=pal["card_alt"], rounded=True, radius=0.05)
                    c_bar = _add_rect(slide, x, col_y, col_w, 0.09, fill_hex=c_acc)
                    c_hd = _add_textbox(slide, x + 0.26, col_y + 0.18, col_w - 0.52, 0.44, col.heading or f"维度 {ci + 1}", font_size=17.5, bold=True, color_hex=c_acc, rich=False, valign=MSO_ANCHOR.MIDDLE)
                    c_bl = _add_bullets_box(slide, x + 0.26, col_y + 0.86, col_w - 0.52, col_h - 1.0, col.points, font_size=14.2, color_hex=pal["text"], accent_hex=c_acc, space_after_pt=10.0)
                    anim_groups.append([c_bg.shape_id, c_hbg.shape_id, c_bar.shape_id, c_hd.shape_id, c_bl.shape_id])
                _add_oval_badge(slide, 0.62 + col_w + 0.02, col_y + col_h / 2.0 - 0.25, 0.5, "VS", bg_hex=pal["accent"], font_size=11)

            # 6. FORMULA SPOTLIGHT
            elif s.layout == "formula_spotlight" and (eq_png is not None or s.formula_latex.strip()):
                f_h = 1.62
                f_bg = _add_rect(slide, 0.62, content_top, full_w, f_h, fill_hex=pal["card"], border_hex=pal["accent"], border_pt=1.5, rounded=True, radius=0.07)
                f_bar = _add_rect(slide, 0.62, content_top, 0.12, f_h, fill_hex=pal["accent"])
                f_grp = [f_bg.shape_id, f_bar.shape_id]
                if eq_png is not None:
                    pic = _add_picture_fit(slide, eq_png, 0.92, content_top + 0.1, full_w - 0.5, f_h - 0.2)
                    if pic is not None:
                        f_grp.append(pic.shape_id)
                else:
                    ft = _add_textbox(slide, 0.92, content_top + 0.2, full_w - 0.5, f_h - 0.4, s.formula_latex.strip(), font_size=20, bold=True, color_hex=pal["accent"], align=PP_ALIGN.CENTER, valign=MSO_ANCHOR.MIDDLE, rich=False)
                    f_grp.append(ft.shape_id)
                anim_groups.append(f_grp)

                cards = _cards_from_slide(s)
                if cards:
                    cy = content_top + f_h + 0.2
                    rem_h = max(1.8, content_bottom - cy)
                    _render_three_part_column_cards(
                        slide,
                        cards[:3],
                        left=0.62,
                        top=cy,
                        width=full_w,
                        avail_h=rem_h,
                        pal=pal,
                        anim_groups=anim_groups,
                    )

            # 7. METRIC CARDS
            elif s.layout == "metric_cards" and s.metrics:
                n = min(4, len(s.metrics))
                gap = 0.22
                cw = (full_w - gap * (n - 1)) / n
                ch = min(2.85, avail_h - (1.05 if s.bullets else 0.2))
                y0 = content_top + max(0.0, (avail_h - ch - (0.95 if s.bullets else 0.0)) / 2.0)
                for mi, m in enumerate(s.metrics[:4]):
                    cx = 0.62 + mi * (cw + gap)
                    acc = pal["accent"] if mi % 2 == 0 else pal["accent_alt"]
                    cb = _add_rect(slide, cx, y0, cw, ch, fill_hex=pal["card"], border_hex=pal["border"], rounded=True, radius=0.07)
                    cbar = _add_rect(slide, cx, y0, cw, 0.09, fill_hex=acc)
                    cl = _add_textbox(slide, cx + 0.2, y0 + 0.26, cw - 0.4, 0.4, m.label, font_size=12.8, bold=True, color_hex=pal["muted"])
                    cv = _add_textbox(slide, cx + 0.2, y0 + 0.72, cw - 0.4, 0.88, m.value, font_size=26, bold=True, color_hex=acc, rich=False)
                    cd = _add_textbox(slide, cx + 0.2, y0 + 1.66, cw - 0.4, max(0.7, ch - 1.78), m.detail, font_size=12.8, color_hex=pal["text"], accent_hex=acc)
                    anim_groups.append([cb.shape_id, cbar.shape_id, cl.shape_id, cv.shape_id, cd.shape_id])
                if s.bullets:
                    by = y0 + ch + 0.22
                    bl = _add_bullets_box(slide, 0.62, by, full_w, max(0.7, content_bottom - by), s.bullets[:2], font_size=13.8, color_hex=pal["text"], accent_hex=pal["accent"])
                    anim_groups.append([bl.shape_id])

            # 8. TABLE COMPARE
            elif s.layout == "table_compare" and s.table and (s.table.headers or s.table.rows):
                headers = s.table.headers
                rows = s.table.rows
                ncols = max(len(headers), max((len(r) for r in rows), default=1))
                nrows = (1 if headers else 0) + len(rows)
                row_h = min(0.68, max(0.46, (avail_h - 0.2) / max(1, nrows)))
                tbl_h = row_h * max(1, nrows)
                tbl_y = content_top + max(0.05, (avail_h - tbl_h) / 2.0)
                t_shape = slide.shapes.add_table(
                    max(1, nrows), max(1, ncols), Inches(0.62), Inches(tbl_y), Inches(full_w), Inches(tbl_h)
                )
                tbl = t_shape.table
                col_w_emu = Emu(int(Inches(full_w) / max(1, ncols)))
                for ci in range(ncols):
                    tbl.columns[ci].width = col_w_emu
                r_offset = 0
                if headers:
                    for ci, htxt in enumerate(headers[:ncols]):
                        cell = tbl.cell(0, ci)
                        cell.fill.solid()
                        cell.fill.fore_color.rgb = _hex_rgb(pal["accent"])
                        cell.vertical_anchor = MSO_ANCHOR.MIDDLE
                        p = cell.text_frame.paragraphs[0]
                        r = p.add_run()
                        r.text = _clean_xml_text(htxt)
                        _set_bilingual_font(r, size=13.2, bold=True, color_hex="#FFFFFF")
                    r_offset = 1
                for ri, row_vals in enumerate(rows):
                    for ci in range(ncols):
                        val = row_vals[ci] if ci < len(row_vals) else ""
                        cell = tbl.cell(ri + r_offset, ci)
                        cell.fill.solid()
                        cell.fill.fore_color.rgb = _hex_rgb(pal["card"] if ri % 2 == 0 else pal["card_alt"])
                        cell.vertical_anchor = MSO_ANCHOR.MIDDLE
                        p = cell.text_frame.paragraphs[0]
                        _append_rich_runs(p, val, font_size=12.8, color_hex=pal["text"], accent_hex=pal["accent"], base_bold=(ci == 0))
                anim_groups.append([t_shape.shape_id])

            # 9. DIAGRAM FOCUS / VISUAL SPLIT (ASPECT-RATIO-AWARE! NO SKINNY STRIPS IN SQUARE BOXES!)
            elif vis_png is not None:
                aspect = _image_aspect_ratio(vis_png)
                if s.visual_kind != "chart" and aspect >= 2.05:
                    # Wide panoramic visual -> TOP full-width diagram band + BOTTOM structured insight cards!
                    diag_h = min(2.45, max(1.85, avail_h * 0.52))
                    v_bg = _add_rect(slide, 0.62, content_top, full_w, diag_h, fill_hex=pal["card"], border_hex=pal["border"], rounded=True, radius=0.06)
                    v_pic = _add_picture_fit(slide, vis_png, 0.78, content_top + 0.12, full_w - 0.32, diag_h - 0.24)
                    anim_groups.append([v_bg.shape_id] + ([v_pic.shape_id] if v_pic else []))

                    ins_cards = _cards_from_slide(s)[:4]
                    ins_top = content_top + diag_h + 0.18
                    ins_h = max(1.45, content_bottom - ins_top)
                    if ins_cards:
                        cn = len(ins_cards)
                        cgap = 0.2
                        cw = (full_w - cgap * (cn - 1)) / cn
                        for ci, card in enumerate(ins_cards):
                            cx = 0.62 + ci * (cw + cgap)
                            acc = pal["accent"] if ci % 2 == 0 else pal["accent_alt"]
                            cb = _add_rect(slide, cx, ins_top, cw, ins_h, fill_hex=pal["card"], border_hex=pal["border"], rounded=True, radius=0.07)
                            ctop = _add_rect(slide, cx, ins_top, cw, 0.07, fill_hex=acc)
                            ct = _add_textbox(slide, cx + 0.16, ins_top + 0.14, cw - 0.32, 0.36, f"**{card.tag or f'0{ci+1}'}**  {card.title}", font_size=13.5, bold=True, color_hex=pal["text"], accent_hex=acc)
                            cd = _add_textbox(slide, cx + 0.16, ins_top + 0.52, cw - 0.32, max(0.65, ins_h - 0.62), card.body, font_size=12.2, color_hex=pal["muted"], accent_hex=acc, line_spacing=1.26)
                            anim_groups.append([cb.shape_id, ctop.shape_id, ct.shape_id, cd.shape_id])
                else:
                    # Balanced/square/chart visual -> Crisp Left-Right Split with tinted header on insight rail
                    v_w = 7.35 if s.layout == "diagram_focus" else 6.15
                    r_w = full_w - v_w - 0.24
                    if s.layout == "diagram_focus":
                        vx, rx = 0.62, 0.62 + v_w + 0.24
                    else:
                        rx, vx = 0.62, 0.62 + r_w + 0.24

                    v_bg = _add_rect(slide, vx, content_top, v_w, avail_h, fill_hex=pal["card"], border_hex=pal["border"], rounded=True, radius=0.06)
                    v_pic = _add_picture_fit(slide, vis_png, vx + 0.16, content_top + 0.16, v_w - 0.32, avail_h - 0.32)
                    v_grp = [v_bg.shape_id] + ([v_pic.shape_id] if v_pic else [])

                    r_bg = _add_rect(slide, rx, content_top, r_w, avail_h, fill_hex=pal["card"], border_hex=pal["border"], rounded=True, radius=0.06)
                    r_hbg = _add_rect(slide, rx + 0.01, content_top + 0.01, r_w - 0.02, 0.62, fill_hex=pal["card_alt"], rounded=True, radius=0.05)
                    r_bar = _add_rect(slide, rx, content_top, r_w, 0.08, fill_hex=pal["accent"])
                    r_hd = _add_textbox(slide, rx + 0.22, content_top + 0.16, r_w - 0.44, 0.36, "核心图解要点", font_size=15, bold=True, color_hex=pal["accent"], rich=False)
                    r_bl = _add_bullets_box(
                        slide,
                        rx + 0.22,
                        content_top + 0.76,
                        r_w - 0.44,
                        avail_h - 0.92,
                        s.bullets[:4] or ["结合图示把握关键路径与边界"],
                        font_size=13.8,
                        color_hex=pal["text"],
                        accent_hex=pal["accent"],
                        space_after_pt=10.0,
                    )
                    r_grp = [r_bg.shape_id, r_hbg.shape_id, r_bar.shape_id, r_hd.shape_id, r_bl.shape_id]
                    if s.layout == "diagram_focus":
                        anim_groups.extend([v_grp, r_grp])
                    else:
                        anim_groups.extend([r_grp, v_grp])
                if v_pic is not None and visual_pages is not None:
                    visual_pages.add(idx)

            # 10. AGENDA / SUMMARY (AiPPT Left Dark Hero Anchor + Right Compact Horizontal Banners!)
            elif s.layout in ("agenda", "summary") and len(_cards_from_slide(s)) >= 2:
                cards = _cards_from_slide(s)[:4]
                hero_w = 3.65
                right_x = 0.62 + hero_w + 0.26
                right_w = full_w - hero_w - 0.26
                hero_h = min(avail_h, max(3.6, len(cards) * 1.15))
                hero_y = content_top + max(0.0, (avail_h - hero_h) / 2.0)

                hb = _add_rect(slide, 0.62, hero_y, hero_w, hero_h, fill_hex=pal["cover_bg"], rounded=True, radius=0.07)
                hbar = _add_rect(slide, 0.62, hero_y, hero_w, 0.1, fill_hex=pal["cover_accent"])
                hno = _add_textbox(
                    slide,
                    0.86,
                    hero_y + 0.28,
                    hero_w - 0.48,
                    0.95,
                    "MAP" if s.layout == "agenda" else "SUM",
                    font_size=36,
                    bold=True,
                    color_hex=pal["cover_accent"],
                    rich=False,
                )
                ht = _add_textbox(
                    slide,
                    0.86,
                    hero_y + 1.25,
                    hero_w - 0.48,
                    0.95,
                    "本讲核心脉络" if s.layout == "agenda" else "考前复盘清单",
                    font_size=21,
                    bold=True,
                    color_hex=pal["cover_text"],
                    rich=False,
                )
                hs = _add_textbox(
                    slide,
                    0.86,
                    hero_y + 2.22,
                    hero_w - 0.48,
                    max(0.85, hero_h - 2.42),
                    s.subtitle or (f"共拆解 {len(cards)} 大模块，建议按顺序掌握核心机制与考点边界。" if s.layout == "agenda" else "对照右侧关键行动项逐条自检，巩固高频失分点。"),
                    font_size=13,
                    color_hex=pal["cover_sub"],
                    line_spacing=1.35,
                    rich=False,
                )
                anim_groups.append([hb.shape_id, hbar.shape_id, hno.shape_id, ht.shape_id, hs.shape_id])

                _render_horizontal_banner_stack(
                    slide,
                    cards,
                    left=right_x,
                    top=content_top,
                    width=right_w,
                    avail_h=avail_h,
                    pal=pal,
                    anim_groups=anim_groups,
                )

            # 11. CONCEPT CARDS / STRUCTURED CONTENT (ANTI-VOID ADAPTIVE!)
            else:
                cards = _cards_from_slide(s)
                if len(cards) >= 2:
                    n = min(4, len(cards))
                    if n == 4:
                        # Compact 2x2 structured editorial cards with bottom highlight
                        gap_x, gap_y = 0.24, 0.2
                        cw = (full_w - gap_x) / 2.0
                        ch = min(2.22, (avail_h - gap_y) / 2.0)
                        y_start = content_top + max(0.0, (avail_h - (ch * 2 + gap_y)) / 2.0)
                        for ci, card in enumerate(cards[:4]):
                            cx = 0.62 + (ci % 2) * (cw + gap_x)
                            cy = y_start + (ci // 2) * (ch + gap_y)
                            acc = pal["accent"] if ci % 2 == 0 else pal["accent_alt"]
                            cb = _add_rect(slide, cx, cy, cw, ch, fill_hex=pal["card"], border_hex=pal["border"], rounded=True, radius=0.07)
                            cstrip = _add_rect(slide, cx, cy + 0.14, 0.08, ch - 0.28, fill_hex=acc)
                            ctag = _add_pill(
                                slide,
                                cx + 0.22,
                                cy + 0.16,
                                min(1.85, max(0.68, 0.3 + len(card.tag or f"0{ci+1}") * 0.12)),
                                0.26,
                                card.tag or f"0{ci+1}",
                                bg_hex=pal["accent_soft"],
                                fg_hex=acc,
                                font_size=10,
                            )
                            ctitle = _add_textbox(slide, cx + 0.22, cy + 0.48, cw - 0.4, 0.38, card.title, font_size=15.5, bold=True, color_hex=pal["text"], accent_hex=acc)
                            grp = [cb.shape_id, cstrip.shape_id, ctag.shape_id, ctitle.shape_id]
                            hl_reserve = 0.42 if card.highlight.strip() else 0.12
                            body_parts = [card.body.strip()] if card.body.strip() else []
                            body_parts.extend(f"• {p.strip()}" for p in card.points[:2] if p.strip())
                            cbody = _add_textbox(
                                slide,
                                cx + 0.22,
                                cy + 0.88,
                                cw - 0.4,
                                max(0.55, ch - 0.94 - hl_reserve),
                                "\n".join(body_parts),
                                font_size=12.4,
                                color_hex=pal["muted"],
                                accent_hex=acc,
                                line_spacing=1.25,
                            )
                            grp.append(cbody.shape_id)
                            if card.highlight.strip():
                                hy = cy + ch - 0.38
                                h_bg = _add_rect(slide, cx + 0.22, hy, cw - 0.38, 0.28, fill_hex=pal["highlight_bg"], rounded=True, radius=0.14)
                                h_tx = _add_textbox(slide, cx + 0.28, hy + 0.01, cw - 0.5, 0.26, card.highlight.strip(), font_size=10.2, bold=True, color_hex=acc, valign=MSO_ANCHOR.MIDDLE)
                                grp.extend([h_bg.shape_id, h_tx.shape_id])
                            anim_groups.append(grp)
                    elif _cards_are_rich(cards[:n]):
                        _render_three_part_column_cards(
                            slide,
                            cards[:n],
                            left=0.62,
                            top=content_top,
                            width=full_w,
                            avail_h=avail_h,
                            pal=pal,
                            anim_groups=anim_groups,
                        )
                    else:
                        # Short / legacy cards -> compact horizontal stacked banners (zero hollow whitespace!)
                        _render_horizontal_banner_stack(
                            slide,
                            cards[:n],
                            left=0.62,
                            top=content_top,
                            width=full_w,
                            avail_h=avail_h,
                            pal=pal,
                            anim_groups=anim_groups,
                        )
                else:
                    box_h = min(avail_h, max(2.4, 0.8 + len(s.bullets[:6]) * 0.58))
                    box_y = content_top + max(0.0, (avail_h - box_h) / 2.0)
                    cb = _add_rect(slide, 0.62, box_y, full_w, box_h, fill_hex=pal["card"], border_hex=pal["border"], rounded=True, radius=0.07)
                    bl = _add_bullets_box(slide, 0.92, box_y + 0.24, full_w - 0.6, box_h - 0.48, s.bullets[:6], font_size=15.5, color_hex=pal["text"], accent_hex=pal["accent"])
                    anim_groups.append([cb.shape_id, bl.shape_id])

                if eq_png is not None:
                    pic = _add_picture_fit(slide, eq_png, 0.92, content_bottom - 1.12, full_w - 0.6, 1.02)
                    if pic is not None:
                        anim_groups.append([pic.shape_id])

            _apply_slide_transition(slide, "fade")
            if anim_groups:
                _apply_stepwise_entrance_animations(slide, anim_groups)

        buf = io.BytesIO()
        prs.save(buf)
        sanitized = _sanitize_pptx_ooxml_package(buf.getvalue(), slide_count=total, title=pres.title)
        return sanitized, _safe_filename(pres.title, "pptx")


def export_presentation_markdown(pres: PresentationResponse) -> tuple[bytes, str]:
    """Export the high-density, source-grounded Markdown PPT outline (.md)."""
    md_text = (pres.outline_markdown or "").strip() or render_presentation_markdown(pres)
    return md_text.encode("utf-8"), _safe_filename(f"{pres.title}_PPT大纲", "md")


def _inline_md_html(text: str) -> str:
    """Safely convert **bold**, `code`, and inline $math$ into clean HTML spans for 16:9 PDF export."""
    clean = _clean_xml_text(text)
    out: list[str] = []
    pos = 0
    for m in _INLINE_TOKEN_RE.finditer(clean):
        if m.start() > pos:
            out.append(html.escape(clean[pos : m.start()]))
        tok = m.group(0)
        if tok.startswith("**") and tok.endswith("**"):
            out.append(f"<strong>{html.escape(tok[2:-2])}</strong>")
        elif tok.startswith("`") and tok.endswith("`"):
            out.append(f'<code class="ic">{html.escape(tok[1:-1])}</code>')
        elif tok.startswith("$") and tok.endswith("$"):
            out.append(f'<span class="im">{html.escape(_pretty_inline_latex(tok[1:-1]))}</span>')
        pos = m.end()
    if pos < len(clean):
        out.append(html.escape(clean[pos:]))
    return "".join(out)


def _render_card_html(c: SlideCard, ci: int, *, horizontal: bool = False) -> str:
    pts_html = (
        "<ul class=\"card-pts\">" + "".join(f"<li>{_inline_md_html(p)}</li>" for p in c.points[:3] if p.strip()) + "</ul>"
        if c.points
        else ""
    )
    hl_html = f'<div class="card-hl">{_inline_md_html(c.highlight)}</div>' if c.highlight.strip() else ""
    if horizontal:
        extra = " · ".join(p.strip() for p in c.points[:2] if p.strip())
        desc = f"{c.body.strip()} {extra}".strip() if extra else c.body.strip()
        return (
            f'<div class="card h-banner">'
            f'<span class="h-num">{ci + 1:02d}</span>'
            f'<div class="h-main"><h3>{_inline_md_html(c.title)}</h3><p>{_inline_md_html(desc)}</p></div>'
            + (f'<div class="h-hl">{_inline_md_html(c.highlight)}</div>' if c.highlight.strip() else "")
            + "</div>"
        )
    return (
        f'<div class="card concept-card">'
        f'<div class="card-head-band"><span class="card-tag">{html.escape(c.tag or f"0{ci+1}")}</span>'
        f'<h3>{_inline_md_html(c.title)}</h3></div>'
        f'<div class="card-body-zone"><p>{_inline_md_html(c.body)}</p>{pts_html}</div>'
        f"{hl_html}</div>"
    )


def _build_slides_print_html(
    pres: PresentationResponse, rendered_visuals: dict[str, Path], visual_pages: set[int]
) -> str:
    pal = _THEME_PALETTES.get(pres.theme, _THEME_PALETTES["academic_blue"])

    def _img_data_uri(p: Path | None) -> str:
        if not p or not p.exists():
            return ""
        b64 = base64.b64encode(p.read_bytes()).decode("ascii")
        return f"data:image/png;base64,{b64}"

    sections: list[str] = []
    total = len(pres.slides)
    for idx, s in enumerate(pres.slides, 1):
        vis_path = rendered_visuals.get(f"vis_{idx}")
        vis_uri = _img_data_uri(vis_path)
        eq_uri = _img_data_uri(rendered_visuals.get(f"eq_{idx}"))
        if s.layout == "cover":
            sections.append(
                f'<section class="slide slide-cover">'
                f'<div class="cover-side-band"></div><div class="cover-side"></div>'
                f'<span class="eyebrow cover-eye">{html.escape(s.section_tag or "课程精讲与自测")}</span>'
                f'<h1>{html.escape(s.title)}</h1>'
                + (f'<div class="cover-sub-box"><p class="cover-sub">{html.escape(s.subtitle)}</p></div>' if s.subtitle else "")
                + f'<div class="cover-foot">ExamNotebook Forge · 共 {total} 页教学演示文稿</div>'
                f"</section>"
            )
            continue

        if s.layout == "section_divider":
            sections.append(
                f'<section class="slide slide-divider">'
                f'<div class="div-side">{idx:02d}</div>'
                f'<div class="div-no">{html.escape(s.section_tag or f"PART {idx:02d}")}</div>'
                f'<div class="div-bar"></div>'
                f'<h1>{html.escape(s.title)}</h1>'
                f'<p class="cover-sub">{html.escape(s.subtitle)}</p>'
                f'<div class="div-num">{idx:02d} / {total:02d}</div>'
                f"</section>"
            )
            continue

        body_html = ""
        if s.layout == "quiz_check" and s.quiz and s.quiz.question:
            qz = s.quiz
            opts_html = "".join(f'<div class="opt-card">{_inline_md_html(o)}</div>' for o in qz.options[:4])
            body_html = (
                f'<div class="quiz-wrap">'
                f'<div class="quiz-q">{_inline_md_html(qz.question)}</div>'
                + (f'<div class="quiz-opts">{opts_html}</div>' if opts_html else "")
                + f'<div class="quiz-ans"><span class="ans-tag">答案与秒解</span>'
                f'<strong>{_inline_md_html(qz.answer)}</strong>'
                f'<p>{_inline_md_html(qz.explanation)}</p></div>'
                f"</div>"
            )
        elif s.layout == "process_steps" and s.steps:
            st_html = []
            for si, st in enumerate(s.steps[:5]):
                st_html.append(
                    f'<div class="step-col">'
                    f'<div class="step-dot">{html.escape(st.step_no or f"0{si+1}")}</div>'
                    f'<div class="card step-card">'
                    f'<h3>{_inline_md_html(st.title)}</h3>'
                    f'<p>{_inline_md_html(st.detail)}</p>'
                    + (f'<div class="card-hl">{_inline_md_html(st.tag)}</div>' if st.tag.strip() else "")
                    + "</div></div>"
                )
            body_html = f'<div class="steps-track-wrap"><div class="steps-line"></div><div class="steps-row">{"".join(st_html)}</div></div>'
        elif s.layout == "two_column" and (s.left_column or s.right_column):
            cols_html = []
            for col in (s.left_column, s.right_column):
                if not col:
                    continue
                pts = "".join(f"<li>{_inline_md_html(p)}</li>" for p in col.points)
                cols_html.append(f'<div class="card col-card"><div class="card-head-band"><h3>{html.escape(col.heading)}</h3></div><ul>{pts}</ul></div>')
            body_html = f'<div class="two-col">{"".join(cols_html)}</div>'
        elif s.layout == "formula_spotlight" and (eq_uri or s.formula_latex.strip()):
            eq_box = f'<img src="{eq_uri}" class="eq-img" alt=""/>' if eq_uri else f'<div class="eq-raw">{html.escape(s.formula_latex)}</div>'
            cards = _cards_from_slide(s)
            c_html = "".join(_render_card_html(c, ci) for ci, c in enumerate(cards[:3]))
            body_html = f'<div class="formula-wrap"><div class="card eq-hero">{eq_box}</div><div class="cards-grid cols-{max(1, min(3, len(cards)))}">{c_html}</div></div>'
        elif s.layout == "metric_cards" and s.metrics:
            cards_m = "".join(
                f'<div class="card metric"><div class="m-label">{html.escape(m.label)}</div>'
                f'<div class="m-val">{html.escape(m.value)}</div>'
                f'<div class="m-det">{_inline_md_html(m.detail)}</div></div>'
                for m in s.metrics[:4]
            )
            extra = "".join(f"<li>{_inline_md_html(b)}</li>" for b in s.bullets[:2])
            body_html = f'<div class="metrics-grid">{cards_m}</div>' + (f'<ul class="compact-list">{extra}</ul>' if extra else "")
        elif s.layout == "table_compare" and s.table:
            ths = "".join(f"<th>{html.escape(h)}</th>" for h in s.table.headers)
            trs = "".join(
                "<tr>" + "".join(f"<td>{_inline_md_html(c)}</td>" for c in r) + "</tr>"
                for r in s.table.rows
            )
            body_html = f'<table class="slide-table"><thead><tr>{ths}</tr></thead><tbody>{trs}</tbody></table>'
        elif vis_uri:
            visual_pages.add(idx)
            aspect = _image_aspect_ratio(vis_path)
            if s.visual_kind != "chart" and aspect >= 2.05:
                ins_cards = _cards_from_slide(s)[:4]
                ins_html = "".join(
                    f'<div class="card mini-ins"><h3><span class="mini-no">{html.escape(c.tag or f"0{ci+1}")}</span> {_inline_md_html(c.title)}</h3><p>{_inline_md_html(c.body)}</p></div>'
                    for ci, c in enumerate(ins_cards)
                )
                body_html = (
                    f'<div class="pano-visual-wrap">'
                    f'<div class="card pano-vis-card"><img src="{vis_uri}" alt=""/></div>'
                    f'<div class="pano-ins-row">{ins_html}</div></div>'
                )
            else:
                pts = "".join(f"<li>{_inline_md_html(b)}</li>" for b in s.bullets[:4])
                if s.layout == "diagram_focus":
                    body_html = (
                        f'<div class="split-visual is-diagram-first">'
                        f'<div class="card vis-card"><img src="{vis_uri}" alt=""/></div>'
                        f'<div class="card col-card"><div class="card-head-band"><h3>核心图解要点</h3></div><ul>{pts}</ul></div></div>'
                    )
                else:
                    body_html = (
                        f'<div class="split-visual">'
                        f'<div class="card col-card"><ul>{pts}</ul></div>'
                        f'<div class="card vis-card"><img src="{vis_uri}" alt=""/></div></div>'
                    )
        elif s.layout in ("agenda", "summary") and len(_cards_from_slide(s)) >= 2:
            cards = _cards_from_slide(s)[:4]
            hero_tag = "MAP" if s.layout == "agenda" else "SUM"
            hero_title = "本讲核心脉络" if s.layout == "agenda" else "考前复盘清单"
            hero_desc = s.subtitle or f"共拆解 {len(cards)} 大模块，循序渐进建立体系认知。"
            b_html = "".join(_render_card_html(c, ci, horizontal=True) for ci, c in enumerate(cards))
            body_html = (
                f'<div class="hero-stack-split">'
                f'<div class="hero-anchor"><div class="hero-tag">{hero_tag}</div><h3>{hero_title}</h3><p>{html.escape(hero_desc)}</p></div>'
                f'<div class="h-banner-stack">{b_html}</div></div>'
            )
        else:
            cards = _cards_from_slide(s)
            if len(cards) >= 2:
                if len(cards) in (2, 3) and not _cards_are_rich(cards):
                    b_html = "".join(_render_card_html(c, ci, horizontal=True) for ci, c in enumerate(cards))
                    body_html = f'<div class="h-banner-stack">{b_html}</div>'
                else:
                    cls = "cols-2" if len(cards) in (2, 4) else "cols-3"
                    c_html = "".join(_render_card_html(c, ci) for ci, c in enumerate(cards[:4]))
                    body_html = f'<div class="cards-grid {cls}">{c_html}</div>'
            else:
                pts = "".join(f"<li>{_inline_md_html(b)}</li>" for b in s.bullets[:6])
                body_html = f'<div class="card main-card"><ul>{pts}</ul></div>'

        takeaway_html = (
            f'<div class="takeaway-bar"><strong>核心提示：</strong>{_inline_md_html(s.takeaway)}</div>'
            if s.takeaway.strip() and s.layout != "quiz_check"
            else ""
        )
        eyebrow = s.section_tag.strip() or f"SECTION {idx:02d}"
        pct = round(100 * idx / max(1, total))
        sections.append(
            f'<section class="slide">'
            f'<div class="top-bar"></div>'
            f'<header class="slide-head"><span class="eyebrow">{html.escape(eyebrow)}</span>'
            f'<h2>{html.escape(s.title)}</h2>'
            + (f'<p>{html.escape(s.subtitle)}</p>' if s.subtitle else "")
            + f"</header>"
            f'<div class="slide-body">{body_html}</div>'
            f"{takeaway_html}"
            f'<footer class="slide-foot"><span>{html.escape(pres.title)}</span>'
            f'<div class="foot-right"><div class="prog-track"><div class="prog-fill" style="width:{pct}%"></div></div>'
            f'<span class="num">{idx:02d} / {total:02d}</span></div></footer>'
            f"</section>"
        )

    return f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8"/>
<style>
  @page {{ size: 13.3333in 7.5in; margin: 0; }}
  * {{ box-sizing: border-box; }}
  body {{ margin: 0; font-family: "Microsoft YaHei", "PingFang SC", "Noto Sans CJK SC", "Segoe UI", sans-serif; background: {pal["bg"]}; color: {pal["text"]}; }}
  .slide {{ width: 1280px; height: 720px; position: relative; padding: 24px 54px 18px; display: flex; flex-direction: column; page-break-after: always; overflow: hidden; background: {pal["bg"]}; }}
  .top-bar {{ position: absolute; top: 0; left: 0; right: 0; height: 6px; background: {pal["accent"]}; }}
  .slide-cover, .slide-divider {{ background: {pal["cover_bg"]}; color: {pal["cover_text"]}; justify-content: center; padding: 64px 86px; }}
  .cover-side-band {{ position: absolute; top: 0; right: 120px; bottom: 0; width: 130px; background: {pal["cover_band"]}; }}
  .cover-side {{ position: absolute; top: 0; right: 0; bottom: 0; width: 120px; background: {pal["accent"]}; }}
  .eyebrow {{ display: inline-block; width: fit-content; padding: 3px 12px; border-radius: 999px; font-size: 12px; font-weight: 700; background: {pal["accent_soft"]}; color: {pal["accent"]}; margin-bottom: 6px; }}
  .cover-eye {{ background: {pal["cover_accent"]}; color: #fff; margin-bottom: 18px; }}
  .slide-cover h1, .slide-divider h1 {{ font-size: 46px; line-height: 1.22; margin: 0 0 18px; max-width: 860px; position: relative; z-index: 1; }}
  .cover-sub-box {{ background: {pal["cover_band"]}; border-left: 6px solid {pal["cover_accent"]}; padding: 14px 20px; border-radius: 10px; max-width: 820px; position: relative; z-index: 1; }}
  .cover-sub {{ font-size: 19px; color: {pal["cover_sub"]}; margin: 0; line-height: 1.48; }}
  .cover-foot {{ position: absolute; bottom: 32px; left: 86px; font-size: 14px; color: {pal["cover_sub"]}; }}
  .div-side {{ position: absolute; top: 0; right: 0; bottom: 0; width: 290px; background: {pal["cover_band"]}; display: flex; align-items: center; justify-content: center; font-size: 112px; font-weight: 900; color: {pal["cover_accent"]}; opacity: 0.72; }}
  .div-no {{ font-size: 52px; font-weight: 800; color: {pal["cover_accent"]}; margin-bottom: 10px; }}
  .div-bar {{ width: 96px; height: 6px; background: {pal["cover_accent"]}; border-radius: 999px; margin-bottom: 20px; }}
  .div-num {{ position: absolute; bottom: 30px; right: 54px; font-size: 14px; color: {pal["cover_sub"]}; font-weight: 700; z-index: 2; }}
  .slide-head {{ border-bottom: 1px solid {pal["border"]}; padding-bottom: 8px; }}
  .slide-head h2 {{ font-size: 27px; margin: 0; line-height: 1.24; }}
  .slide-head p {{ font-size: 14px; color: {pal["muted"]}; margin: 4px 0 0; }}
  .slide-body {{ flex: 1; display: flex; flex-direction: column; justify-content: center; margin-top: 14px; min-height: 0; }}
  .card {{ background: {pal["card"]}; border: 1px solid {pal["border"]}; border-radius: 12px; padding: 16px 20px; }}
  .card h3 {{ margin: 0 0 8px; color: {pal["text"]}; font-size: 17px; }}
  .card p {{ margin: 0; font-size: 14px; line-height: 1.54; color: {pal["muted"]}; }}
  .card ul {{ margin: 0; padding-left: 20px; font-size: 15px; line-height: 1.6; }}
  .card li {{ margin-bottom: 8px; }}
  .card-head-band {{ background: {pal["card_alt"]}; margin: -16px -20px 12px; padding: 12px 18px; border-bottom: 1px solid {pal["border"]}; border-radius: 11px 11px 0 0; }}
  .card-head-band h3 {{ margin: 4px 0 0; color: {pal["accent"]}; font-size: 17px; }}
  .cards-grid {{ display: grid; gap: 18px; align-items: stretch; }}
  .cards-grid.cols-2 {{ grid-template-columns: 1fr 1fr; }}
  .cards-grid.cols-3 {{ grid-template-columns: repeat(3, 1fr); }}
  .concept-card {{ border-top: 5px solid {pal["accent"]}; display: flex; flex-direction: column; justify-content: space-between; }}
  .card-body-zone {{ flex: 1; display: flex; flex-direction: column; gap: 8px; }}
  .card-pts {{ margin: 4px 0 0; padding-left: 18px; font-size: 13.5px; line-height: 1.5; color: {pal["text"]}; }}
  .card-pts li {{ margin-bottom: 5px; }}
  .card-hl {{ margin-top: 12px; padding: 6px 12px; border-radius: 8px; background: {pal["highlight_bg"]}; color: {pal["accent"]}; font-size: 12.5px; font-weight: 700; border: 1px solid {pal["accent_soft"]}; }}
  .card-tag {{ display: inline-block; width: fit-content; padding: 2px 10px; border-radius: 999px; font-size: 11px; font-weight: 700; background: {pal["accent_soft"]}; color: {pal["accent"]}; }}
  .hero-stack-split {{ display: grid; grid-template-columns: 340px 1fr; gap: 22px; align-items: center; }}
  .hero-anchor {{ background: {pal["cover_bg"]}; color: {pal["cover_text"]}; border-radius: 14px; padding: 28px 24px; border-top: 6px solid {pal["cover_accent"]}; min-height: 350px; display: flex; flex-direction: column; justify-content: center; gap: 12px; }}
  .hero-tag {{ font-size: 38px; font-weight: 900; color: {pal["cover_accent"]}; line-height: 1; }}
  .hero-anchor h3 {{ margin: 0; font-size: 22px; color: {pal["cover_text"]}; }}
  .hero-anchor p {{ margin: 0; font-size: 14px; line-height: 1.6; color: {pal["cover_sub"]}; }}
  .h-banner-stack {{ display: flex; flex-direction: column; gap: 12px; }}
  .h-banner {{ display: flex; align-items: center; gap: 16px; border-left: 5px solid {pal["accent"]}; padding: 13px 18px; }}
  .h-num {{ width: 40px; height: 40px; border-radius: 999px; background: {pal["accent"]}; color: #fff; font-weight: 800; font-size: 14px; display: flex; align-items: center; justify-content: center; flex-shrink: 0; }}
  .h-main {{ flex: 1; min-width: 0; }}
  .h-main h3 {{ margin: 0 0 4px; font-size: 16px; color: {pal["text"]}; }}
  .h-main p {{ margin: 0; font-size: 13.5px; color: {pal["muted"]}; line-height: 1.45; }}
  .h-hl {{ flex-shrink: 0; max-width: 190px; padding: 6px 12px; border-radius: 8px; background: {pal["highlight_bg"]}; color: {pal["accent"]}; font-size: 12px; font-weight: 700; text-align: center; border: 1px solid {pal["accent_soft"]}; }}
  .steps-track-wrap {{ position: relative; padding-top: 4px; }}
  .steps-line {{ position: absolute; top: 22px; left: 8%; right: 8%; height: 4px; background: {pal["accent_soft"]}; border-radius: 999px; }}
  .steps-row {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(180px, 1fr)); gap: 16px; position: relative; z-index: 1; }}
  .step-col {{ display: flex; flex-direction: column; align-items: center; gap: 12px; }}
  .step-dot {{ width: 42px; height: 42px; border-radius: 999px; background: {pal["accent"]}; color: #fff; font-weight: 800; font-size: 14px; display: flex; align-items: center; justify-content: center; }}
  .step-card {{ width: 100%; border-top: 5px solid {pal["accent"]}; display: flex; flex-direction: column; justify-content: space-between; gap: 8px; flex: 1; }}
  .two-col {{ display: grid; grid-template-columns: 1fr 1fr; gap: 22px; align-items: stretch; }}
  .col-card {{ border-top: 5px solid {pal["accent"]}; }}
  .metrics-grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 18px; }}
  .metric {{ border-top: 5px solid {pal["accent"]}; }}
  .metric .m-label {{ font-size: 13.5px; color: {pal["muted"]}; font-weight: 600; }}
  .metric .m-val {{ font-size: 30px; font-weight: 800; color: {pal["accent"]}; margin: 8px 0; }}
  .slide-table {{ width: 100%; border-collapse: collapse; font-size: 14.5px; background: {pal["card"]}; border-radius: 10px; overflow: hidden; }}
  .slide-table th {{ background: {pal["accent"]}; color: #fff; padding: 11px 14px; text-align: left; }}
  .slide-table td {{ padding: 10px 14px; border-top: 1px solid {pal["border"]}; }}
  .slide-table tr:nth-child(even) td {{ background: {pal["card_alt"]}; }}
  .split-visual {{ display: grid; grid-template-columns: 1fr 1.2fr; gap: 20px; align-items: stretch; }}
  .split-visual.is-diagram-first {{ grid-template-columns: 1.48fr 1fr; }}
  .vis-card {{ display: flex; align-items: center; justify-content: center; overflow: hidden; min-height: 360px; }}
  .vis-card img {{ max-width: 100%; max-height: 380px; object-fit: contain; }}
  .pano-visual-wrap {{ display: flex; flex-direction: column; gap: 14px; }}
  .pano-vis-card {{ display: flex; align-items: center; justify-content: center; padding: 12px 18px; max-height: 225px; overflow: hidden; }}
  .pano-vis-card img {{ max-width: 100%; max-height: 200px; object-fit: contain; }}
  .pano-ins-row {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 14px; }}
  .mini-ins {{ border-top: 4px solid {pal["accent"]}; padding: 12px 15px; }}
  .mini-ins h3 {{ font-size: 14.5px; margin: 0 0 6px; }}
  .mini-no {{ color: {pal["accent"]}; margin-right: 4px; }}
  .mini-ins p {{ font-size: 13px; }}
  .formula-wrap {{ display: flex; flex-direction: column; gap: 14px; }}
  .eq-hero {{ text-align: center; border-left: 6px solid {pal["accent"]}; }}
  .eq-img {{ max-height: 105px; max-width: 90%; }}
  .quiz-wrap {{ display: flex; flex-direction: column; gap: 12px; }}
  .quiz-q {{ background: {pal["card"]}; border: 2px solid {pal["accent"]}; border-radius: 12px; padding: 14px 20px; font-size: 17px; font-weight: 700; }}
  .quiz-opts {{ display: grid; grid-template-columns: 1fr 1fr; gap: 12px; }}
  .opt-card {{ background: {pal["card"]}; border: 1px solid {pal["border"]}; border-radius: 10px; padding: 11px 16px; font-size: 14.5px; }}
  .quiz-ans {{ background: {pal["success_soft"]}; border: 1.5px solid {pal["success"]}; border-radius: 12px; padding: 12px 18px; }}
  .ans-tag {{ display: inline-block; padding: 2px 10px; border-radius: 999px; background: {pal["success"]}; color: #fff; font-size: 12px; font-weight: 700; margin-right: 10px; }}
  .quiz-ans p {{ margin: 6px 0 0; font-size: 13.5px; }}
  .takeaway-bar {{ margin-top: 10px; padding: 9px 16px; border-radius: 9px; background: {pal["accent_soft"]}; border-left: 5px solid {pal["accent"]}; font-size: 13.5px; }}
  .slide-foot {{ display: flex; justify-content: space-between; align-items: center; font-size: 12px; color: {pal["muted"]}; padding-top: 8px; }}
  .foot-right {{ display: flex; align-items: center; gap: 12px; }}
  .prog-track {{ width: 180px; height: 5px; border-radius: 999px; background: {pal["border"]}; overflow: hidden; }}
  .prog-fill {{ height: 100%; background: {pal["accent"]}; }}
  code.ic {{ font-family: "Consolas", monospace; background: {pal["accent_soft"]}; color: {pal["accent"]}; padding: 1px 5px; border-radius: 4px; font-size: 0.92em; }}
  .im {{ color: {pal["accent"]}; font-weight: 600; }}
</style>
</head>
<body>
{"".join(sections)}
</body>
</html>"""


def _compile_slides_typst_fallback(pres: PresentationResponse) -> bytes:
    """Zero-browser pure Typst 16:9 presentation handout fallback."""
    def _esc(s: str) -> str:
        return s.replace("\\", "\\\\").replace("#", "\\#").replace("$", "\\$").replace("[", "\\[").replace("]", "\\]")

    parts = [
        '#set page(width: 13.333in, height: 7.5in, margin: (x: 0.7in, y: 0.6in))',
        '#set text(font: ("Microsoft YaHei", "Source Han Sans SC", "Noto Sans CJK SC", "Segoe UI"), size: 15pt)',
    ]
    for idx, s in enumerate(pres.slides, 1):
        if idx > 1:
            parts.append("#pagebreak()")
        parts.append(f"== {_esc(s.title)}")
        if s.subtitle:
            parts.append(f"_{_esc(s.subtitle)}_")
        for c in s.cards:
            parts.append(f"- *{_esc(c.title)}*：{_esc(c.body)}")
            for p in c.points:
                parts.append(f"  - {_esc(p)}")
        for st in s.steps:
            parts.append(f"- [{_esc(st.step_no)}] *{_esc(st.title)}*：{_esc(st.detail)}")
        for b in s.bullets:
            parts.append(f"- {_esc(b)}")
        if s.quiz and s.quiz.question:
            parts.append(f"*随堂自测*：{_esc(s.quiz.question)}")
            for o in s.quiz.options:
                parts.append(f"  - {_esc(o)}")
            parts.append(f"*答案*：{_esc(s.quiz.answer)} — {_esc(s.quiz.explanation)}")
        if s.speaker_notes:
            parts.append(f"#v(10pt)\n#text(size: 11pt, fill: luma(100))[讲稿备注：{_esc(s.speaker_notes)}]")
    src = "\n\n".join(parts)
    return bytes(typst.compile(src.encode("utf-8")))


def export_presentation_pdf(
    pres: PresentationResponse, *, visual_pages: set[int] | None = None
) -> tuple[bytes, str]:
    """Export 16:9 HD presentation PDF via offline headless Chromium (Typst fallback if unavailable)."""
    pal = _THEME_PALETTES.get(pres.theme, _THEME_PALETTES["academic_blue"])
    with tempfile.TemporaryDirectory(prefix="forge_ppt_pdf_") as tmp_dir:
        tmp = Path(tmp_dir)
        specs: list[VisualBlockSpec] = []
        for idx, s in enumerate(pres.slides, 1):
            if s.visual_kind != "none" and s.visual_code.strip():
                code = sanitize_svg_markup(s.visual_code) if s.visual_kind == "svg" else s.visual_code
                if code:
                    is_chart = s.visual_kind == "chart"
                    specs.append(
                        VisualBlockSpec(
                            id=f"vis_{idx}",
                            kind=s.visual_kind,  # type: ignore[arg-type]
                            code=code,
                            width=840 if is_chart else 980,
                            height=470 if is_chart else 460,
                            background=pal["card"],
                            color=pal["text"],
                            accent=pal["accent"],
                            accent_soft=pal["accent_soft"],
                        )
                    )
            if s.formula_latex.strip():
                specs.append(
                    VisualBlockSpec(
                        id=f"eq_{idx}",
                        kind="formula",
                        code=s.formula_latex.strip(),
                        width=860,
                        height=150,
                        background=pal["card"],
                        color=pal["text"],
                        accent=pal["accent"],
                        accent_soft=pal["accent_soft"],
                    )
                )
        rendered = rasterize_visual_blocks(specs, tmp) if specs else {}
        embedded: set[int] = set()
        html_doc = _build_slides_print_html(pres, rendered, embedded)
        pdf_bytes = render_html_to_slides_pdf(html_doc)
        if pdf_bytes and pdf_bytes.startswith(b"%PDF-"):
            if visual_pages is not None:
                visual_pages.update(embedded)
            return pdf_bytes, _safe_filename(pres.title, "pdf")
    return _compile_slides_typst_fallback(pres), _safe_filename(pres.title, "pdf")
