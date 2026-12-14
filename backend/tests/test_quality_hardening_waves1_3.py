"""Regression tests for Quality Hardening Waves 1-3 (Code Palette, HTML HL, Typst B&W/NewPage, Unified Grounding, Thinking Budgets)."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import httpx
import pypdfium2 as pdfium
import pytest
from fastapi.testclient import TestClient

from backend.app import app
from backend.workspace.forge.grounding import (
    CONDENSED_TYPESETTING_RULES,
    _select_source_chunks,
)
from backend.workspace.forge.html_bundler import bundle_interactive_html
from backend.workspace.forge.html_code_highlight import apply_html_code_highlighting
from backend.workspace.forge.typst_compiler import (
    build_exam_typst_source,
    compile_exam_paper_pdf_with_meta,
)
from backend.workspace.knowledge.chunk import extract_toc_page_outline
from backend.workspace.knowledge.contracts import ChunkDraft, PdfLocator
from backend.workspace.preferences import (
    detect_course_code_language,
    resolve_notebook_code_language,
)
from backend.workspace.providers.adapters import run_hub_completion
from backend.workspace.providers.registry import ProviderRuntimeConfig

WRITE = {"X-ExamNotebook-Action": "workspace", "Origin": "http://127.0.0.1:8146"}


@pytest.fixture
def isolated_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("EXAMNOTEBOOK_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("EXAMNOTEBOOK_CONFIG_DIR", str(tmp_path / "config"))
    with TestClient(app, base_url="http://127.0.0.1:8146") as client:
        yield client, app.state.workspace


def test_code_palette_api_and_course_language_resolution(isolated_client) -> None:
    client, ws = isolated_client
    nb_py = client.post("/api/v1/notebooks", json={"title": "大数据分析语言Python"}, headers=WRITE).json()
    nb_math = client.post("/api/v1/notebooks", json={"title": "高等数学"}, headers=WRITE).json()

    assert detect_course_code_language("大数据分析语言Python") == "python"
    assert detect_course_code_language("数据库系统原理") == "sql"
    assert detect_course_code_language("C++面向对象程序设计") == "cpp"
    assert detect_course_code_language("高等数学") is None
    assert detect_course_code_language("微观经济学") is None

    # Default GET works and auto-detects Python course while keeping Math unset
    r0 = client.get("/api/v1/settings/code-palette")
    assert r0.status_code == 200
    assert r0.json()["inline_background"] == "surface"

    with ws.lease() as store:
        with store.transaction(write=False) as conn:
            assert resolve_notebook_code_language(conn, nb_py["id"]) == "python"
            assert resolve_notebook_code_language(conn, nb_math["id"]) is None

    # PUT saves explicit theme + per-course override and respects disable
    payload = {
        "enabled": True,
        "auto_detect_course_language": True,
        "theme_mode": "fixed",
        "light_theme": "light-plus",
        "dark_theme": "dracula",
        "fixed_theme": "nord",
        "block_background": True,
        "inline_background": "theme",
        "global_palette_only": True,
        "course_rules": {
            nb_py["id"]: {
                "enabled": False,
                "language": "none",
                "existing_code_policy": "keep",
                "inline_enabled": True,
                "prose_inline_enabled": False,
            },
            nb_math["id"]: {
                "enabled": True,
                "language": "latex",
                "existing_code_policy": "keep",
                "inline_enabled": True,
                "prose_inline_enabled": False,
            },
        },
    }
    r1 = client.put("/api/v1/settings/code-palette", json=payload, headers=WRITE)
    assert r1.status_code == 200, r1.text
    assert r1.json()["fixed_theme"] == "nord"
    assert r1.json()["inline_background"] == "theme"

    with ws.lease() as store:
        with store.transaction(write=False) as conn:
            assert resolve_notebook_code_language(conn, nb_py["id"]) is None
            assert resolve_notebook_code_language(conn, nb_math["id"]) == "latex"

    # Reject unsupported theme
    bad = dict(payload, fixed_theme="nonexistent-theme")
    r_bad = client.put("/api/v1/settings/code-palette", json=bad, headers=WRITE)
    assert r_bad.status_code == 422


def test_interactive_html_fieldset_guard_and_zero_prompt_code_highlighting() -> None:
    raw = """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="UTF-8"><title>Python 切片实验</title></head>
<body>
  <fieldset class="card quiz"><legend>1 / a[::-1] 边界</legend><p>试试 <code>df.loc[0:3]</code></p></fieldset>
  <pre id="pyOut">def demo(x=10):\n    # 返回结果\n    return f"val={x}"</pre>
  <script>document.getElementById('pyOut').textContent = 'def f(): return 42';</script>
