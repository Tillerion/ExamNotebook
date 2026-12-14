"""Tests for Typst publication-grade exam paper PDF compilation and export API."""

from __future__ import annotations

import json
from pathlib import Path
import unicodedata

from fastapi.testclient import TestClient
import pypdfium2 as pdfium
import pytest

from backend.app import app
from backend.workspace.db import WorkspaceManager, utc_now
from backend.workspace.forge.typst_compiler import (
    compile_exam_paper_pdf,
    compile_exam_paper_pdf_with_meta,
    latex_to_typst_math,
    sanitize_svg_for_typst,
)


def test_smart_whitespace_paginates_only_subjective_questions_and_keeps_stems_together():
    exam = "# 数学模拟卷\n\n## 一、选择题：每小题 4 分\n\n1. 客观题。\n\nA. 甲\nB. 乙\n"
    exam += "\n## 二、解答题：每小题 12 分\n"
    for number in range(2, 8):
        exam += f"\n{number}.（12 分）题干编号 Q{number}。\n\n（1）求函数的最值。\n\n（2）尾问编号 END{number}。\n"
    exam += "\n## 参考答案\n\n2. 答案：这是参考答案 TESTKEY。\n"

    def pages(level, mode="auto", answer_mode="blank_plus_key"):
        data, fallback = compile_exam_paper_pdf_with_meta(
            "数学模拟卷",
            exam,
            exam_style="standard",
            answer_mode=answer_mode,
            mode=mode,
            smart_whitespace=level,
        )
        assert fallback == "none"
        with pdfium.PdfDocument(data) as document:
            return [page.get_textpage().get_text_range() for page in document]

    compact, standard, roomy = (pages(level) for level in ("off", "standard", "roomy"))
    assert len(compact) < len(standard) < len(roomy)
    counts = [sum(f"Q{number}" in page for number in range(2, 8)) for page in standard]
    assert sum(counts) == 6 and max(counts) in (2, 3)
    assert all(sum(f"Q{number}" in page for number in range(2, 8)) <= 2 for page in roomy)
    for page in standard + roomy:
        for number in range(2, 8):
            assert (f"Q{number}" in page) == (f"END{number}" in page)

    assert "TESTKEY" in "".join(standard)
    student = pages("standard", mode="student", answer_mode="teacher_annotated")
    assert "TESTKEY" not in "".join(student)
    assert len(student) >= 3
    assert pages("roomy", answer_mode="teacher_annotated") == pages("off", answer_mode="teacher_annotated")


def test_smart_whitespace_allows_an_oversized_stem_to_flow_without_clipping():
    exam = "# 数学模拟卷\n\n## 一、解答题\n\n1.（16 分）STEMSTART\n\n"
    exam += "\n\n".join(f"{i:02d}材料数据说明：这是一段需要完整保留的题干文字。" for i in range(1, 65))
    exam += "\n\n（1）ENDOFSTEM\n\n2.（8 分）NEXTQUESTION"
    data, fallback = compile_exam_paper_pdf_with_meta(
        "数学模拟卷", exam, exam_style="standard", smart_whitespace="roomy",
    )
    assert fallback == "none"
    with pdfium.PdfDocument(data) as document:
        page_texts = [page.get_textpage().get_text_range() for page in document]
    assert len(page_texts) >= 2
    assert "STEMSTART" in page_texts[0]
    assert "ENDOFSTEM" in "".join(page_texts[1:])
    assert "NEXTQUESTION" in page_texts[-1]


def test_standard_whitespace_packs_typical_three_part_questions_on_the_same_page():
    exam = "# 模拟试卷\n\n## 一、解答题\n\n" + "\n".join(
        f"{number}.（16 分）题干 Q{number}，已知 $x^2+2x+1$。\n\n"
        "（1）求最值。\n\n（2）化简方程。\n\n"
        f"（3）写出完整推导 END{number}。\n"
        for number in range(1, 7)
    )
    for whitespace, expected_pages in (("standard", 3), ("roomy", 6)):
        data, fallback = compile_exam_paper_pdf_with_meta(
            "模拟试卷", exam, exam_style="standard", mode="student", smart_whitespace=whitespace,
        )
        assert fallback == "none"
        with pdfium.PdfDocument(data) as document:
            assert len(document) == expected_pages
            for page in document:
                content = page.get_textpage().get_text_range()
                for number in range(1, 7):
                    assert (f"Q{number}" in content) == (f"END{number}" in content)


def test_exam_images_span_long_questions_and_skip_numbered_notices():
    from backend.workspace.forge.exam_selection import exam_pdf_selection_layout, extract_exam_questions, render_exam_question_images
    from backend.workspace.forge.models import ExamQuestionSelection, ForgeAssetResponse

    markdown = "# 模拟试卷\n\n注意事项：\n\n1. 请检查页码。\n\n2. 请规范书写。\n\n## 一、解答题\n\n1.（16 分）长题 START。\n\n"
    markdown += "\n\n".join(f"材料 {row} 中的 $\u03b1$ 指标见右栏。" for row in range(75))
    markdown += "\n\n（1）说明模型 END。\n\n2.（12 分）下一道题。\n\n## 参考答案\n\n1. 答案：教师用解答。"
    asset = ForgeAssetResponse(id="test-multi-page", notebook_id="test-notebook", kind="exam_paper", title="模拟试卷",
                               content_markdown=markdown, config={"exam_style": "standard"}, generation_mode="llm",
                               difficulty="default", meta={}, source_ids=[], conversation_ids=[],
                               created_at="2026-12-04", updated_at="2026-12-04", revision=1)
    questions = extract_exam_questions(markdown)
    assert [q.id for q in questions] == ["q1-1", "q2-1"]
    assert "检查页码" not in questions[0].stem and "END" in questions[0].stem
    _, positions = exam_pdf_selection_layout(asset, "student", "standard")
    assert positions["q1-1"]["end"]["page"] > positions["q1-1"]["start"]["page"]
    selection = ExamQuestionSelection(asset_id=asset.id, revision=1, question_ids=["q1-1"], screenshots=True)
    images = render_exam_question_images(asset, questions[:1], selection)
    assert len(images) >= 2 and all("第 1 题" in image.label for image in images)


