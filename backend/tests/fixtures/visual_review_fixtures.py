"""Synthetic geometry-driven PPTX/DOCX fixtures for per-turn visual review verification.

Kept separate from ``multimodal_fixtures.py`` to avoid overlap with coordinator changes.
Every target image conveys its answer strictly through visual geometry (rising trend
line or directional arrows between colored shapes) with zero readable text inside the
image pixels, proving semantic visual review carries the actual verified image bytes.
"""

from __future__ import annotations

import hashlib
import io
import json
import sys
import zipfile
from pathlib import Path

from PIL import Image, ImageDraw


def render_upward_trend_chart_png(width: int = 720, height: int = 420) -> bytes:
    """Render a clean text-free raster line/bar trend chart rising sharply left-to-right."""
    img = Image.new("RGB", (width, height), (255, 255, 255))
    draw = ImageDraw.Draw(img)

    # Axes (dark gray)
    draw.line([(80, 350), (660, 350)], fill=(55, 65, 81), width=4)
    draw.line([(80, 50), (80, 350)], fill=(55, 65, 81), width=4)

    # Horizontal grid lines
    for y in (110, 170, 230, 290):
        draw.line([(84, y), (656, y)], fill=(229, 231, 235), width=2)

    # Ascending bars (soft teal) + strong upward green polyline
    points = [(150, 310), (300, 250), (450, 175), (600, 90)]
    for x, y in points:
        draw.rectangle([x - 28, y, x + 28, 348], fill=(167, 243, 208), outline=(16, 185, 129), width=2)
    draw.line(points, fill=(5, 150, 105), width=7)
    for x, y in points:
        draw.ellipse([x - 10, y - 10, x + 10, y + 10], fill=(4, 120, 87))

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def render_arrow_topology_png(width: int = 760, height: int = 320) -> bytes:
    """Render a text-free three-node flow diagram: blue circle -> amber diamond -> green square."""
    img = Image.new("RGB", (width, height), (255, 255, 255))
    draw = ImageDraw.Draw(img)

    # Left node: blue circle
    draw.ellipse([60, 110, 160, 210], fill=(59, 130, 246), outline=(30, 64, 175), width=4)

    # Arrow 1: left -> center (pointing right)
    draw.line([(170, 160), (295, 160)], fill=(17, 24, 39), width=7)
    draw.polygon([(315, 160), (288, 144), (288, 176)], fill=(17, 24, 39))

    # Center node: amber diamond
    draw.polygon([(380, 105), (440, 160), (380, 215), (320, 160)], fill=(245, 158, 11), outline=(180, 83, 9), width=4)

    # Arrow 2: center -> right (pointing right)
    draw.line([(450, 160), (575, 160)], fill=(17, 24, 39), width=7)
    draw.polygon([(595, 160), (568, 144), (568, 176)], fill=(17, 24, 39))

    # Right node: green square
    draw.rectangle([600, 110, 700, 210], fill=(16, 185, 129), outline=(6, 95, 70), width=4)

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def render_unrelated_geometric_png(
    color: tuple[int, int, int] = (239, 68, 68), width: int = 360, height: int = 240
) -> bytes:
    """Render a distinct unrelated non-blank geometric image for negative isolation tests."""
    img = Image.new("RGB", (width, height), (255, 255, 255))
    draw = ImageDraw.Draw(img)
    draw.polygon([(180, 30), (320, 210), (40, 210)], fill=color, outline=(31, 41, 55), width=4)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def build_visual_trend_pptx_bytes() -> tuple[bytes, bytes, bytes]:
    """Return ``(pptx_bytes, slide2_trend_png, slide3_unrelated_png)``.

    - Slide 1: text-only introduction (no images).
    - Slide 2: heading + text + embedded text-free upward trend chart screenshot.
    - Slide 3: unrelated appendix slide with a distinct red-triangle image.
    """
    trend_png = render_upward_trend_chart_png()
    unrelated_png = render_unrelated_geometric_png((239, 68, 68))

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "[Content_Types].xml",
            """<?xml version="1.0" encoding="UTF-8"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
  <Default Extension="xml" ContentType="application/xml"/>
  <Default Extension="png" ContentType="image/png"/>
  <Override PartName="/ppt/presentation.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml"/>
  <Override PartName="/ppt/slides/slide1.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.slide+xml"/>
  <Override PartName="/ppt/slides/slide2.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.slide+xml"/>
  <Override PartName="/ppt/slides/slide3.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.slide+xml"/>
</Types>""",
        )
        zf.writestr(
            "_rels/.rels",
            """<?xml version="1.0" encoding="UTF-8"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="ppt/presentation.xml"/>
</Relationships>""",
        )
        zf.writestr(
            "ppt/presentation.xml",
            """<?xml version="1.0" encoding="UTF-8"?>
<p:presentation xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"
                xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
  <p:sldIdLst>
    <p:sldId id="256" r:id="rId1"/>
    <p:sldId id="257" r:id="rId2"/>
    <p:sldId id="258" r:id="rId3"/>
  </p:sldIdLst>
</p:presentation>""",
        )
        zf.writestr(
            "ppt/_rels/presentation.xml.rels",
            """<?xml version="1.0" encoding="UTF-8"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slide" Target="slides/slide1.xml"/>
  <Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slide" Target="slides/slide2.xml"/>
  <Relationship Id="rId3" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slide" Target="slides/slide3.xml"/>
</Relationships>""",
        )
        # Slide 1: pure text (no images)
        zf.writestr(
            "ppt/slides/slide1.xml",
            """<?xml version="1.0" encoding="UTF-8"?>
<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"
       xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">
  <p:cSld>
    <p:spTree>
      <p:sp>
        <p:nvSpPr><p:cNvPr id="2" name="Title 1"/><p:cNvSpPr/><p:nvPr><p:ph type="title"/></p:nvPr></p:nvSpPr>
        <p:txBody><a:bodyPr/><a:p><a:r><a:t>第一章 课程导论与考核说明</a:t></a:r></a:p></p:txBody>
      </p:sp>
      <p:sp>
        <p:nvSpPr><p:cNvPr id="3" name="Body 1"/><p:cNvSpPr/><p:nvPr/></p:nvSpPr>
        <p:txBody><a:bodyPr/><a:p><a:r><a:t>本页仅介绍平时作业占比与期末考试时间，不包含任何图表或图片。</a:t></a:r></a:p></p:txBody>
      </p:sp>
    </p:spTree>
  </p:cSld>
</p:sld>""",
        )
        # Slide 2: quarterly revenue raster trend chart (text-free image!)
        zf.writestr(
            "ppt/slides/slide2.xml",
            """<?xml version="1.0" encoding="UTF-8"?>
<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"
       xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"
       xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
  <p:cSld>
    <p:spTree>
      <p:sp>
        <p:nvSpPr><p:cNvPr id="2" name="Title 2"/><p:cNvSpPr/><p:nvPr><p:ph type="title"/></p:nvPr></p:nvSpPr>
        <p:txBody><a:bodyPr/><a:p><a:r><a:t>季度营收折线走势截图</a:t></a:r></a:p></p:txBody>
      </p:sp>
      <p:sp>
        <p:nvSpPr><p:cNvPr id="3" name="Body 2"/><p:cNvSpPr/><p:nvPr/></p:nvSpPr>
        <p:txBody><a:bodyPr/><a:p><a:r><a:t>该季度营收曲线以纯截图形式粘贴，文字层不记载方向，需观察折线几何形态判断走势。</a:t></a:r></a:p></p:txBody>
      </p:sp>
      <p:pic>
        <p:nvPicPr>
          <p:cNvPr id="4" name="Picture 1" descr="图 1：季度营收走势截图"/>
          <p:cNvPicPr/>
          <p:nvPr/>
        </p:nvPicPr>
        <p:blipFill><a:blip r:embed="rIdImgTrend"/></p:blipFill>
        <p:spPr/>
      </p:pic>
    </p:spTree>
  </p:cSld>
</p:sld>""",
        )
        zf.writestr(
            "ppt/slides/_rels/slide2.xml.rels",
            """<?xml version="1.0" encoding="UTF-8"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rIdImgTrend" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" Target="../media/image1.png"/>
</Relationships>""",
        )
        # Slide 3: unrelated appendix image
        zf.writestr(
            "ppt/slides/slide3.xml",
            """<?xml version="1.0" encoding="UTF-8"?>
<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"
       xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"
       xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
  <p:cSld>
    <p:spTree>
      <p:sp>
        <p:nvSpPr><p:cNvPr id="2" name="Title 3"/><p:cNvSpPr/><p:nvPr><p:ph type="title"/></p:nvPr></p:nvSpPr>
        <p:txBody><a:bodyPr/><a:p><a:r><a:t>附录 实验室机房位置</a:t></a:r></a:p></p:txBody>
      </p:sp>
      <p:pic>
        <p:nvPicPr>
          <p:cNvPr id="4" name="Picture 2" descr="附录图：机房平面标识"/>
          <p:cNvPicPr/>
          <p:nvPr/>
        </p:nvPicPr>
        <p:blipFill><a:blip r:embed="rIdImgAppendix"/></p:blipFill>
        <p:spPr/>
      </p:pic>
    </p:spTree>
  </p:cSld>
</p:sld>""",
        )
        zf.writestr(
            "ppt/slides/_rels/slide3.xml.rels",
            """<?xml version="1.0" encoding="UTF-8"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rIdImgAppendix" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" Target="../media/image2.png"/>
</Relationships>""",
        )
        zf.writestr("ppt/media/image1.png", trend_png)
        zf.writestr("ppt/media/image2.png", unrelated_png)

    return buf.getvalue(), trend_png, unrelated_png