</body></html>"""

    bundled = bundle_interactive_html(raw, mode="preview", default_code_lang="python")
    html = bundled.bundled_html
    # 1. Fieldset legend guard keeps titles inside card borders
    assert "fieldset>legend{float:left;width:100%" in html
    # 2. Static <pre> and inline <code> syntax highlighted with theme CSS vars
    assert '<span class="fhl-kw">def</span>' in html
    assert '<span class="fhl-cm"># 返回结果</span>' in html
    assert '<span class="fhl-bi">df</span>' in html
    # 3. Dynamic runtime hook injected for script-updated <pre> without corrupting page script
    assert 'data-forge-lib="code-hl"' in html
    assert "document.getElementById('pyOut').textContent = 'def f(): return 42';" in html
    assert "code_hl" in bundled.libs_inlined

    # Non-code HTML stays untouched
    plain = "<!DOCTYPE html><html><head></head><body><p>纯中文历史讲义</p></body></html>"
    unchanged, applied = apply_html_code_highlighting(plain, default_code_lang=None)
    assert not applied
    assert unchanged == plain


def test_typst_python_exam_times_new_roman_inline_bw_code_and_forced_answer_pagebreak() -> None:
    py_exam = """# 大数据分析语言Python 期末模拟试卷
全卷 100 分 ｜ 考试时长 120 分钟

## 一、单项选择题（共 2 小题，每小题 5 分，共 10 分）

1. 执行 `pairs = zip(['K', 'M'], [6, 8])` 后，`list(pairs)` 的结果是（　）。
A. `[('K', 6), ('M', 8)]`
B. `[('K', 'M'), (6, 8)]`
C. `[(6, 'K'), (8, 'M')]`
D. `None`

## 二、程序阅读题（共 1 小题，共 10 分）

2. 阅读下列程序并写出输出：

| 字段 | 含义 |
| --- | --- |
| `city` | 城市名称 |
| `amount` | 销售额 |

```python
def collect(x, buf=[]):
    buf.append(x)
    return buf

print(collect('北'))
print(collect('转换失败'))
```

---

## 参考答案与解析

1. 答案：A
解析：`zip()` 按位置配对元素。

