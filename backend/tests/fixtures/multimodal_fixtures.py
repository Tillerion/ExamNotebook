"""Deterministic synthetic multimodal fixtures (PPTX, DOCX, scanned PDF, legacy DOC/PPT)."""

from __future__ import annotations

import io
import json
import sys
import zipfile
from pathlib import Path

import pypdf
from PIL import Image, ImageDraw, ImageFont

_WINDOWS_CJK_FONTS = (
    r"C:\Windows\Fonts\msyh.ttc",
    r"C:\Windows\Fonts\simhei.ttf",
    r"C:\Windows\Fonts\simsun.ttc",
)


def _load_cjk_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for candidate in _WINDOWS_CJK_FONTS:
        if Path(candidate).is_file():
            return ImageFont.truetype(candidate, size)
    return ImageFont.load_default()


def render_text_png(
    lines: list[str],
    *,
    width: int = 960,
    height: int = 380,
    font_size: int = 34,
    accent_bar: tuple[int, int, int] = (20, 92, 82),
) -> bytes:
    """Render clean high-contrast synthetic Chinese/English/numeric text onto a PNG."""
    img = Image.new("RGB", (width, height), (255, 255, 255))
    draw = ImageDraw.Draw(img)
    draw.rectangle((0, 0, width, 16), fill=accent_bar)
    draw.rectangle((14, 24, width - 14, height - 14), outline=(180, 192, 188), width=2)
    font = _load_cjk_font(font_size)
    y = 48
    for line in lines:
        draw.text((40, y), line, fill=(18, 26, 24), font=font)
        y += int(font_size * 1.9)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def build_scanned_and_mixed_pdf_bytes() -> bytes:
    """Build a genuine 2-page PDF: page 1 has a text layer; page 2 is a pure image scan."""
    # Page 1: real PDF text layer
    page1_objects = [
        b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n",
        b"2 0 obj\n<< /Type /Pages /Kids [4 0 R] /Count 1 >>\nendobj\n",
        b"3 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>\nendobj\n",
        b"4 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
        b"/Resources << /Font << /F1 3 0 R >> >> /Contents 5 0 R >>\nendobj\n",
    ]
    stream = (
        b"BT /F1 14 Tf 72 720 Td "
        b"(Page 1 text layer: Consumer surplus measures buyer net benefit.) Tj ET\n"
    )
    page1_objects.append(
        f"5 0 obj\n<< /Length {len(stream)} >>\nstream\n".encode("ascii")
        + stream
        + b"endstream\nendobj\n"
    )
    p1_raw = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = [0]
    for obj in page1_objects:
        offsets.append(len(p1_raw))
        p1_raw.extend(obj)
    xref = len(p1_raw)
    p1_raw.extend(f"xref\n0 {len(offsets)}\n0000000000 65535 f \n".encode("ascii"))
    for off in offsets[1:]:
        p1_raw.extend(f"{off:010d} 00000 n \n".encode("ascii"))
    p1_raw.extend(
        f"trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode(
            "ascii"
        )
    )

    # Page 2: pure rasterized scan image with ZERO PDF text operators
    scan_png = render_text_png(
        [
            "扫描教材第二页：边际替代率递减规律",
            "无差异曲线斜率绝对值随消费量增加而下降",
            "实测临界比值为 2.75，样本区间 [0, 10]。",
        ],
        width=1020,
        height=420,
        font_size=34,
        accent_bar=(160, 74, 34),
    )
    scan_pdf_buf = io.BytesIO()
    with Image.open(io.BytesIO(scan_png)) as im:
        im.convert("RGB").save(scan_pdf_buf, format="PDF", resolution=150.0)
    scan_pdf_buf.seek(0)

    writer = pypdf.PdfWriter()
    p1_reader = pypdf.PdfReader(io.BytesIO(bytes(p1_raw)))
    p2_reader = pypdf.PdfReader(scan_pdf_buf)
    writer.add_page(p1_reader.pages[0])
    writer.add_page(p2_reader.pages[0])
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def build_rich_pptx_bytes(
    *,
    external_url: str = "http://127.0.0.1:1/must-never-fetch.png",
) -> tuple[bytes, bytes]:
    """Build a genuine 3-slide PPTX with text/table, editable OOXML chart, and embedded PNG.

    Returns ``(pptx_bytes, embedded_png_bytes)``.
    Also includes an external linked image relationship and an embedded SVG part
    so tests can verify external links are never fetched and SVG is never served.
    """
    embedded_png = render_text_png(
        [
            "实验三截图：梯度下降参数记录",
            "初始学习率 0.05，总收敛轮次 420 次",
            "最终验证损失 0.18，测试准确率 94.6%",
        ],
        width=980,
        height=380,
        font_size=34,
        accent_bar=(44, 103, 201),
    )

    chart1_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<c:chartSpace xmlns:c="http://schemas.openxmlformats.org/drawingml/2006/chart" '
        'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        "<c:chart>"
        "<c:title><c:tx><c:rich><a:bodyPr/><a:lstStyle/>"
        "<a:p><a:r><a:t>2026年各季度实验经费统计</a:t></a:r></a:p>"
        "</c:rich></c:tx></c:title>"
        "<c:plotArea>"
        "<c:barChart>"
        '<c:barDir val="col"/><c:grouping val="clustered"/>'
        "<c:ser>"
        '<c:idx val="0"/><c:order val="0"/>'
        "<c:tx><c:strRef><c:strCache><c:ptCount val=\"1\"/>"
        '<c:pt idx="0"><c:v>华东实验室</c:v></c:pt>'
        "</c:strCache></c:strRef></c:tx>"
        "<c:cat><c:strRef><c:strCache><c:ptCount val=\"4\"/>"
        '<c:pt idx="0"><c:v>Q1</c:v></c:pt>'
        '<c:pt idx="1"><c:v>Q2</c:v></c:pt>'
        '<c:pt idx="2"><c:v>Q3</c:v></c:pt>'
        '<c:pt idx="3"><c:v>Q4</c:v></c:pt>'
        "</c:strCache></c:strRef></c:cat>"
        "<c:val><c:numRef><c:numCache>"
        '<c:formatCode>0.0"万元"</c:formatCode>'
        '<c:ptCount val="4"/>'
        '<c:pt idx="0"><c:v>128.5</c:v></c:pt>'
        '<c:pt idx="1"><c:v>156.2</c:v></c:pt>'
        '<c:pt idx="2"><c:v>189.0</c:v></c:pt>'
        '<c:pt idx="3"><c:v>214.8</c:v></c:pt>'
        "</c:numCache></c:numRef></c:val>"
        "</c:ser>"
        "<c:ser>"
        '<c:idx val="1"/><c:order val="1"/>'
        "<c:tx><c:strRef><c:strCache><c:ptCount val=\"1\"/>"
        '<c:pt idx="0"><c:v>华北实验室</c:v></c:pt>'
        "</c:strCache></c:strRef></c:tx>"
        "<c:cat><c:strRef><c:strCache><c:ptCount val=\"4\"/>"
        '<c:pt idx="0"><c:v>Q1</c:v></c:pt>'
        '<c:pt idx="1"><c:v>Q2</c:v></c:pt>'
        '<c:pt idx="2"><c:v>Q3</c:v></c:pt>'
        '<c:pt idx="3"><c:v>Q4</c:v></c:pt>'
        "</c:strCache></c:strRef></c:cat>"
        "<c:val><c:numRef><c:numCache>"
        '<c:formatCode>0.0"万元"</c:formatCode>'
        '<c:ptCount val="4"/>'
        '<c:pt idx="0"><c:v>94.0</c:v></c:pt>'
        '<c:pt idx="1"><c:v>110.5</c:v></c:pt>'
        '<c:pt idx="2"><c:v>126.3</c:v></c:pt>'
        '<c:pt idx="3"><c:v>142.0</c:v></c:pt>'
        "</c:numCache></c:numRef></c:val>"
        "</c:ser>"
        '<c:axId val="11"/><c:axId val="22"/>'
        "</c:barChart>"
        '<c:catAx><c:axId val="11"/><c:title><c:tx><c:rich><a:bodyPr/><a:lstStyle/>'
        "<a:p><a:r><a:t>季度</a:t></a:r></a:p></c:rich></c:tx></c:title></c:catAx>"
        '<c:valAx><c:axId val="22"/><c:numFmt formatCode="0.0&quot;万元&quot;" sourceLinked="0"/>'
        "<c:title><c:tx><c:rich><a:bodyPr/><a:lstStyle/>"
        "<a:p><a:r><a:t>经费（万元）</a:t></a:r></a:p></c:rich></c:tx></c:title></c:valAx>"
        "</c:plotArea>"
        "</c:chart>"
        "</c:chartSpace>"
    )

    slide1_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
        'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
        "<p:cSld><p:spTree>"
        '<p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr>'
        "<p:grpSpPr/>"
        '<p:sp><p:nvSpPr><p:cNvPr id="2" name="SlideTitle"/><p:cNvSpPr/>'
        '<p:nvPr><p:ph type="title"/></p:nvPr></p:nvSpPr>'
        '<p:spPr><a:xfrm><a:off x="457200" y="360000"/><a:ext cx="8229600" cy="914400"/></a:xfrm>'
        '<a:prstGeom prst="rect"><a:avLst/></a:prstGeom></p:spPr>'
        "<p:txBody><a:bodyPr/><a:lstStyle/>"
        "<a:p><a:r><a:t>机器学习课程实验概览</a:t></a:r></a:p>"
        "</p:txBody></p:sp>"
        '<p:graphicFrame><p:nvGraphicFramePr><p:cNvPr id="3" name="课程考核权重表"/>'
        "<p:cNvGraphicFramePr/><p:nvPr/></p:nvGraphicFramePr>"
        '<p:xfrm><a:off x="457200" y="1500000"/><a:ext cx="8000000" cy="2000000"/></p:xfrm>'
        '<a:graphic><a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/table">'
        "<a:tbl><a:tblGrid><a:gridCol w=\"4000000\"/><a:gridCol w=\"4000000\"/></a:tblGrid>"
        "<a:tr h=\"450000\">"
        "<a:tc><a:txBody><a:bodyPr/><a:lstStyle/><a:p><a:r><a:t>考核项目</a:t></a:r></a:p></a:txBody></a:tc>"
        "<a:tc><a:txBody><a:bodyPr/><a:lstStyle/><a:p><a:r><a:t>占比</a:t></a:r></a:p></a:txBody></a:tc>"
        "</a:tr>"
        "<a:tr h=\"450000\">"
        "<a:tc><a:txBody><a:bodyPr/><a:lstStyle/><a:p><a:r><a:t>实验报告</a:t></a:r></a:p></a:txBody></a:tc>"
        "<a:tc><a:txBody><a:bodyPr/><a:lstStyle/><a:p><a:r><a:t>40%</a:t></a:r></a:p></a:txBody></a:tc>"
        "</a:tr>"
        "</a:tbl></a:graphicData></a:graphic></p:graphicFrame>"
        "</p:spTree></p:cSld></p:sld>"
    )

    slide2_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
        'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
        'xmlns:c="http://schemas.openxmlformats.org/drawingml/2006/chart" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        "<p:cSld><p:spTree>"
        '<p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr>'
        "<p:grpSpPr/>"
        '<p:sp><p:nvSpPr><p:cNvPr id="2" name="Title2"/><p:cNvSpPr/>'
        '<p:nvPr><p:ph type="title"/></p:nvPr></p:nvSpPr>'
        '<p:spPr><a:xfrm><a:off x="457200" y="360000"/><a:ext cx="8229600" cy="914400"/></a:xfrm>'
        '<a:prstGeom prst="rect"><a:avLst/></a:prstGeom></p:spPr>'
        "<p:txBody><a:bodyPr/><a:lstStyle/>"
        "<a:p><a:r><a:t>第二页：季度经费原生图表</a:t></a:r></a:p>"
        "</p:txBody></p:sp>"
        '<p:graphicFrame><p:nvGraphicFramePr><p:cNvPr id="4" name="经费柱状图"/>'
        "<p:cNvGraphicFramePr/><p:nvPr/></p:nvGraphicFramePr>"
        '<p:xfrm><a:off x="457200" y="1400000"/><a:ext cx="8000000" cy="4500000"/></p:xfrm>'
        '<a:graphic><a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/chart">'
        '<c:chart r:id="rIdChart1"/>'
        "</a:graphicData></a:graphic></p:graphicFrame>"
        '<p:pic><p:nvPicPr><p:cNvPr id="5" name="ExternalImg"/><p:cNvPicPr/><p:nvPr/></p:nvPicPr>'
        '<p:blipFill><a:blip r:link="rIdExt"/></p:blipFill>'
        '<p:spPr><a:xfrm><a:off x="100" y="100"/><a:ext cx="100" cy="100"/></a:xfrm>'
        '<a:prstGeom prst="rect"><a:avLst/></a:prstGeom></p:spPr></p:pic>'
        "</p:spTree></p:cSld></p:sld>"
    )

    slide3_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
        'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        "<p:cSld><p:spTree>"
        '<p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr>'
        "<p:grpSpPr/>"
        '<p:sp><p:nvSpPr><p:cNvPr id="2" name="Title3"/><p:cNvSpPr/>'
        '<p:nvPr><p:ph type="title"/></p:nvPr></p:nvSpPr>'
        '<p:spPr><a:xfrm><a:off x="457200" y="360000"/><a:ext cx="8229600" cy="914400"/></a:xfrm>'
        '<a:prstGeom prst="rect"><a:avLst/></a:prstGeom></p:spPr>'
        "<p:txBody><a:bodyPr/><a:lstStyle/>"
        "<a:p><a:r><a:t>第三页：优化实验附图</a:t></a:r></a:p>"
        "</p:txBody></p:sp>"
        '<p:pic><p:nvPicPr><p:cNvPr id="6" name="Picture 1" descr="实验三参数面板截图"/>'
        "<p:cNvPicPr/><p:nvPr/></p:nvPicPr>"
        '<p:blipFill><a:blip r:embed="rIdImg1"/><a:stretch><a:fillRect/></a:stretch></p:blipFill>'
        '<p:spPr><a:xfrm><a:off x="457200" y="1400000"/><a:ext cx="7600000" cy="3000000"/></a:xfrm>'
        '<a:prstGeom prst="rect"><a:avLst/></a:prstGeom></p:spPr></p:pic>'
        '<p:pic><p:nvPicPr><p:cNvPr id="7" name="UnsafeVector" descr="不允许的SVG"/>'
        "<p:cNvPicPr/><p:nvPr/></p:nvPicPr>"
        '<p:blipFill><a:blip r:embed="rIdSvg1"/></p:blipFill>'
        '<p:spPr><a:xfrm><a:off x="457200" y="4500000"/><a:ext cx="914400" cy="914400"/></a:xfrm>'
        '<a:prstGeom prst="rect"><a:avLst/></a:prstGeom></p:spPr></p:pic>'
        "</p:spTree></p:cSld></p:sld>"
    )

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "[Content_Types].xml",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Default Extension="png" ContentType="image/png"/>'
            '<Default Extension="svg" ContentType="image/svg+xml"/>'
            '<Override PartName="/ppt/presentation.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml"/>'
            '<Override PartName="/ppt/slides/slide1.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.slide+xml"/>'
            '<Override PartName="/ppt/slides/slide2.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.slide+xml"/>'
            '<Override PartName="/ppt/slides/slide3.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.slide+xml"/>'
            '<Override PartName="/ppt/charts/chart1.xml" ContentType="application/vnd.openxmlformats-officedocument.drawingml.chart+xml"/>'
            "</Types>",
        )
        zf.writestr(
            "_rels/.rels",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="ppt/presentation.xml"/>'
            "</Relationships>",
        )
        zf.writestr(
            "ppt/_rels/presentation.xml.rels",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rIdS1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slide" Target="slides/slide1.xml"/>'
            '<Relationship Id="rIdS2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slide" Target="slides/slide2.xml"/>'
            '<Relationship Id="rIdS3" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slide" Target="slides/slide3.xml"/>'
            "</Relationships>",
        )
        zf.writestr(
            "ppt/presentation.xml",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<p:presentation xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            "<p:sldIdLst>"
            '<p:sldId id="256" r:id="rIdS1"/>'
            '<p:sldId id="257" r:id="rIdS2"/>'
            '<p:sldId id="258" r:id="rIdS3"/>'
            "</p:sldIdLst>"
            '<p:sldSz cx="9144000" cy="6858000" type="screen4x3"/>'
            '<p:notesSz cx="6858000" cy="9144000"/>'
            "</p:presentation>",
        )
        zf.writestr("ppt/slides/slide1.xml", slide1_xml)
        zf.writestr("ppt/slides/slide2.xml", slide2_xml)
        zf.writestr("ppt/slides/slide3.xml", slide3_xml)
        zf.writestr(
            "ppt/slides/_rels/slide2.xml.rels",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rIdChart1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/chart" Target="../charts/chart1.xml"/>'
            f'<Relationship Id="rIdExt" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" Target="{external_url}" TargetMode="External"/>'
            "</Relationships>",
        )
        zf.writestr(
            "ppt/slides/_rels/slide3.xml.rels",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rIdImg1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" Target="../media/image1.png"/>'
            '<Relationship Id="rIdSvg1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" Target="../media/unsafe.svg"/>'
            "</Relationships>",
        )
        zf.writestr("ppt/charts/chart1.xml", chart1_xml)
        zf.writestr("ppt/media/image1.png", embedded_png)
        zf.writestr(
            "ppt/media/unsafe.svg",
            b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>',
        )
    return buf.getvalue(), embedded_png