SAMPLE_EXAM_MD = """# 微观经济学 · 全真模拟卷

**考试时长**：120 分钟　｜　**满分**：100 分　｜　**难度**：期末标准

姓名：＿＿＿＿＿＿　　学号：＿＿＿＿＿＿＿＿　　班级：＿＿＿＿＿＿

| 题号 | 一、单选 | 二、计算 | 三、解答 | 总分 |
| --- | :---: | :---: | :---: | :---: |
| 满分 | 20 | 30 | 50 | 100 |
| 得分 | | | | |

## 一、单项选择题（本大题共 2 小题，每小题 4 分，共 8 分）

1. 在某一价格处，若需求价格弹性的绝对值为 $0.5$，小幅降价会使销售总收益（　）。
A. 增加
B. 减少
C. 不变
D. 无法确定

> **参考答案**：B
> **解析与得分点**：由于 $|E_d| = 0.5 < 1$，需求缺乏弹性，降价导致总收益 $TR = P \\cdot Q$ 减少。

2. 消费者均衡的一阶条件为 $\\dfrac{MU_x}{P_x} = \\dfrac{MU_y}{P_y}$，其中边际替代率满足 $MRS_{xy} = \\frac{P_x}{P_y}$。

## 二、解答与作图题（2 题 × 10 分，共 20 分）

1. 商品 $X$ 降价，其他价格和名义收入不变。作图说明正常品的替代效应和收入效应。

**答案**：新预算线绕 $Y$ 轴截点向外转，原最优点 $A$ 到补偿点 $B$ 为替代效应，$B$ 到新最优点 $C$ 为收入效应，满足 $X_A < X_B < X_C$。

$$
\\begin{aligned}
P_x X + P_y Y &= I \\\\
MRS_{xy} &= \\frac{MU_x}{MU_y} = \\frac{P_x}{P_y}
\\end{aligned}
$$

```svg
<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 360 220">
  <script>alert("xss")</script>
  <line x1="40" y1="185" x2="330" y2="185" stroke="#1e293b" stroke-width="1.5"/>
  <line x1="40" y1="185" x2="40" y2="25" stroke="#1e293b" stroke-width="1.5"/>
  <line x1="40" y1="55" x2="215" y2="185" stroke="#1e3a8a" stroke-width="1.4"/>
  <line x1="40" y1="55" x2="305" y2="185" stroke="#1e3a8a" stroke-width="1.6"/>
  <path d="M 85 62 Q 145 145 270 160" fill="none" stroke="#1e3a8a" stroke-width="2"/>
  <text x="322" y="202" font-family="Times New Roman" font-style="italic" font-size="13">X</text>
  <text x="24" y="34" font-family="Times New Roman" font-style="italic" font-size="13">Y</text>
</svg>
```
"""


def test_latex_to_typst_math_handles_economics_and_fractions():
    import typst

    res = latex_to_typst_math(r"\dfrac{MU_x}{P_x} = \frac{MU_y}{P_y}, \; |E_d| = 0.5")
    assert "frac(" in res
    assert "0.5" in res
    assert typst.compile(f"$ {res} $".encode("utf-8")).startswith(b"%PDF-")

    # Regression for #4/#5: \lvert / \rvert and adjacent \times\frac must convert cleanly without leaks
    elasticity = latex_to_typst_math(r"\lvert e_d \rvert = \frac{10}{25}\times\frac{10}{4} = 1")
    assert "lvert" not in elasticity
    assert "rvert" not in elasticity
    assert "timesfrac" not in elasticity
    assert "frac(10, 25)" in elasticity
    assert "times" in elasticity
    assert typst.compile(f"$ {elasticity} $".encode("utf-8")).startswith(b"%PDF-")

    # Bare Chinese inside math stays quoted as intact CJK text
    cjk_res = latex_to_typst_math(r"总收益 = P \times Q")
    assert '"总收益"' in cjk_res
    assert typst.compile(f"$ {cjk_res} $".encode("utf-8")).startswith(b"%PDF-")

    cases_res = latex_to_typst_math(r"\begin{cases} 1, & x > 0 \\ 0, & x \le 0 \end{cases}")
    assert cases_res.startswith("cases(")
    assert "<=" in cases_res
    assert typst.compile(f"$ {cases_res} $".encode("utf-8")).startswith(b"%PDF-")


def test_sanitize_svg_strips_script_and_handlers():
    cleaned = sanitize_svg_for_typst(
        '<svg viewBox="0 0 10 10" onclick="evil()"><script>bad()</script><rect width="5" height="5"/></svg>'
    )
    assert cleaned is not None
    assert "<script" not in cleaned
    assert "onclick" not in cleaned
    assert 'xmlns="http://www.w3.org/2000/svg"' in cleaned


def test_compile_exam_paper_pdf_renders_chinese_math_table_and_svg():
    pdf_bytes = compile_exam_paper_pdf(
        "微观经济学 · 全真模拟卷",
        SAMPLE_EXAM_MD,
        exam_style="standard",
        answer_mode="teacher_annotated",
        mode="teacher",
    )
    assert pdf_bytes.startswith(b"%PDF-")
    assert len(pdf_bytes) > 8000

    doc = pdfium.PdfDocument(pdf_bytes)
    try:
        assert len(doc) >= 1
        all_text = "\n".join(doc[idx].get_textpage().get_text_range() for idx in range(len(doc)))
        assert "微观经济学" in all_text
        assert "单项选择题" in all_text
        assert "0.5" in all_text
        assert "答案" in all_text
        # Render page 1 to verify graphics/SVG rasterize cleanly
        bitmap = doc[0].render(scale=1.0)
        assert bitmap.width > 400 and bitmap.height > 600
    finally:
        doc.close()

    # Student mode hides teacher answer callouts AND trailing answer equations/SVGs
    student_pdf = compile_exam_paper_pdf(
        "微观经济学 · 全真模拟卷",
        SAMPLE_EXAM_MD,
        exam_style="standard",
        answer_mode="teacher_annotated",
        mode="student",
    )
    sdoc = pdfium.PdfDocument(student_pdf)
    try:
        stext = "\n".join(sdoc[idx].get_textpage().get_text_range() for idx in range(len(sdoc)))
        assert "单项选择题" in stext
        assert "参考答案" not in stext
        assert "解析与得分点" not in stext
        assert "新预算线绕" not in stext
        # Standalone answer equation & answer SVG diagram after **答案** must NOT leak into student PDF
        norm_stext = unicodedata.normalize("NFKC", stext)
        assert "消费者均衡的一阶条件为" in norm_stext
        assert "MRS" in norm_stext  # question 2 stem has MRS_xy
        assert "PxX" not in norm_stext.replace(" ", "")
    finally:
        sdoc.close()