2. 答案：
```python
['北']
['北', '转换失败']
```
解析：默认可变列表参数在函数定义时只创建一次。
"""
    tr_src = build_exam_typst_source("大数据分析语言Python 期末模拟试卷", py_exam, exam_style="training")
    assert "#set raw(theme: none)" in tr_src
    assert '#show raw.where(block: false): set text(' in tr_src
    assert '"Times New Roman"' in tr_src
    assert "size: 1.25em" in tr_src
    assert '#show raw.where(block: true): set text(' in tr_src
    assert '"Cascadia Mono"' in tr_src
    assert '"Microsoft YaHei"' in tr_src
    assert "#pagebreak(weak: true)" in tr_src

    for style in ("training", "standard"):
        pdf, fb = compile_exam_paper_pdf_with_meta(
            "大数据分析语言Python 期末模拟试卷", py_exam, exam_style=style
        )
        assert fb == "none"
        doc = pdfium.PdfDocument(pdf)
        try:
            assert len(doc) >= 2
            page_texts = [doc[i].get_textpage().get_text_range() for i in range(len(doc))]
            ans_page_idx = next(i for i, t in enumerate(page_texts) if "参考答案与解析" in t)
            # Answer key MUST start on a fresh page (never on page 0 alongside Q1/Q2!)
            assert ans_page_idx >= 1
            assert "执行 pairs = zip" not in page_texts[ans_page_idx]
            assert "def collect" not in page_texts[ans_page_idx]
            if style == "standard":
                # Standard B&W exam with code blocks AND table MUST have zero colored pixels
                non_gray = 0
                for i in range(len(doc)):
                    rgb = doc[i].render(scale=1).to_pil().convert("RGB")
                    pixels = rgb.get_flattened_data() if hasattr(rgb, "get_flattened_data") else rgb.getdata()
                    non_gray += sum(1 for r, g, b in pixels if not (r == g == b))
                assert non_gray == 0
        finally:
            doc.close()


def test_toc_page_outline_recovery_and_chapter_bucket_grounding(isolated_client) -> None:
    client, ws = isolated_client
    # 1. TOC page parser recovers real chapters even when PDF has no usable bookmarks
    drafts = [
        ChunkDraft(
            ordinal=1,
            locator=PdfLocator(kind="pdf", page=1),
            text="书名：Python程序设计基础与应用\n作者：示例",
        ),
        ChunkDraft(
            ordinal=2,
            locator=PdfLocator(kind="pdf", page=2),
            text=(
                "目 录\n"
                "第1章 Python概述 ............ 1\n"
                "1.1 Python简介 ............ 2\n"
                "第2章 序列结构 ............ 10\n"
                "第3章 函数设计与应用 ............ 20\n"
                "第4章 pandas数据分析 ............ 30\n"
            ),
        ),
    ]
    for p in range(3, 45):
        head = ""
        if p == 5:
            head = "第1章 Python概述\n"
        elif p == 14:
            head = "第2章 序列结构\n"
        elif p == 24:
            head = "第3章 函数设计与应用\n"
        elif p == 34:
            head = "第4章 pandas数据分析\n"
        drafts.append(
            ChunkDraft(
                ordinal=p,
                locator=PdfLocator(kind="pdf", page=p),
                text=f"{head}第 {p} 页正文讲解内容，详细分析核心案例与实践步骤。",
            )
        )
    toc_nodes = extract_toc_page_outline(drafts)
    titles = [str(n["title"]) for n in toc_nodes]
    assert any("第1章" in t for t in titles)
    assert any("第4章" in t for t in titles)
    assert any("1.1" in t for t in titles)

    # 2. Chapter-bucket stratified sampling hits EVERY chapter when query_hint is empty
    rows = [
        {"id": f"c{d.ordinal}", "ordinal": d.ordinal, "text": d.text, "locator_json": d.locator.model_dump_json()}
        for d in drafts
    ]
    picked = _select_source_chunks(rows, limit=4, query_hint=None, outline_nodes=toc_nodes)
    assert len(picked) == 4
    picked_ords = [int(r["ordinal"]) for r in picked]
    # Must span from early chapter 1 all the way into chapter 4
    assert picked_ords[0] < 14
    assert picked_ords[-1] >= 34

    # 3. Base typesetting rules are discipline-neutral (not hardcoded math-only title)
    assert "印刷级排版与数学规范" not in CONDENSED_TYPESETTING_RULES
    assert "不强加无关学科元素" in CONDENSED_TYPESETTING_RULES


@pytest.mark.parametrize(("protocol", "events", "truncated"), [
    ("openai_compat", [{"choices": [{"finish_reason": "stop"}]}], False),
    ("openai_compat", ["[DONE]"], False),
    ("openai_compat", [{"choices": [{"finish_reason": "length"}]}], True),
    ("openai_compat", [{"choices": [], "usage": {"completion_tokens": 10}}], None),
    ("anthropic", [{"type": "message_stop"}], False),
    ("anthropic", [{"type": "message_delta", "delta": {"stop_reason": "max_tokens"}}], True),
    ("anthropic", [{"type": "content_block_stop"}], None),
    ("gemini", [{"candidates": [{"finishReason": "STOP"}]}], False),
    ("gemini", [{"candidates": [{"finishReason": "MAX_TOKENS"}]}], True),
    ("gemini", [{"candidates": [{"finishReason": "FINISH_REASON_UNSPECIFIED"}]}], None),
])
def test_provider_stream_requires_a_completion_signal(protocol, events, truncated) -> None:
    from backend.workspace.common import WorkspaceError

    partial = "synthetic partial"
    delta = {
        "openai_compat": {"choices": [{"delta": {"content": partial}, "finish_reason": None}]},
        "anthropic": {"type": "content_block_delta", "delta": {"type": "text_delta", "text": partial}},
        "gemini": {"candidates": [{"content": {"parts": [{"text": partial}]}}]},
    }[protocol]
    response = "".join(
        f"data: {event if isinstance(event, str) else json.dumps(event)}\n\n"
        for event in [delta, *events]
    )
    cfg = ProviderRuntimeConfig(
        id="synthetic-chat",
        preset_id="vllm",
        name="Synthetic chat",
        protocol=protocol,
        base_url="https://synthetic.example/v1",
        api_key="synthetic-key",
        enabled=True,
        models=[],
    )

    def handler(request: httpx.Request) -> httpx.Response:
        if protocol == "gemini":
            assert request.url.path.endswith(":streamGenerateContent")
        else:
            assert json.loads(request.content)["stream"] is True
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, text=response)

    def complete():
        return asyncio.run(
            run_hub_completion(
                cfg,
                model="synthetic-chat",
                instructions="Answer the synthetic question",
                user_prompt="Synthetic question",
                transport=httpx.MockTransport(handler),
            )
        )

    if truncated is None:
        with pytest.raises(WorkspaceError) as captured:
            complete()
        assert captured.value.code == "provider_stream_interrupted"
    else:
        result = complete()
        assert result.output_text == partial
        assert result.truncated is truncated


def test_cross_vendor_thinking_budget_and_truncation_awareness() -> None:
    captured_qwen: list[dict] = []

    def qwen_handler(request: httpx.Request) -> httpx.Response:
        captured_qwen.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(
            200,
            headers={"content-type": "application/json"},
            json={
                "choices": [
                    {
                        "message": {"content": "完整输出", "reasoning_content": "先分析题意"},
                        "finish_reason": "length",
                    }
                ],
                "usage": {"prompt_tokens": 100, "completion_tokens": 200},
            },
        )

    qwen_cfg = ProviderRuntimeConfig(
        id="p-qwen",
        preset_id="qwen",
        name="通义千问",
        protocol="openai_compat",
        base_url="https://qwen.test/v1",
        api_key="sk-test",
        enabled=True,
        models=[],
    )
    res_q = asyncio.run(
        run_hub_completion(
            qwen_cfg,
            model="qwen3-max",
            instructions="sys",
            user_prompt="hi",
            reasoning_effort="high",
            generation_params={"max_tokens": 4096},
            transport=httpx.MockTransport(qwen_handler),
        )
    )
    # Qwen thinking mode bumps undersized 4096 cap above thinking_budget (12288) + 16384 = 28672
    assert captured_qwen[0]["max_tokens"] >= 28672
    assert res_q.truncated is True
    assert res_q.finish_reason == "length"

    captured_anth: list[dict] = []

    def anth_handler(request: httpx.Request) -> httpx.Response:
        captured_anth.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(
            200,
            headers={"content-type": "application/json"},
            json={
                "content": [{"type": "text", "text": "Claude answer"}],
                "stop_reason": "max_tokens",
                "usage": {"input_tokens": 50, "output_tokens": 120},
            },
        )

    anth_cfg = ProviderRuntimeConfig(
        id="p-anth",
        preset_id="anthropic",
        name="Claude",
        protocol="anthropic",
        base_url="https://anth.test/v1",
        api_key="sk-ant",
        enabled=True,
        models=[],
    )
    res_a = asyncio.run(
        run_hub_completion(
            anth_cfg,
            model="claude-sonnet-4-5",
            instructions="sys",
            user_prompt="hi",
            reasoning_effort="high",
            transport=httpx.MockTransport(anth_handler),
        )
    )
    # Anthropic extended thinking guarantees budget (12288) + 16384 = 28672 headroom
    assert captured_anth[0]["max_tokens"] >= 28672
    assert res_a.truncated is True
    assert res_a.finish_reason == "max_tokens"


def test_round1_audit_preview_csp_and_require_notebook_exam_date(isolated_client) -> None:
    from backend.app import _FORGE_HTML_SANDBOX_CSP
    from backend.workspace.common import require_notebook

    # GPT P0-01: Direct top-level /preview visits must enforce an opaque null origin via CSP sandbox
    assert "sandbox allow-scripts" in _FORGE_HTML_SANDBOX_CSP
    assert "allow-same-origin" not in _FORGE_HTML_SANDBOX_CSP

    # WB-P0-1: require_notebook() must return subject_category & exam_date for countdown/sprint sorting
    client, ws = isolated_client
    nb = client.post(
        "/api/v1/notebooks",
        json={
            "title": "概率论与数理统计",
            "subject_category": "science",
            "exam_date": "2026-12-25",
        },
        headers=WRITE,
    ).json()
    with ws.lease() as store:
        with store.transaction(write=False) as conn:
            row = require_notebook(conn, nb["id"])
            assert row["exam_date"] == "2026-12-25"
            assert row["subject_category"] == "science"


def test_round1_audit_openrouter_402_and_inband_sse_error() -> None:
    from backend.workspace.common import WorkspaceError

    or_cfg = ProviderRuntimeConfig(
        id="p-or",
        preset_id="openrouter",
        name="OpenRouter",
        protocol="openai_compat",
        base_url="https://openrouter.test/api/v1",
        api_key="sk-or-test",
        enabled=True,
        models=[],
    )

    # HTTP 402 insufficient credits -> explicit 402 WorkspaceError
    def handler_402(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            402,
            headers={"content-type": "application/json"},
            json={"error": {"message": "Insufficient credits"}},
        )

    with pytest.raises(WorkspaceError) as exc_402:
        asyncio.run(
            run_hub_completion(
                or_cfg,
                model="google/gemini-3.8-flash",
                instructions="sys",
                user_prompt="hi",
                transport=httpx.MockTransport(handler_402),
            )
        )
    assert exc_402.value.status == 402

    # In-band SSE {"error": ...} over HTTP 200 -> raises instead of silent empty success
    def handler_sse_err(_req: httpx.Request) -> httpx.Response:
        body = (
            'data: {"choices":[{"delta":{"content":"partial"}}]}\n\n'
            'data: {"error":{"code":502,"message":"Upstream provider overloaded"}}\n\n'
            "data: [DONE]\n\n"
        )
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, text=body)

    with pytest.raises(WorkspaceError) as exc_sse:
        asyncio.run(
            run_hub_completion(
                or_cfg,
                model="google/gemini-3.8-flash",
                instructions="sys",
                user_prompt="hi",
                on_text_delta=lambda _d: None,
                transport=httpx.MockTransport(handler_sse_err),
            )
        )
    assert exc_sse.value.status == 503
    assert "502" in exc_sse.value.message


def test_round1_audit_radar_no_false_positive_on_positive_or_normal_questions(isolated_client) -> None:
    from backend.workspace.learning_profile import detect_and_record_chat_question_gaps

    client, ws = isolated_client
    nb = client.post("/api/v1/notebooks", json={"title": "大数据分析语言Python"}, headers=WRITE).json()
    nb_id = nb["id"]

    # Seed one concept node
    with ws.lease() as store:
        with store.transaction(write=True) as conn:
            conn.execute(
                """
                INSERT INTO course_concept_nodes (
                    id, notebook_id, title, node_type, summary, applicability_notes,
                    exam_weight, source_refs_json, aliases_json, sort_order, status,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    "node-slice",
                    nb_id,
                    "列表切片与负步长",
                    "concept",
                    "序列切片语法",
                    "",
                    0.9,
                    "[]",
                    '["切片", "步长"]',
                    1,
                    "active",
                    "2026-12-08T00:00:00Z",
                    "2026-12-08T00:00:00Z",
                ),
            )

    # Normal / positive review questions must NOT create false-positive confusion gaps (GPT P0-06)
    positive_qs = [
        "列表切片与负步长这道题我已经做对了，帮我复习一下方便给同学发一句定义？",
        "列表切片与负步长在教材哪一页？",
        "帮我梳理一下列表切片与负步长的常见用法？",
    ]
    with ws.lease() as store:
        with store.transaction(write=True) as conn:
            for idx, q in enumerate(positive_qs):
                hit = detect_and_record_chat_question_gaps(
                    conn,
                    nb_id,
                    conversation_id="conv-1",
                    assistant_message_id=f"turn-pos-{idx}",
                    question=q,
                )
                assert hit == [], f"Unexpected false-positive gap for question: {q}"

            # Genuine confusion / mistake cue MUST record a gap
            bad_q = "列表切片与负步长我总是做错，这里为什么会得到空列表，还是没懂"
            hit_bad = detect_and_record_chat_question_gaps(
                conn,
                nb_id,
                conversation_id="conv-1",
                assistant_message_id="turn-neg-1",
                question=bad_q,
            )
            assert hit_bad == ["node-slice"]