def build_rich_docx_bytes(
    *,
    external_url: str = "http://127.0.0.1:1/must-never-fetch-docx.png",
) -> tuple[bytes, bytes]:
    """Build a genuine DOCX with heading, paragraph, table, embedded PNG, and caption.

    Returns ``(docx_bytes, embedded_png_bytes)``.
    """
    embedded_png = render_text_png(
        [
            "回归残差诊断图：样本容量 360 组",
            "调整判定系数 0.87，方差膨胀因子 1.62",
            "残差近似服从均值为零的正态分布。",
        ],
        width=980,
        height=380,
        font_size=34,
        accent_bar=(125, 62, 168),
    )

    document_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
        'xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing" '
        'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
        'xmlns:pic="http://schemas.openxmlformats.org/drawingml/2006/picture">'
        "<w:body>"
        '<w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr>'
        "<w:r><w:t>第一章 多元线性回归诊断</w:t></w:r></w:p>"
        "<w:p><w:r><w:t>回归建模完成后，需要重点检查多重共线性与残差同方差假设。</w:t></w:r></w:p>"
        "<w:tbl>"
        "<w:tr><w:tc><w:p><w:r><w:t>诊断指标</w:t></w:r></w:p></w:tc>"
        "<w:tc><w:p><w:r><w:t>参考阈值</w:t></w:r></w:p></w:tc></w:tr>"
        "<w:tr><w:tc><w:p><w:r><w:t>VIF 方差膨胀因子</w:t></w:r></w:p></w:tc>"
        "<w:tc><w:p><w:r><w:t>小于 10</w:t></w:r></w:p></w:tc></w:tr>"
        "</w:tbl>"
        "<w:p><w:r><w:drawing><wp:inline>"
        '<wp:extent cx="4572000" cy="1828800"/>'
        '<wp:docPr id="1" name="Picture 1" descr="回归残差散点诊断图"/>'
        '<a:graphic><a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/picture">'
        '<pic:pic><pic:nvPicPr><pic:cNvPr id="0" name="Picture 1" descr="回归残差散点诊断图"/><pic:cNvPicPr/></pic:nvPicPr>'
        '<pic:blipFill><a:blip r:embed="rIdImg1"/><a:stretch><a:fillRect/></a:stretch></pic:blipFill>'
        '<pic:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="4572000" cy="1828800"/></a:xfrm>'
        '<a:prstGeom prst="rect"><a:avLst/></a:prstGeom></pic:spPr>'
        "</pic:pic></a:graphicData></a:graphic></wp:inline></w:drawing></w:r></w:p>"
        '<w:p><w:pPr><w:pStyle w:val="Caption"/></w:pPr>'
        "<w:r><w:t>图 1：回归残差与共线性诊断示意图</w:t></w:r></w:p>"
        "<w:p><w:r><w:drawing><wp:inline>"
        '<wp:extent cx="914400" cy="914400"/><wp:docPr id="2" name="ExtLink"/>'
        '<a:graphic><a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/picture">'
        '<pic:pic><pic:nvPicPr><pic:cNvPr id="1" name="ExtLink"/><pic:cNvPicPr/></pic:nvPicPr>'
        '<pic:blipFill><a:blip r:link="rIdExt"/></pic:blipFill>'
        '<pic:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="914400" cy="914400"/></a:xfrm>'
        '<a:prstGeom prst="rect"><a:avLst/></a:prstGeom></pic:spPr>'
        "</pic:pic></a:graphicData></a:graphic></wp:inline></w:drawing></w:r></w:p>"
        "</w:body></w:document>"
    )

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "[Content_Types].xml",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Default Extension="png" ContentType="image/png"/>'
            '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
            "</Types>",
        )
        zf.writestr(
            "_rels/.rels",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>'
            "</Relationships>",
        )
        zf.writestr(
            "word/_rels/document.xml.rels",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rIdImg1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" Target="media/diagram1.png"/>'
            f'<Relationship Id="rIdExt" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" Target="{external_url}" TargetMode="External"/>'
            "</Relationships>",
        )
        zf.writestr("word/document.xml", document_xml)
        zf.writestr("word/media/diagram1.png", embedded_png)
    return buf.getvalue(), embedded_png