def build_visual_arrow_docx_bytes() -> tuple[bytes, bytes, bytes]:
    """Return ``(docx_bytes, arrow_png, distant_unrelated_png)``.

    - Block 1 (Heading1): 風控审批流转说明
    - Block 2 (Paragraph): mentions wind-control order approval stages without stating arrow order
    - Block 3 (Paragraph with embedded arrow-only PNG, generic alt name so nearby heading/caption connects it)
    - Block 4 (Caption): 图 2：风控审核箭头流向示意图
    - Blocks 5-7: unrelated filler paragraphs
    - Block 8: distant unrelated embedded image (purple triangle)
    """
    arrow_png = render_arrow_topology_png()
    unrelated_png = render_unrelated_geometric_png((139, 92, 246))

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "[Content_Types].xml",
            """<?xml version="1.0" encoding="UTF-8"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
  <Default Extension="xml" ContentType="application/xml"/>
  <Default Extension="png" ContentType="image/png"/>
  <Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>
</Types>""",
        )
        zf.writestr(
            "_rels/.rels",
            """<?xml version="1.0" encoding="UTF-8"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>
</Relationships>""",
        )
        zf.writestr(
            "word/document.xml",
            """<?xml version="1.0" encoding="UTF-8"?>
<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"
            xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"
            xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"
            xmlns:pic="http://schemas.openxmlformats.org/drawingml/2006/picture"
            xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
  <w:body>
    <w:p>
      <w:pPr><w:pStyle w:val="Heading1"/></w:pPr>
      <w:r><w:t>第二章 订单风控审核拓扑</w:t></w:r>
    </w:p>
    <w:p>
      <w:r><w:t>系统使用三类几何节点标识订单风控状态，具体有向箭头流转方向仅绘制在下方示意图原图中。</w:t></w:r>
    </w:p>
    <w:p>
      <w:r>
        <w:drawing>
          <wp:inline>
            <wp:docPr id="1" name="Picture 1" descr="图 2：风控审核箭头流向示意图"/>
            <a:graphic>
              <a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/picture">
                <pic:pic>
                  <pic:blipFill><a:blip r:embed="rIdArrow"/></pic:blipFill>
                </pic:pic>
              </a:graphicData>
            </a:graphic>
          </wp:inline>
        </w:drawing>
      </w:r>
    </w:p>
    <w:p>
      <w:pPr><w:pStyle w:val="Caption"/></w:pPr>
      <w:r><w:t>图 2：风控审核箭头流向示意图</w:t></w:r>
    </w:p>
    <w:p>
      <w:pPr><w:pStyle w:val="Heading1"/></w:pPr>
      <w:r><w:t>第三章 参考文献与致谢</w:t></w:r>
    </w:p>
    <w:p><w:r><w:t>本章仅列出课程补充阅读书目。</w:t></w:r></w:p>
    <w:p><w:r><w:t>书目一：统计学导论。书目二：实验设计方法。</w:t></w:r></w:p>
    <w:p>
      <w:r>
        <w:drawing>
          <wp:inline>
            <wp:docPr id="2" name="Picture 2" descr="附录徽标示意"/>
            <a:graphic>
              <a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/picture">
                <pic:pic>
                  <pic:blipFill><a:blip r:embed="rIdDistant"/></pic:blipFill>
                </pic:pic>
              </a:graphicData>
            </a:graphic>
          </wp:inline>
        </w:drawing>
      </w:r>
    </w:p>
  </w:body>
</w:document>""",
        )
        zf.writestr(
            "word/_rels/document.xml.rels",
            """<?xml version="1.0" encoding="UTF-8"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rIdArrow" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" Target="media/image1.png"/>
  <Relationship Id="rIdDistant" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" Target="media/image2.png"/>
</Relationships>""",
        )
        zf.writestr("word/media/image1.png", arrow_png)
        zf.writestr("word/media/image2.png", unrelated_png)

    return buf.getvalue(), arrow_png, unrelated_png


def write_visual_review_fixtures(output_dir: Path) -> dict[str, str]:
    output_dir.mkdir(parents=True, exist_ok=True)
    pptx_bytes, trend_png, _ = build_visual_trend_pptx_bytes()
    docx_bytes, arrow_png, _ = build_visual_arrow_docx_bytes()

    pptx_path = output_dir / "季度营收走势.pptx"
    docx_path = output_dir / "风控审核拓扑.docx"
    pptx_path.write_bytes(pptx_bytes)
    docx_path.write_bytes(docx_bytes)
    return {
        "pptx": str(pptx_path),
        "docx": str(docx_path),
        "pptx_trend_sha256": hashlib.sha256(trend_png).hexdigest(),
        "docx_arrow_sha256": hashlib.sha256(arrow_png).hexdigest(),
    }


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if len(sys.argv) != 2:
        raise SystemExit("Usage: python -m backend.tests.fixtures.visual_review_fixtures <out_dir>")
    print(json.dumps(write_visual_review_fixtures(Path(sys.argv[1])), ensure_ascii=False))