def test_round1_audit_retrieval_v2_preserves_multipage_pdf_page_locators() -> None:
    from backend.workspace.knowledge.contracts import StoredChunk
    from backend.workspace.knowledge.retrieval_v2 import _consolidate_source_chunks

    c_p1 = StoredChunk(
        id="c1",
        notebook_id="nb1",
        source_id="src-book",
        source_version=1,
        index_version=1,
        ordinal=1,
        locator=PdfLocator(kind="pdf", page=1),
        text="目录 第1章 Python简介 第2章 列表切片与推导式",
        filename="Python教材.pdf",
    )
    c_p2 = StoredChunk(
        id="c2",
        notebook_id="nb1",
        source_id="src-book",
        source_version=1,
        index_version=1,
        ordinal=2,
        locator=PdfLocator(kind="pdf", page=2),
        text="第2章详细讲解：a[::-1] 可以逆序切片，步长为负时默认从末尾开始。",
        filename="Python教材.pdf",
    )
    merged = _consolidate_source_chunks(
        [c_p1, c_p2],
        max_blocks=4,
        base_score=0.9,
        pin_kind="explicit",
        question="a[::-1] 逆序切片为什么从末尾开始",
    )
    pages = [
        c.locator.page
        for c in merged
        if isinstance(c.locator, PdfLocator)
    ]
    # Page 2 hit MUST remain anchored at page=2 (never collapsed into page=1 TOC!)
    assert 2 in pages