def write_fixture_bundle(out_dir: Path) -> dict[str, str]:
    """Write synthetic multimodal fixtures into ``out_dir`` for browser E2E checks."""
    out_dir.mkdir(parents=True, exist_ok=True)
    pptx_bytes, _ = build_rich_pptx_bytes()
    docx_bytes, _ = build_rich_docx_bytes()
    scanned_pdf_bytes = build_scanned_and_mixed_pdf_bytes()

    # Import legacy OLE2 DOC/PPT builders without duplicating binary sector assembly
    from backend.tests.test_workspace_sources import _make_doc, _make_ppt

    files = {
        "pptx": out_dir / "实验经费与优化.pptx",
        "docx": out_dir / "回归诊断报告.docx",
        "scanned_pdf": out_dir / "边际替代率扫描件.pdf",
        "legacy_doc": out_dir / "旧版讲义.doc",
        "legacy_ppt": out_dir / "旧版演示.ppt",
    }
    files["pptx"].write_bytes(pptx_bytes)
    files["docx"].write_bytes(docx_bytes)
    files["scanned_pdf"].write_bytes(scanned_pdf_bytes)
    files["legacy_doc"].write_bytes(_make_doc())
    files["legacy_ppt"].write_bytes(_make_ppt())
    return {k: str(v) for k, v in files.items()}


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("usage: python -m backend.tests.fixtures.multimodal_fixtures <out_dir>")
    result = write_fixture_bundle(Path(sys.argv[1]))
    print(json.dumps(result, ensure_ascii=True))