def test_student_pdf_strips_trailing_answer_key_and_preserves_stem_figure_and_currency():
    blank_plus_key_md = """# 价格理论 · 全真模拟卷

## 一、计算与作图题（本大题共 2 小题，每小题 10 分，共 20 分）

1. 已知某商品单价 $100$，结合下方题干给定坐标系示意图，求均衡产量。

```svg
<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 260 120">
  <line x1="20" y1="100" x2="220" y2="100" stroke="#1e293b" stroke-width="1.5"/>
  <text x="60" y="60" font-family="Times New Roman" font-size="14">STEM_DIAGRAM_MARKER</text>
</svg>
```

2. 若弹性绝对值为 $0.5$，求收益变动方向。

---

## 参考答案与评分标准

1. 评分专用标记：均衡产量为 $Q^* = 40$。

```svg
<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 260 120">
  <text x="60" y="60" font-family="Times New Roman" font-size="14">ANSWER_DIAGRAM_MARKER</text>
</svg>
```
"""
    # Full mode keeps trailing answer key & currency literal
    full_pdf = compile_exam_paper_pdf(
        "价格理论 · 全真模拟卷",
        blank_plus_key_md,
        exam_style="standard",
        answer_mode="blank_plus_key",
        mode="auto",
    )
    fdoc = pdfium.PdfDocument(full_pdf)
    try:
        ftext = "\n".join(fdoc[i].get_textpage().get_text_range() for i in range(len(fdoc)))
        assert "参考答案与评分标准" in ftext
        assert "评分专用标记" in ftext
        assert "STEM_DIAGRAM_MARKER" in ftext
        assert "ANSWER_DIAGRAM_MARKER" in ftext
        # Currency parity with web mathParser: "单价 $100$" stays literal
        assert "$100$" in ftext
    finally:
        fdoc.close()

    # Student mode removes trailing answer key & answer diagram while keeping stem diagram & both questions
    stu_pdf = compile_exam_paper_pdf(
        "价格理论 · 全真模拟卷",
        blank_plus_key_md,
        exam_style="standard",
        answer_mode="blank_plus_key",
        mode="student",
    )
    sdoc = pdfium.PdfDocument(stu_pdf)
    try:
        stext = "\n".join(sdoc[i].get_textpage().get_text_range() for i in range(len(sdoc)))
        assert "均衡产量" in stext
        assert "弹性绝对值为" in stext
        assert "STEM_DIAGRAM_MARKER" in stext
        assert "$100$" in stext
        assert "参考答案与评分标准" not in stext
        assert "评分专用标记" not in stext
        assert "ANSWER_DIAGRAM_MARKER" not in stext
    finally:
        sdoc.close()


def test_teacher_annotated_student_mode_hides_multiline_answer_blocks_but_keeps_next_question():
    teacher_md = """# 消费者理论 · 教师解析卷

## 一、解答题（2 题 × 10 分，共 20 分）

1. 作图说明正常品价格下降的替代效应与收入效应。

**答案**：第一步分析预算线旋转。

这里是空行后的续段解析内容，学生卷不得出现。

$$
ANSWER\\_EQ\\_MARKER = 123
$$

```svg
<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 260 120">
  <text x="40" y="60" font-family="Times New Roman" font-size="14">ANSWER_ONLY_SVG</text>
</svg>
```

2. 结合题干图形分析完全竞争厂商短期停产点。

```svg
<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 260 120">
  <text x="40" y="60" font-family="Times New Roman" font-size="14">Q2_STEM_SVG</text>
</svg>
```

> **参考答案**：当 $P < AVC$ 时停产。
>
> **解析与得分点**：短期固定成本已沉没。
"""
    stu_pdf = compile_exam_paper_pdf(
        "消费者理论 · 教师解析卷",
        teacher_md,
        exam_style="training",
        answer_mode="teacher_annotated",
        mode="student",
    )
    doc = pdfium.PdfDocument(stu_pdf)
    try:
        text = "\n".join(doc[i].get_textpage().get_text_range() for i in range(len(doc)))
        assert "作图说明正常品价格下降" in text
        assert "完全竞争厂商短期停产点" in text
        assert "Q2_STEM_SVG" in text
        assert "空行后的续段解析内容" not in text
        assert "ANSWER_EQ_MARKER" not in text
        assert "ANSWER_ONLY_SVG" not in text
        assert "短期固定成本已沉没" not in text
    finally:
        doc.close()