def test_round1_audit_exam_syllabus_section_sync_and_typst_footer_dedup() -> None:
    from backend.workspace.forge.exam_service import _parse_generated_exam_sections
    from backend.workspace.forge.typst_compiler import (
        _infer_standard_subject_footer,
        build_exam_typst_source,
    )

    # GPT P1-02: Syllabus-driven generated exam sections & total_score stay synced
    md = (
        "# 大数据分析语言Python 期末模拟试卷\n\n"
        "## 一、单项选择题（共 10 小题，每小题 2 分，共 20 分）\n\n"
        + "\n".join(f"{i}. 题{i}" for i in range(1, 11))
        + "\n\n## 二、程序阅读与结果预测（共 4 小题，每小题 5 分，共 20 分）\n\n"
        + "\n".join(f"{i}. 题{i}" for i in range(11, 15))
        + "\n\n## 三、代码补全与改错（共 3 小题，每小题 10 分，共 30 分）\n\n"
        + "\n".join(f"{i}. 题{i}" for i in range(15, 18))
        + "\n\n## 四、综合数据分析编程题（共 2 小题，每小题 15 分，共 30 分）\n\n"
        + "\n".join(f"{i}. 题{i}" for i in range(18, 20))
        + "\n\n## 参考答案与解析\n\n1. A\n"
    )
    parsed_secs = _parse_generated_exam_sections(md)
    total = sum(s.count * s.points_each for s in parsed_secs)
    assert len(parsed_secs) == 4
    assert total == 100
    assert "程序阅读与结果预测" in parsed_secs[1].label
    assert parsed_secs[3].count == 2 and parsed_secs[3].points_each == 15

    # GPT P1-03: Footer never chops ASCII words like "P 试题" and strips Round prefix
    footer = _infer_standard_subject_footer("Round 1 验收 · 大数据分析语言Python 期末模拟试卷")
    assert "Round" not in footer
    assert not footer.endswith("P")
    assert "Python" in footer

    # GPT P1-03: Duplicate "(15 分)" on question header is deduplicated, and sticky subq header exists
    dup_md = "## 一、综合题（共 1 小题，共 15 分）\n\n1. （15 分）（15 分）请完成数据处理任务。\n\n（1）清洗数据（5 分）\n\n步骤说明。\n"
    src = build_exam_typst_source("Python 模拟试卷", dup_md, exam_style="training")
    assert "#exam-q-header[1\\.][15 分]" in src
    assert src.count("15 分") == 2  # once in section heading, once in #exam-q-header (duplicate stripped!)
    assert "sticky: true" in src


def test_round1_audit_zero_silent_operational_error_pass() -> None:
    import re

    ws_dir = Path(__file__).resolve().parents[1] / "workspace"
    pat = re.compile(r"except\s+sqlite3\.OperationalError\s*:\s*\n\s*pass\b")
    offenders: list[str] = []
    for py_file in ws_dir.rglob("*.py"):
        text = py_file.read_text(encoding="utf-8")
        if pat.search(text):
            offenders.append(str(py_file.relative_to(ws_dir)))
    assert offenders == [], f"Found silent sqlite3.OperationalError: pass in {offenders}"


def test_round2_audit_concept_graph_semantic_embeddings_and_tail_coverage(
    isolated_client, monkeypatch: pytest.MonkeyPatch
) -> None:
    import numpy as np
    from backend.workspace.concept_graph import _collect_course_curriculum_evidence
    from backend.workspace.knowledge import embeddings as emb_mod

    client, ws = isolated_client
    nb = client.post("/api/v1/notebooks", json={"title": "大数据分析语言Python"}, headers=WRITE).json()
    nb_id = nb["id"]

    with ws.lease() as store:
        with store.transaction(write=True) as conn:
            # 1) Seed an 805-chunk PDF source so chunk #799 and #805 are both past old LIMIT 800
            conn.execute(
                """
                INSERT INTO sources (id, notebook_id, filename, storage_key, mime, size, sha256,
                                     created_at, version, index_status, kind)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, 'ready', 'pdf')
                """,
                ("src-big", nb_id, "大教材.pdf", f"{nb_id}/src-big.pdf", "application/pdf", 1024, "sha-big", "2026-12-08T00:00:00Z"),
            )
            chunks_data = []
            for idx in range(1, 806):
                txt = (
                    f"第15章 期末压轴专题 p{idx} 独有语义锚点_P799_VECTOR_TARGET"
                    if idx == 799
                    else (f"第16章 终章压轴 TAIL_CHUNK_805_MARKER" if idx == 805 else f"普通正文段 p{idx} 常规说明内容")
                )
                chunks_data.append(
                    (f"c-{idx}", nb_id, "src-big", 1, 1, idx, json.dumps({"kind": "pdf", "page": idx}), txt)
                )
            conn.executemany(
                "INSERT INTO source_chunks (id, notebook_id, source_id, source_version, index_version, ordinal, locator_json, text) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                chunks_data,
            )
            # Store normalized BGE embedding for c-799 only
            vec = np.array([1.0, 0.0, 0.0, 0.0], dtype=np.float32)
            conn.execute(
                """
                INSERT INTO source_chunk_embeddings (
                    chunk_id, notebook_id, source_id, source_version, model_name, dim, vector, created_at
                ) VALUES (?, ?, ?, 1, ?, 4, ?, '2026-12-08T00:00:00Z')
                """,
                ("c-799", nb_id, "src-big", emb_mod.DEFAULT_EMBEDDING_MODEL, vec.tobytes()),
            )

            # 2) Seed a 4,200-char Markdown syllabus with a unique tail marker past 3,600 chars
            md_text = ("# 期末复习大纲\n" + ("章节核心考点说明。" * 450) + "\n## 压轴大题评分标准 SYLLABUS_TAIL_4200_MARKER")
            conn.execute(
                """
                INSERT INTO sources (id, notebook_id, filename, storage_key, mime, size, sha256,
                                     created_at, version, index_status, kind)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, 'ready', 'markdown')
                """,
                ("src-md", nb_id, "复习大纲.md", f"{nb_id}/src-md.md", "text/markdown", len(md_text), "sha-md", "2026-12-08T00:00:00Z"),
            )
            conn.execute(
                "INSERT INTO source_chunks (id, notebook_id, source_id, source_version, index_version, ordinal, locator_json, text) "
                "VALUES (?, ?, ?, 1, 1, 1, ?, ?)",
                ("c-md-1", nb_id, "src-md", json.dumps({"kind": "text", "line_start": 1, "line_end": 5}), md_text),
            )

    monkeypatch.setattr(emb_mod, "embed_query", lambda _q: np.array([1.0, 0.0, 0.0, 0.0], dtype=np.float32))

    with ws.lease() as store:
        with store.transaction(write=False) as conn:
            # Semantic search with query_titles having ZERO lexical overlap with c-799 must still hit c-799 via BGE vector!
            ctx_q = _collect_course_curriculum_evidence(conn, nb_id, source_ids=["src-big", "src-md"], query_titles=["完全无关词法"])
            joined_q = "\n".join(ctx_q["chunk_snippets"])
            assert "独有语义锚点_P799_VECTOR_TARGET" in joined_q
            assert "SYLLABUS_TAIL_4200_MARKER" in joined_q

            # Full-course stratified sampling must reach chunk #805 (not cut off at LIMIT 800)
            ctx_all = _collect_course_curriculum_evidence(conn, nb_id, source_ids=["src-big", "src-md"], query_titles=None)
            joined_all = "\n".join(ctx_all["chunk_snippets"])
            assert "TAIL_CHUNK_805_MARKER" in joined_all
            assert "SYLLABUS_TAIL_4200_MARKER" in joined_all