def test_teacher_answer_numbered_steps_chinese_dunhao_same_line_currency_and_gradient_svg():
    md = """# 综合边界回归卷

## 一、解答题（2 题 × 10 分，共 20 分）

1. 已知某商品单价 $100$，弹性系数为 $0.5$，请结合题干渐变动图分析均衡变化。

```svg
<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 260 120">
  <defs>
    <linearGradient id="grad" x1="0%" y1="0%" x2="100%" y2="0%">
      <stop offset="0%" stop-color="#1e3a8a"/>
      <stop offset="100%" stop-color="#60a5fa"/>
    </linearGradient>
  </defs>
  <rect x="20" y="20" width="200" height="70" fill="url(#grad)"/>
  <text x="50" y="62" font-family="Times New Roman" font-size="14" fill="#ffffff">GRADIENT_STEM_OK</text>
</svg>
```

> **参考答案**：先说明求解过程。

1. 将价格代入需求函数。
2. 由此求得均衡产量。

$$
314159 = P \\cdot Q
$$

```svg
<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 260 120">
  <text x="40" y="60" font-family="Times New Roman" font-size="14">ANSWERDIAGRAM</text>
</svg>
```

2、下一道题干紧接中文顿号且无空格，求生产者剩余。
"""
    # Check sanitized SVG keeps camelCase linearGradient
    sanitized = sanitize_svg_for_typst(
        '<svg viewBox="0 0 100 50"><defs><linearGradient id="g"><stop offset="0%"/></linearGradient></defs><rect fill="url(#g)" width="50" height="20"/></svg>'
    )
    assert sanitized is not None
    assert "<linearGradient" in sanitized

    # Full PDF: keeps same-line "$100$" literal + renders "0.5" + gradient SVG compiles cleanly
    from backend.workspace.forge.typst_compiler import (
        build_exam_typst_source,
        compile_exam_paper_pdf_with_meta,
    )

    full_pdf, full_fb = compile_exam_paper_pdf_with_meta(
        "综合边界回归卷",
        md,
        exam_style="standard",
        answer_mode="teacher_annotated",
        mode="auto",
    )
    assert full_fb == "none"
    fdoc = pdfium.PdfDocument(full_pdf)
    try:
        ftext = "\n".join(fdoc[i].get_textpage().get_text_range() for i in range(len(fdoc)))
        assert "$100$" in ftext
        assert "0.5" in ftext
        assert "0.5$" not in ftext
        assert "GRADIENT_STEM_OK" in ftext
    finally:
        fdoc.close()

    # Student PDF: strips numbered solution steps (1./2.), answer equation 314159, and ANSWERDIAGRAM,
    # while keeping Q1 stem + gradient stem SVG + Q2 with Chinese dunhao ("2、下一道题干...")
    stu_pdf, stu_fb = compile_exam_paper_pdf_with_meta(
        "综合边界回归卷",
        md,
        exam_style="standard",
        answer_mode="teacher_annotated",
        mode="student",
    )
    assert stu_fb == "none"
    sdoc = pdfium.PdfDocument(stu_pdf)
    try:
        stext = "\n".join(sdoc[i].get_textpage().get_text_range() for i in range(len(sdoc)))
        assert "已知某商品单价 $100$" in stext
        assert "GRADIENT_STEM_OK" in stext
        assert "下一道题干紧接中文顿号且无空格" in stext
        assert "将价格代入需求函数" not in stext
        assert "由此求得均衡产量" not in stext
        assert "314159" not in stext
        assert "ANSWERDIAGRAM" not in stext
    finally:
        sdoc.close()


def test_student_pdf_handles_sandwiched_equation_and_single_step_answer():
    # Edge 1: display equation sandwiched between step 1 and step 2 of Q1's answer, followed by answer SVG and Q2
    sandwiched_md = """# 夹心公式边界卷

## 一、计算题

1. 求市场均衡价格与产量。

> **参考答案**：按步骤求解。

1. 将价格代入需求函数。

$$
b = 314159
$$

2. 由此求得均衡产量。

```svg
<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 220 100">
  <text x="20" y="55" font-family="Times New Roman" font-size="14">ANSWERDIAGRAM</text>
</svg>
```

2、下一道真实题干，求消费者剩余。
"""
    stu1 = compile_exam_paper_pdf(
        "夹心公式边界卷",
        sandwiched_md,
        exam_style="training",
        answer_mode="teacher_annotated",
        mode="student",
    )
    d1 = pdfium.PdfDocument(stu1)
    try:
        t1 = "\n".join(d1[i].get_textpage().get_text_range() for i in range(len(d1)))
        assert "求市场均衡价格与产量" in t1
        assert "下一道真实题干，求消费者剩余" in t1
        assert "将价格代入需求函数" not in t1
        assert "314159" not in t1
        assert "由此求得均衡产量" not in t1
        assert "ANSWERDIAGRAM" not in t1
    finally:
        d1.close()

    # Edge 2: single numbered step in Q1's answer followed immediately by un-scored Q2 (both dunhao & dot!)
    single_step_dunhao_md = """# 单步骤边界卷

## 一、解答题

1. 求市场均衡价格。

> **参考答案**：直接代入。

1. 将价格代入需求函数。

2、下一道真实题干，求消费者剩余。
"""
    stu2 = compile_exam_paper_pdf(
        "单步骤边界卷",
        single_step_dunhao_md,
        exam_style="training",
        answer_mode="teacher_annotated",
        mode="student",
    )
    d2 = pdfium.PdfDocument(stu2)
    try:
        t2 = "\n".join(d2[i].get_textpage().get_text_range() for i in range(len(d2)))
        assert "求市场均衡价格" in t2
        assert "下一道真实题干，求消费者剩余" in t2
        assert "将价格代入需求函数" not in t2
    finally:
        d2.close()

    single_step_dot_md = """# 单步骤同符号边界卷

## 一、解答题

1. 求市场均衡价格。

> **参考答案**：直接代入。

1. 将价格代入需求函数。

2. 下一道同点号真实题干，求生产者剩余。
"""
    stu3 = compile_exam_paper_pdf(
        "单步骤同符号边界卷",
        single_step_dot_md,
        exam_style="training",
        answer_mode="teacher_annotated",
        mode="student",
    )
    d3 = pdfium.PdfDocument(stu3)
    try:
        t3 = "\n".join(d3[i].get_textpage().get_text_range() for i in range(len(d3)))
        assert "求市场均衡价格" in t3
        assert "下一道同点号真实题干，求生产者剩余" in t3
        assert "将价格代入需求函数" not in t3
    finally:
        d3.close()