def test_round2_audit_truncated_unclosed_fence_and_persisted_flag() -> None:
    from backend.workspace.knowledge.answer import validate_answer_v4
    from backend.workspace.knowledge.contracts import AnswerContentV4
    from backend.workspace.knowledge.provider import _generate_hub_answer

    def trunc_handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"content-type": "application/json"},
            json={
                "choices": [
                    {
                        "message": {
                            "content": "下面给出示例：\n```python\ndef f(x):\n    return x * 2"
                        },
                        "finish_reason": "length",
                    }
                ],
                "usage": {"prompt_tokens": 50, "completion_tokens": 200},
            },
        )

    cfg = ProviderRuntimeConfig(
        id="p-or",
        preset_id="openrouter",
        name="OpenRouter",
        protocol="openai_compat",
        base_url="https://openrouter.test/api/v1",
        api_key="sk-or",
        enabled=True,
        models=[],
    )
    meta: dict = {}
    draft = asyncio.run(
        _generate_hub_answer(
            "写一个 Python 函数",
            "free",
            [],
            hub_runtime=cfg,
            recent_context=[],
            learning_aids=None,
            visual_attachments=[],
            selected_model="google/gemini-3.8-flash",
            reasoning_effort=None,
            response_format="v4",
            image_citation_ids=[],
            metadata_out=meta,
            transport=httpx.MockTransport(trunc_handler),
            timeout_seconds=10.0,
        )
    )
    assert draft.truncated is True
    assert draft.finish_reason == "length"
    # Close the fence without inserting an interface instruction into the answer body.
    assert draft.raw_text == "下面给出示例：\n```python\ndef f(x):\n    return x * 2\n```"

    finalized = validate_answer_v4(
        draft,
        mode="free",
        provider="hub",
        citations_by_id={},
    )
    dumped = finalized.model_dump()
    assert dumped.get("truncated") is True
    assert dumped.get("finish_reason") == "length"
    reloaded = AnswerContentV4.model_validate(dumped)
    assert reloaded.truncated is True
    assert reloaded.finish_reason == "length"


def test_round2_audit_exam_section_parser_skips_code_fences_and_typst_sticky_answer_subq() -> None:
    from backend.workspace.forge.exam_service import _parse_generated_exam_sections
    from backend.workspace.forge.typst_compiler import build_exam_typst_source

    md = (
        "# Python 模拟试卷\n\n"
        "## 一、代码阅读与排错题（共 1 小题，共 20 分）\n\n"
        "1. (20 分) 阅读如下输出并排错：\n"
        "```text\n"
        "1. 第一行程序输出\n"
        "2. 第二行程序输出\n"
        "```\n\n"
        "---\n\n"
        "## 参考答案与解析\n\n"
        "1. 代码排错参考答案：\n"
        "(2) `clean_and_slice` 缺陷分析：（6 分）\n"
        "第一处缺陷：df.fillna(0) 默认不会就地修改。\n"
    )
    secs = _parse_generated_exam_sections(md)
    assert len(secs) == 1
    assert secs[0].count == 1
    assert secs[0].points_each == 20.0

    src_std = build_exam_typst_source("Python 模拟试卷", md, exam_style="standard")
    assert "#exam-step(keep-next: true)[(2)]" in src_std


def test_round2_audit_composer_defaults_distinguishes_untouched_vs_customized(isolated_client) -> None:
    client, _ = isolated_client
    nb = client.post("/api/v1/notebooks", json={"title": "全新课程"}, headers=WRITE).json()
    nb_id = nb["id"]

    r0 = client.get(f"/api/v1/notebooks/{nb_id}/composer-defaults")
    assert r0.status_code == 200
    assert not r0.json().get("source_selection_customized", False)
    assert r0.json()["source_ids"] == []

    r1 = client.put(
        f"/api/v1/notebooks/{nb_id}/composer-defaults",
        json={
            "source_ids": [],
            "select_all_ready": False,
            "source_selection_customized": True,
            "mode": "sources_only",
            "provider": "hub",
            "provider_id": "",
            "model": "",
            "reasoning_effort": "",
        },
        headers=WRITE,
    )
    assert r1.status_code == 200
    assert r1.json()["source_selection_customized"] is True
    r2 = client.get(f"/api/v1/notebooks/{nb_id}/composer-defaults")
    assert r2.json()["source_selection_customized"] is True


def test_round3_audit_concept_graph_logged_fallback_and_type_error_propagates(
    isolated_client, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    import logging
    import numpy as np
    from backend.workspace.concept_graph import _collect_course_curriculum_evidence
    from backend.workspace.knowledge import embeddings as emb_mod

    client, ws = isolated_client
    nb = client.post("/api/v1/notebooks", json={"title": "Python 测试"}, headers=WRITE).json()
    nb_id = nb["id"]
    with ws.lease() as store:
        with store.transaction(write=True) as conn:
            conn.execute(
                "INSERT INTO sources (id, notebook_id, filename, storage_key, mime, size, sha256, "
                "created_at, version, index_status, kind) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, 'ready', 'pdf')",
                ("src-1", nb_id, "讲义.pdf", f"{nb_id}/src-1.pdf", "application/pdf", 500, "sha1", "2026-12-08T00:00:00Z"),
            )
            conn.execute(
                "INSERT INTO source_chunks (id, notebook_id, source_id, source_version, index_version, ordinal, locator_json, text) "
                "VALUES (?, ?, ?, 1, 1, 1, ?, ?)",
                ("c-1", nb_id, "src-1", json.dumps({"kind": "pdf", "page": 1}), "列表切片步长核心语法讲解"),
            )

    monkeypatch.setattr(emb_mod, "embed_query", lambda _q: np.array([1.0, 0.0], dtype=np.float32))

    # 1) Expected RuntimeError -> logs warning (no NameError!) and returns lexical result cleanly
    def raise_runtime(*_a, **_kw):
        raise RuntimeError("simulated embedding store temporarily unavailable")

    monkeypatch.setattr(emb_mod, "load_chunk_embeddings", raise_runtime)
    with caplog.at_level(logging.WARNING, logger="backend.workspace.concept_graph"):
        with ws.lease() as store:
            with store.transaction(write=False) as conn:
                ctx = _collect_course_curriculum_evidence(
                    conn, nb_id, source_ids=["src-1"], query_titles=["列表切片"]
                )
    assert any("列表切片步长" in s for s in ctx["chunk_snippets"])
    assert any("fallback to lexical" in rec.message for rec in caplog.records)

    # 2) Unexpected TypeError -> MUST still propagate (not swallowed!)
    def raise_type_err(*_a, **_kw):
        raise TypeError("unexpected contract mismatch")

    monkeypatch.setattr(emb_mod, "load_chunk_embeddings", raise_type_err)
    with pytest.raises(TypeError):
        with ws.lease() as store:
            with store.transaction(write=False) as conn:
                _collect_course_curriculum_evidence(
                    conn, nb_id, source_ids=["src-1"], query_titles=["列表切片"]
                )


def test_round3_audit_markdown_fence_closer_handles_literal_ticks_and_4_ticks() -> None:
    from backend.workspace.knowledge.provider import _close_unclosed_markdown_fence

    # 1) Unclosed ```python containing literal ``` inside a string must STILL be closed
    src_literal = '示例：\n```python\ns = "```"\nprint(s)'
    closed_lit = _close_unclosed_markdown_fence(src_literal)
    assert closed_lit.endswith("\n```")

    # 2) Unclosed ````markdown containing a nested ``` line must close with ```` (4 backticks)
    src_four = "示例：\n````markdown\n```python\nprint(1)\n```\n未完"
    closed_four = _close_unclosed_markdown_fence(src_four)
    assert closed_four.endswith("\n````")

    # 3) Already properly closed fence must stay untouched
    src_ok = "```python\nx = 1\n```"
    assert _close_unclosed_markdown_fence(src_ok) == src_ok


def test_round3_audit_exam_section_parser_single_pass_fence_isolation() -> None:
    from backend.workspace.forge.exam_service import _parse_generated_exam_sections

    # 1) Heading inside fenced code block must NOT create a phantom section
    md_phantom = (
        "# 测试卷\n\n"
        "## 一、代码分析题（共 20 分）\n\n"
        "1. 分析如下 Markdown 渲染输出：\n"
        "```markdown\n"
        "## 二、程序输出（共 50 分）\n"
        "1. foo\n"
        "2. bar\n"
        "```\n"
    )
    secs1 = _parse_generated_exam_sections(md_phantom)
    assert len(secs1) == 1
    assert secs1[0].count == 1 and secs1[0].points_each == 20.0

    # 2) "## 参考答案与解析" inside fenced code block must NOT truncate a real following section
    md_answer_in_fence = (
        "# 测试卷\n\n"
        "## 一、代码分析题（共 20 分）\n\n"
        "1. 阅读脚本输出：\n"
        "```markdown\n"
        "## 参考答案与解析\n"
        "```\n\n"
        "## 二、简答题（共 10 分）\n\n"
        "2. 简述原理。\n"
    )
    secs2 = _parse_generated_exam_sections(md_answer_in_fence)
    assert len(secs2) == 2
    assert secs2[1].count == 1 and secs2[1].points_each == 10.0

    # 3) 4-backtick fence containing a 3-backtick line + numbered lines must stay 1 x 20
    md_four = (
        "# 测试卷\n\n"
        "## 一、代码分析题（共 20 分）\n\n"
        "1. 阅读嵌套模板：\n"
        "````markdown\n"
        "```\n"
        "1. 输出一\n"
        "2. 输出二\n"
        "```\n"
        "````\n"
    )
    secs3 = _parse_generated_exam_sections(md_four)
    assert len(secs3) == 1
    assert secs3[0].count == 1 and secs3[0].points_each == 20.0