def test_exam_pdf_endpoint_and_course_isolation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("EXAMNOTEBOOK_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("EXAMNOTEBOOK_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("EXAMNOTEBOOK_WORKSPACE_RESPONSES", "0")
    now = utc_now()

    with TestClient(app, base_url="http://127.0.0.1:8146") as client:
        with app.state.workspace.lease() as store:
            with store.transaction(write=True) as conn:
                conn.execute(
                    "INSERT INTO notebooks (id, title, archived, created_at, updated_at) VALUES (?, ?, 0, ?, ?)",
                    ("nb-a", "微观经济学", now, now),
                )
                conn.execute(
                    "INSERT INTO notebooks (id, title, archived, created_at, updated_at) VALUES (?, ?, 0, ?, ?)",
                    ("nb-b", "线性代数", now, now),
                )
                conn.execute(
                    """
                    INSERT INTO forge_assets (
                        id, notebook_id, kind, title, difficulty, generation_mode,
                        config_json, content_markdown, meta_json,
                        source_ids_json, conversation_ids_json, parent_asset_id,
                        revision, created_at, updated_at
                    ) VALUES (?, ?, 'exam_paper', ?, 'default', 'llm', ?, ?, ?, '[]', '[]', NULL, 1, ?, ?)
                    """,
                    (
                        "exam-1",
                        "nb-a",
                        "微观经济学 · 全真模拟卷",
                        json.dumps({"exam_style": "standard", "answer_mode": "teacher_annotated"}),
                        SAMPLE_EXAM_MD,
                        json.dumps({"model": "gpt-6.2-sol"}),
                        now,
                        now,
                    ),
                )

        resp = client.get("/api/v1/notebooks/nb-a/forge/exams/exam-1/pdf?mode=auto&download=1")
        assert resp.status_code == 200
        assert resp.headers["content-type"] == "application/pdf"
        assert resp.headers.get("x-forge-pdf-engine") == "typst"
        assert "attachment;" in resp.headers.get("content-disposition", "")
        assert resp.content.startswith(b"%PDF-")

        inline_resp = client.get("/api/v1/notebooks/nb-a/forge/exams/exam-1/pdf?mode=student&download=0")
        assert inline_resp.status_code == 200
        assert "inline;" in inline_resp.headers.get("content-disposition", "")
        assert inline_resp.content.startswith(b"%PDF-")

        # Cross-course isolation
        cross = client.get("/api/v1/notebooks/nb-b/forge/exams/exam-1/pdf")
        assert cross.status_code == 404

        # #3 IDM-safe canvas preview stream (path has no `.pdf`, MIME is canvas-stream)
        stream_resp = client.get("/api/v1/notebooks/nb-a/forge/exams/exam-1/preview-stream?mode=auto")
        assert stream_resp.status_code == 200
        assert stream_resp.headers["content-type"] == "application/vnd.examnotebook.canvas-stream"
        assert stream_resp.headers.get("x-examnotebook-preview") == "canvas"
        assert stream_resp.headers.get("x-content-type-options") == "nosniff"
        assert stream_resp.headers.get("x-forge-pdf-engine") == "typst"
        assert "content-disposition" not in stream_resp.headers
        assert stream_resp.content.startswith(b"%PDF-")

        student_path = "/api/v1/notebooks/nb-a/forge/exams/exam-1"
        student_content = client.get(f"{student_path}/student-content")
        student_markdown = student_content.json()["content_markdown"]
        assert student_content.status_code == 200
        assert "参考答案" not in student_markdown and "解析与得分点" not in student_markdown
        assert client.get(student_path.replace("nb-a", "nb-b") + "/student-content").status_code == 404
        compact_pdf = client.get(f"{student_path}/pdf?mode=student&smart_whitespace=off")
        compact_preview = client.get(f"{student_path}/preview-stream?mode=student&smart_whitespace=off")
        assert compact_pdf.content == compact_preview.content
        assert compact_pdf.content != inline_resp.content
        assert client.get(f"{student_path}/pdf?smart_whitespace=unknown").status_code == 422

        # Calling /pdf with X-ExamNotebook-Preview: canvas also yields IDM-safe canvas stream
        hdr_stream = client.get(
            "/api/v1/notebooks/nb-a/forge/exams/exam-1/pdf?mode=student",
            headers={"X-ExamNotebook-Preview": "canvas"},
        )
        assert hdr_stream.status_code == 200
        assert hdr_stream.headers["content-type"] == "application/vnd.examnotebook.canvas-stream"
        assert hdr_stream.content.startswith(b"%PDF-")

        # Cross-course isolation on preview-stream
        cross_stream = client.get("/api/v1/notebooks/nb-b/forge/exams/exam-1/preview-stream")
        assert cross_stream.status_code == 404


def test_publication_grade_cleanup_removes_duplicate_scores_answer_blanks_citations_and_math_leaks():
    from backend.workspace.forge.typst_compiler import (
        build_exam_typst_source,
        compile_exam_paper_pdf_with_meta,
    )

    legacy_md = r"""# 微观经济学 · 模拟训练卷

课程名称：微观经济学 ｜ 总分：100 分 ｜ 建议时长：120 分钟 ｜ 教师解析版

## 一、单项选择题（15 题，每题 2 分，共 30 分）

1.（2 分）用中点法计算，需求价格弧弹性的绝对值是多少？（依据：微观经济学.pdf 第 12 页） 答：____
- A. $\frac{2}{3}$
- B. $1$
- C. $\frac{3}{2}$
- D. $2$

> **参考答案**：B。
> **解析与得分点**：得 $\lvert e_d \rvert = \frac{10}{25}\times\frac{10}{4} = 1$。[依据：讲义 P23]
"""
    pdf_bytes, fb = compile_exam_paper_pdf_with_meta(
        "微观经济学 · 模拟训练卷",
        legacy_md,
        exam_style="training",
        answer_mode="teacher_annotated",
        mode="auto",
    )
    assert fb == "none"
    doc = pdfium.PdfDocument(pdf_bytes)
    try:
        text = "\n".join(doc[i].get_textpage().get_text_range() for i in range(len(doc)))
        assert "（2 分）" not in text
        assert "答：____" not in text
        assert "依据：" not in text
        assert "lvert" not in text
        assert "timesfrac" not in text
        assert "答案" in text
        assert "参考答案" not in text
        assert "解析与得分点" not in text
    finally:
        doc.close()

    # Student mode removes answers and updates subtitle cleanly
    stu_bytes, stu_fb = compile_exam_paper_pdf_with_meta(
        "微观经济学 · 模拟训练卷",
        legacy_md,
        exam_style="training",
        answer_mode="teacher_annotated",
        mode="student",
    )
    assert stu_fb == "none"
    sdoc = pdfium.PdfDocument(stu_bytes)
    try:
        stext = "\n".join(sdoc[i].get_textpage().get_text_range() for i in range(len(sdoc)))
        assert "需求价格弧弹性" in stext
        assert "空白答题卷" in stext
        assert "教师解析版" not in stext
        assert "区间中点" not in stext
        assert "依据：" not in stext
    finally:
        sdoc.close()


def test_svg_css_flattening_prevents_black_blobs_and_dual_track_gaokao_pdfs():
    from backend.workspace.forge.typst_compiler import (
        build_exam_typst_source,
        compile_exam_paper_pdf_with_meta,
    )

    # 1. CSS <style> + class flattening preserves fill="none" & stroke while stripping <style>
    raw_styled_svg = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 260 220">
      <style>
        .base { fill: none; stroke: #163c67; stroke-width: 1.5; }
        .dash { fill: none; stroke: #163c67; stroke-dasharray: 4,3; }
        .curve { fill: none; stroke: #111111; stroke-width: 1.4; }
      </style>
      <polygon class="base" points="40,180 180,180 220,140 80,140"/>
      <line class="dash" x1="80" y1="140" x2="180" y2="180"/>
      <ellipse class="curve" cx="130" cy="110" rx="70" ry="40"/>
      <text x="30" y="190" style="font-style: italic; font-size: 13px; fill: #111111;">A</text>
    </svg>"""
    cleaned = sanitize_svg_for_typst(raw_styled_svg)
    assert cleaned is not None
    assert "<style" not in cleaned
    assert 'fill="none"' in cleaned
    assert 'stroke="#163c67"' in cleaned
    assert 'stroke-dasharray="4,3"' in cleaned
    assert 'font-style="italic"' in cleaned

    # 2. Malicious CSS @import or external url still stripped/blocked safely
    evil_svg = """<svg viewBox="0 0 100 100"><style>@import url(https://evil.test/x.css); .a{fill:red}</style><rect class="a" width="10" height="10"/></svg>"""
    cleaned_evil = sanitize_svg_for_typst(evil_svg)
    assert cleaned_evil is not None
    assert "evil.test" not in cleaned_evil
    assert "@import" not in cleaned_evil

    # 3. Dual-track math exam markdown: training (Source Han Serif + #163c67/#235a90) vs standard (pure B&W Gaokao, no 绝密★启用前)
    math_md = f"""绝密★启用前

# 2026 年新高考数学模拟卷

数学 · 考试时长 120 分钟 · 全卷 150 分

注意事项：
1. 答卷前，考生务必将自己的姓名、准考证号填写在答题卡上。
2. 回答选择题时，选出每小题答案后，用铅笔把答题卡上对应题目的答案标号涂黑。

## 一、单项选择题（本题共 2 小题，每小题 5 分，共 10 分）

1. 样本数据 $6, 8, 4, 5, 12$ 的中位数为
A. $5$
B. $6$
C. $8$
D. $9$

## 二、多项选择题（本题共 1 小题，每小题 6 分，共 6 分）

*全部选对得 6 分，部分选对得部分分，有选错的得 0 分。*

2. 已知函数 $f(x) = x - \\ln x$，则下列结论正确的是
A. $f(x)$ 在区间 $(0, 1)$ 上单调递减
B. $f(x)$ 的图象关于直线 $x = \\frac{{1}}{{2}}$ 对称
C. $f(x)$ 的最小值为 $1$
D. 方程 $f(x) = 2$ 有两个不相等的实根

## 三、解答题（本题共 1 小题，共 13 分）

3. (13 分) 在四棱锥 $P - ABCD$ 中，底面 $ABCD$ 是边长为 $2$ 的正方形，$PA \\perp$ 底面 $ABCD$，$PA = 2$，$E$ 为棱 $PD$ 的中点。
(1) 证明：$PB \\parallel$ 平面 $AEC$；
(2) 求点 $B$ 到平面 $AEC$ 的距离。

```svg
{raw_styled_svg}
```

---

## 参考答案与解析

1. 答案：B
解析：将数据从小到大排列为 $4, 5, 6, 8, 12$，故中位数为 $6$。

3. (13 分)
(1) (5 分) 连接 $BD$ 交 $AC$ 于点 $O$，连接 $EO$。因为 $ABCD$ 为正方形，所以 $OE \\parallel PB$。……（3 分）
又 $OE \\subset$ 平面 $AEC$，$PB \\not\\subset$ 平面 $AEC$，故 $PB \\parallel$ 平面 $AEC$。……（2 分）
(2) (8 分) 建立空间直角坐标系，求得法向量 $\\mathbf{{n}} = (1, -1, 1)$，距离 $d = \\frac{{2\\sqrt{{3}}}}{{3}}$。……（8 分）
"""

    # Training track checks
    tr_src = build_exam_typst_source("2026 年新高考数学模拟卷", math_md, exam_style="training")
    assert "Source Han Serif SC" in tr_src
    assert "#163c67" in tr_src
    assert "#235a90" in tr_src
    assert "绝密" not in tr_src
    assert "#exam-tag" in tr_src
    assert "#exam-step" in tr_src
    tr_pdf, tr_fb = compile_exam_paper_pdf_with_meta("2026 年新高考数学模拟卷", math_md, exam_style="training")
    assert tr_fb == "none"
    assert tr_pdf.startswith(b"%PDF-")
    tdoc = pdfium.PdfDocument(tr_pdf)
    try:
        ttext = "\n".join(tdoc[i].get_textpage().get_text_range() for i in range(len(tdoc)))
        assert "*全部选对" not in ttext
        assert "全部选对" in ttext
        assert "绝密" not in ttext
        assert "答案" in ttext and "解析" in ttext
    finally:
        tdoc.close()

    # Standard track checks (pure B&W template + monochrome SVG enforcement, zero colored pixels across all pages)
    std_src = build_exam_typst_source("2026 年新高考数学模拟卷", math_md, exam_style="standard")
    assert "#163c67" not in std_src
    assert "#235a90" not in std_src
    assert "绝密" not in std_src
    assert "数学试题第" in std_src
    assert "columns: (1fr, 31%)" in std_src or "columns: (1fr, 35%)" in std_src
    std_pdf, std_fb = compile_exam_paper_pdf_with_meta("2026 年新高考数学模拟卷", math_md, exam_style="standard")
    assert std_fb == "none"
    assert std_pdf.startswith(b"%PDF-")
    sdoc = pdfium.PdfDocument(std_pdf)
    try:
        stext = "\n".join(sdoc[i].get_textpage().get_text_range() for i in range(len(sdoc)))
        assert "绝密" not in stext
        assert "数学试题第" in stext
        assert "*全部选对" not in stext
        # Verify ZERO non-grayscale pixels across every page of standard PDF (P1-04)
        for idx in range(len(sdoc)):
            img = sdoc[idx].render(scale=1.0).to_pil().convert("RGB")
            non_gray = sum(1 for r, g, b in img.getdata() if not (r == g == b))
            assert non_gray == 0, f"Standard PDF page {idx + 1} has {non_gray} colored pixels"
    finally:
        sdoc.close()


def test_student_pdf_hides_scored_substeps_svg_css_precedence_and_headerless_legacy_exam():
    from backend.workspace.forge.typst_compiler import (
        build_exam_typst_source,
        compile_exam_paper_pdf_with_meta,
    )

    # P2-02: Inline style="fill:none;stroke:#000" overrides presentation fill="#000",
    # and <style> !important overrides normal inline style per CSS cascade
    prec_svg = '<svg viewBox="0 0 100 100"><polygon fill="#000" style="fill:none;stroke:#000" points="10,10 90,10 50,90"/></svg>'
    cleaned_prec = sanitize_svg_for_typst(prec_svg)
    assert cleaned_prec is not None
    assert 'fill="none"' in cleaned_prec
    assert 'fill="#000"' not in cleaned_prec

    imp_svg = '<svg viewBox="0 0 100 100"><style>.wire { fill: none !important; stroke: #000; }</style><polygon class="wire" style="fill:#000000" points="10,10 90,10 50,90"/></svg>'
    cleaned_imp = sanitize_svg_for_typst(imp_svg)
    assert cleaned_imp is not None
    assert 'fill="none"' in cleaned_imp
    assert 'fill="#000000"' not in cleaned_imp

    # P1-01: Scored parenthesized sub-step `(2) (2 分)` inside teacher answer must NOT leak into student PDF
    scored_md = """# 空间几何测试

## 一、解答题（共 20 分）

1. (10 分) 证明题干一。

**答案**：隐藏答案
**解析**：隐藏解析
(1) (3 分) 第一步证明过程。

$$
x + y = 1
$$

(2) (2 分) 评分子步泄漏标记。

2. (10 分) 真正第二题干。

**答案**：第二题隐藏答案
"""
    for style in ("training", "standard"):
        stu_pdf, fb = compile_exam_paper_pdf_with_meta(
            "空间几何测试",
            scored_md,
            exam_style=style,
            answer_mode="teacher_annotated",
            mode="student",
        )
        assert fb == "none"
        doc = pdfium.PdfDocument(stu_pdf)
        try:
            txt = "\n".join(doc[i].get_textpage().get_text_range() for i in range(len(doc)))
            assert "证明题干一" in txt
            assert "真正第二题干" in txt
            assert "隐藏答案" not in txt
            assert "评分子步泄漏标记" not in txt
        finally:
            doc.close()

    # P2-04: Headerless legacy exam (both without and WITH a preceding 注意事项 block) renders numbered scored items as stems
    legacy_no_h2 = "# 简易测验\n\n1. 第一题内容。\n\n2. 第二题内容。\n"
    src_no_h2 = build_exam_typst_source("简易测验", legacy_no_h2, exam_style="standard")
    assert src_no_h2.count("#exam-stem(") == 2

    legacy_notice_then_scored = "# 简易测验\n\n注意事项：\n1. 请认真审题并保持卷面整洁。\n\n1. (5 分) 第一道计分题。\n\n2. (5 分) 第二道计分题。\n"
    src_notice = build_exam_typst_source("简易测验", legacy_notice_then_scored, exam_style="standard")
    assert src_notice.count("#exam-stem(") == 2

    # P1-05 & P2-03: Plain inline [答案] / [解析] with NO border box, Cambria Math font stack,
    # non-sticky standalone fill-in-the-blank stems, and atomic equation+score blocks
    rich_md = """# 2026 年数学测试卷

## 一、填空题：本题共 1 小题，每小题 5 分，共 5 分。

1. 已知 $x = 1$，则 $x + 1 =$ ____。

## 参考答案与解析

1. 答案：2
解析：直接代入计算。

$$
1 + 1 = 2
$$

……（5 分）
"""
    for style in ("training", "standard"):
        src_rich = build_exam_typst_source("2026 年数学测试卷", rich_md, exam_style=style)
        assert "New Computer Modern Math" in src_rich
        assert "#exam-stem(keep-next: false)[" in src_rich
        assert "breakable: false" in src_rich and "……（5 分）" in src_rich
        # exam-tag must NOT draw a stroke border box around [答案] / [解析]
        tag_fn = src_rich.split("#let exam-tag", 1)[1].split("#let exam-answer-box", 1)[0]
        assert "stroke:" not in tag_fn
        pdf_bytes, fb = compile_exam_paper_pdf_with_meta("2026 年数学测试卷", rich_md, exam_style=style)
        assert fb == "none"
        rdoc = pdfium.PdfDocument(pdf_bytes)
        try:
            rtext = "\n".join(rdoc[i].get_textpage().get_text_range() for i in range(len(rdoc)))
            assert "[答案]" in rtext
            assert "[解析]" in rtext
        finally:
            rdoc.close()


def test_typst_no_overlap_bold_numbered_stems_and_zero_stray_asterisks():
    from backend.workspace.forge.typst_compiler import (
        build_exam_typst_source,
        compile_exam_paper_pdf_with_meta,
    )

    md = """# 2026 年新高考数学模拟训练卷

可选方案如下：

1. **基于《西方经济学》生成训练卷** 说明正文。

## 一、单项选择题（2 题×5 分，共 10 分）

**1.** 已知集合 $A = \\{x \\mid \\log_2(x+1) < 2\\}$，则 $A \\cap B =$
A. $(-1, 2)$
B. $(-1, 2]$
C. $[-1, 2)$
D. $[-1, 2]$

**2.** 已知 $2 * 3 = 6$ 且满足条件
A. $1$
B. $2$
C. $3$
D. $4$

*全部选对得 6 分。*

---

## 参考答案与解析

15. (10 分)

**(1) (4 分)** 由 $e = \\frac{\\sqrt{2}}{2}$ 得 $a^2 = 2b^2$。 ……（2 分）
将点 $(2, 1)$ 代入得 $\\frac{4}{2b^2} + \\frac{1}{b^2} = 1$。
所以椭圆 $C$ 的方程为 $\\frac{x^2}{6} + \\frac{y^2}{3} = 1$。 ……（2 分）
"""
    for style in ("training", "standard"):
        src = build_exam_typst_source("2026 年新高考数学模拟训练卷", md, exam_style=style)
        # Only #exam-h1 may use above: 0pt; all body/stem/option/scored blocks MUST have positive above spacing
        body_after_h1 = src.split("#let exam-section", 1)[1]
        assert "above: 0pt" not in body_after_h1
        # **1.** and **2.** must both be recognized as proper #exam-stem with #exam-q-sep()
        assert src.count("#exam-stem(") >= 3
        assert "#exam-q-sep()" in src
        # 15. (10 分) must NOT be split into #exam-scored-line[15.][10 分]
        assert "#exam-scored-line[15" not in src

        pdf_bytes, fb = compile_exam_paper_pdf_with_meta("2026 年新高考数学模拟训练卷", md, exam_style=style)
        assert fb == "none"
        doc = pdfium.PdfDocument(pdf_bytes)
        try:
            full_text = "\n".join(doc[i].get_textpage().get_text_range() for i in range(len(doc)))
            assert "**" not in full_text
            assert "*全部" not in full_text
            assert "全部选对得 6 分" in full_text
            assert "由" in full_text and "所以椭圆" in full_text
            # Verify vertical separation between Q1 stem ("已知集合") and Q1 option ("A.") on page 1
            tp = doc[0].get_textpage()
            y_stem = y_opt = None
            for idx in range(tp.count_rects()):
                l, b, r, t = tp.get_rect(idx)
                seg = tp.get_text_bounded(l - 1, b - 1, r + 1, t + 1).strip()
                if "已知集合" in seg and y_stem is None:
                    y_stem = b
                if seg.startswith("A.") and y_stem is not None and y_opt is None:
                    y_opt = t
            assert y_stem is not None and y_opt is not None
            assert y_stem > y_opt, f"Q1 stem bottom ({y_stem}) overlapped option A top ({y_opt}) in {style}!"
        finally:
            doc.close()


def test_typst_display_math_trailing_score_svg_utf8_and_standard_simsun_headings():
    import io
    import pypdf
    from backend.workspace.forge.typst_compiler import (
        build_exam_typst_source,
        compile_exam_paper_pdf_with_meta,
    )

    md = """# 2026 年新高考数学全真模拟卷

## 二、选择题：本题共 3 小题，每小题 6 分，共 18 分。

1. 频率分布直方图如下：

```svg
<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 320 160">
  <line x1="40" y1="130" x2="290" y2="130" stroke="#111111" stroke-width="1.2"/>
  <text x="16" y="80" font-family="SimSun" font-size="11" fill="#111111">频率/组距</text>
</svg>
```

---

## 参考答案与解析

### 一、单项选择题（每题 4 分，共 20 分）

**1.** **答案**：B
由 $\\log_2(x+1) < 2$ 得 $A = (-1, 3)$，故 $A \\cap B = (-1, 2]$。

19. (17 分)

$$h'(x) = e^x - 1 - x > 0 \\quad (x > 0)$$（3 分）
故 $h(x)$ 在 $(0, +\\infty)$ 上单调递增，即 $e^x > 1 + x + \\dfrac{x^2}{2}$。……（6 分）
"""
    src = build_exam_typst_source("2026 年新高考数学全真模拟卷", md, exam_style="standard")
    assert '#let f-std-head = ("Times New Roman", "SimHei"' in src
    pdf_bytes, fb = compile_exam_paper_pdf_with_meta("2026 年新高考数学全真模拟卷", md, exam_style="standard")
    assert fb == "none"
    reader = pypdf.PdfReader(io.BytesIO(pdf_bytes))
    fonts = {
        str(fref.get_object().get("/BaseFont", ""))
        for p in reader.pages
        for fref in (p.get("/Resources", {}).get("/Font") or {}).values()
    }
    assert any("TimesNewRoman" in f for f in fonts), f"Expected Times New Roman for digits/Latin, got {fonts}"
    assert any("SimSun" in f for f in fonts), f"Expected SimSun for body text, got {fonts}"
    assert any("SimHei" in f for f in fonts), f"Expected SimHei for authentic Gaokao section headings, got {fonts}"
    doc = pdfium.PdfDocument(pdf_bytes)
    try:
        txt = "\n".join(doc[i].get_textpage().get_text_range() for i in range(len(doc)))
        assert "\\u9891" not in txt
        assert "频率/组距" in txt
        assert "text{" not in txt
        assert "dfrac{" not in txt
        assert "[答案]" in txt and "[解析]" in txt
        assert "单调递增" in txt
    finally:
        doc.close()
