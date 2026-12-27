"""V2-6a regression suite: Forge Interactive HTML bundler, Playwright verifier, auto-repair, versioning, source publish & security."""

from __future__ import annotations

import asyncio
from pathlib import Path
from fastapi.testclient import TestClient
import pytest

from backend.app import app
from backend.workspace.common import WorkspaceError
from backend.workspace.forge.grounding import collect_course_evidence
from backend.workspace.forge.html_bundler import (
    STRICT_PREVIEW_CSP,
    bundle_interactive_html,
    extract_html_document,
    extract_searchable_markdown_from_html,
    heal_source_html,
)
from backend.workspace.forge.html_service import (
    _load_interactive_html_skill_prompt,
    apply_search_replace_patches,
)
from backend.workspace.forge.html_verifier import verify_bundled_html_async
from backend.workspace.forge.llm_bridge import ForgeLLMResult, ForgeRuntimeTarget

ACTION_HEADERS = {
    "X-ExamNotebook-Action": "workspace",
    "Origin": "http://127.0.0.1",
}


@pytest.fixture()
def isolated_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    cfg_dir = tmp_path / "cfg"
    data_dir = tmp_path / "data"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("EXAMNOTEBOOK_CONFIG_DIR", str(cfg_dir))
    monkeypatch.setenv("EXAMNOTEBOOK_DATA_DIR", str(data_dir))
    monkeypatch.setenv("EXAMNOTEBOOK_DISABLE_EMBEDDINGS", "1")
    with TestClient(app, base_url="http://127.0.0.1") as client:
        yield client, app.state.workspace


def test_preview_installs_document_policy_before_interactive_content(isolated_client):
    client, _ = isolated_client
    hosted = client.get("/api/v1/sandbox/frame")
    assert hosted.status_code == 200
    assert hosted.text.index("data-sn-document-policy") < hosted.text.index("var widgetId")

    marker = "window.syntheticPreviewReady = true;"
    bundled = bundle_interactive_html(
        f"<html><head><title>Fixture</title></head><body><script>{marker}</script></body></html>",
        mode="preview",
    ).bundled_html
    assert bundled.index("data-sn-document-policy") < bundled.index(marker)
    assert "connect-src 'none'" in bundled


def test_html_bundler_sanitizes_external_tags_and_inlines_offline_libs():
    raw = """```html
<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="UTF-8">
  <title>供求均衡演示</title>
  <base href="https://evil.example/">
  <script src="https://cdn.tailwindcss.com"></script>
  <link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Inter">
  <!-- forge:katex -->
  <!-- forge:echarts -->
  <style>
    @import url("https://cdn.example.com/a.css");
    body { margin: 0; }
  </style>
</head>
<body>
  <h1>微观经济学供求均衡</h1>
  <p>均衡价格公式：$P^* = \\frac{a - c}{b + d}$</p>
  <img src="https://tracker.example/pixel.png" alt="blocked">
  <iframe src="https://evil.example"></iframe>
  <div id="chart" style="width:100%;height:320px"></div>
</body>
</html>
```"""
    extracted = extract_html_document(raw)
    assert extracted.startswith("<!DOCTYPE html>")
    assert extracted.endswith("</html>")

    res_preview = bundle_interactive_html(raw, mode="preview", initial_theme="dark")
    assert "cdn.tailwindcss.com" not in res_preview.bundled_html
    assert "fonts.googleapis.com" not in res_preview.bundled_html
    assert "tracker.example" not in res_preview.bundled_html
    assert "<iframe" not in res_preview.bundled_html.lower()
    assert "<base" not in res_preview.bundled_html.lower()
    assert STRICT_PREVIEW_CSP in res_preview.bundled_html
    assert 'data-forge-bridge="1"' in res_preview.bundled_html
    assert "katex" in res_preview.libs_inlined
    assert "echarts" in res_preview.libs_inlined
    assert "data:font/woff2;base64," in res_preview.bundled_html
    assert len(res_preview.security_warnings) >= 5

    res_export = bundle_interactive_html(raw, mode="export")
    assert 'data-forge-bridge="1"' not in res_export.bundled_html
    assert STRICT_PREVIEW_CSP in res_export.bundled_html

    md = extract_searchable_markdown_from_html(
        res_preview.source_html, title="供求均衡演示", prompt="微观供求模拟", revision=1
    )
    assert "微观经济学供求均衡" in md
    assert "cdn.tailwindcss.com" not in md


def test_playwright_verifier_detects_broken_js_and_passes_clean_interactive_page():
    # 1. Broken page with uncaught runtime ReferenceError
    broken_html = bundle_interactive_html(
        """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="UTF-8"><title>Broken</title></head>
<body><h1>测试报错页面</h1><p>这是一段足够长的测试正文内容用于检测脚本错误。</p>
<script>window.addEventListener('DOMContentLoaded', () => { nonExistentFnCall(); });</script>
</body></html>""",
        mode="preview",
    ).bundled_html
    bad_report = asyncio.run(verify_bundled_html_async(broken_html))
    assert bad_report.status == "failed"
    assert bad_report.passed is False
    assert len(bad_report.page_errors) >= 1

    # 2. Clean interactive slider + KaTeX page
    good_html = bundle_interactive_html(
        """<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1">
  <title>线性函数斜率模拟器</title>
  <!-- forge:katex -->
  <style>
    body { font-family: system-ui, sans-serif; margin: 0; padding: 16px; }
    main { max-width: 720px; margin: 0 auto; }
  </style>
</head>
<body>
  <main>
    <h1>线性函数斜率交互演示</h1>
    <p>观察斜率变化对直线 $y = kx + b$ 的影响，拖动滑块查看实时计算结果。</p>
    <label>斜率 k: <input id="kRange" type="range" min="-5" max="5" step="1" value="1"></label>
    <button id="presetBtn" type="button">设为 k = 3</button>
    <div id="out">当前斜率 k = 1</div>
  </main>
  <script>
    document.addEventListener('DOMContentLoaded', () => {
      const slider = document.getElementById('kRange');
      const out = document.getElementById('out');
      const btn = document.getElementById('presetBtn');
      const update = () => { out.textContent = '当前斜率 k = ' + slider.value; };
      slider.addEventListener('input', update);
      btn.addEventListener('click', () => { slider.value = '3'; update(); });
    });
  </script>
</body>
</html>""",
        mode="preview",
    ).bundled_html
    good_report = asyncio.run(verify_bundled_html_async(good_html))
    assert good_report.status == "passed"
    assert good_report.passed is True
    assert good_report.katex_errors == 0
    assert good_report.interactions_tested >= 2
    assert good_report.interactions_changed >= 1


def test_v2_6a_end_to_end_create_autorepair_refine_restore_export_and_publish_source(
    isolated_client, monkeypatch: pytest.MonkeyPatch
):
    client, _ = isolated_client
    nb_a = client.post(
        "/api/v1/notebooks", json={"title": "微观经济学"}, headers=ACTION_HEADERS
    ).json()
    nb_b = client.post(
        "/api/v1/notebooks", json={"title": "数据结构"}, headers=ACTION_HEADERS
    ).json()
    nb_id = nb_a["id"]

    # Simulate LLM returning a broken page on attempt 1, then fixed page on auto-repair attempt 2, then refined v2
    broken_v1 = """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="UTF-8"><title>供求均衡模拟器</title></head>
<body><h1>微观经济学供求均衡模拟器</h1><p>拖动滑块调整从量税并观察均衡点、消费者剩余与无谓损失变化。</p>
<script>document.addEventListener('DOMContentLoaded', () => { brokenTaxCalc(); });</script></body></html>"""

    fixed_v1 = """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>供求均衡与从量税模拟器</title><!-- forge:katex -->
<style>body{font-family:system-ui,sans-serif;margin:0;padding:16px}main{max-width:760px;margin:0 auto}</style></head>
<body><main><h1>供求均衡与从量税模拟器</h1>
<p>需求函数 $Q_d = 100 - 2P$，供给函数 $Q_s = 2(P - t)$。调整从量税 $t$ 观察均衡产量与无谓损失。</p>
<input id="tax" type="range" min="0" max="20" value="4">
<button id="zero" type="button">重置无税</button>
<div id="readout">税额 t=4, 均衡量 Q=46, 无谓损失 DWL=4</div></main>
<script>document.addEventListener('DOMContentLoaded',()=>{const r=document.getElementById('tax'),o=document.getElementById('readout'),b=document.getElementById('zero');const u=()=>{const t=Number(r.value);const q=Math.max(0,50-t);const dwl=(t*t)/4;o.textContent='税额 t='+t+', 均衡量 Q='+q+', 无谓损失 DWL='+dwl.toFixed(1);};r.addEventListener('input',u);b.addEventListener('click',()=>{r.value='0';u();});u();});</script>
</body></html>"""

    refined_v2 = fixed_v1.replace("供求均衡与从量税模拟器", "供求均衡与从量税模拟器（含价格弹性对比）")

    calls = {"n": 0}

    async def _fake_llm(*_args, **_kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            txt = broken_v1
        elif calls["n"] == 2:
            txt = fixed_v1
        else:
            txt = refined_v2
        return ForgeLLMResult(text=txt, generation_mode="llm", provider_name="MockHub", model="mock-html")

    monkeypatch.setattr(
        "backend.workspace.forge.html_service.resolve_forge_provider_runtime",
        lambda _conn, **_kw: ForgeRuntimeTarget(
            kind="hub", cfg=None, model_id="mock-html", reasoning_effort="medium", display_label="MockHub · mock-html"
        ),
    )
    monkeypatch.setattr("backend.workspace.forge.html_service.call_forge_llm_with_runtime", _fake_llm)

    # 1. Create with auto_verify=True -> triggers auto-repair round 1 and passes!
    created = client.post(
        f"/api/v1/notebooks/{nb_id}/forge/html-artifacts",
        json={
            "prompt": "制作微观经济学供求均衡与从量税模拟器",
            "page_type": "simulator",
            "depth": "detailed",
            "features": ["math", "sliders"],
            "allow_free_generation": True,
            "auto_verify": True,
        },
        headers=ACTION_HEADERS,
    )
    assert created.status_code == 200
    art = created.json()
    art_id = art["id"]
    assert art["current_revision"] == 1
    assert art["verification"]["status"] == "passed"
    assert art["verification"]["repair_rounds"] == 1
    assert "katex" in art["libs_inlined"]
    assert STRICT_PREVIEW_CSP in art["preview_html"]

    # 2. Publish v1 to course sources (and check dedupe reuse + cross-course isolation)
    pub1 = client.post(
        f"/api/v1/notebooks/{nb_id}/forge/sources",
        json={"kind": "interactive_html", "asset_id": art_id, "revision": 1},
        headers=ACTION_HEADERS,
    )
    assert pub1.status_code == 201
    src_v1 = pub1.json()
    assert src_v1["forge_provenance"]["kind"] == "interactive_html"
    assert src_v1["forge_provenance"]["asset_id"] == art_id
    assert src_v1["forge_provenance"]["revision"] == 1

    # Re-publishing the exact same v1 reuses existing source id (HTTP 200)
    pub1_dup = client.post(
        f"/api/v1/notebooks/{nb_id}/forge/sources",
        json={"kind": "interactive_html", "asset_id": art_id, "revision": 1},
        headers=ACTION_HEADERS,
    )
    assert pub1_dup.status_code == 200
    assert pub1_dup.json()["id"] == src_v1["id"]

    # Cross-course publish must fail with 404
    pub_cross = client.post(
        f"/api/v1/notebooks/{nb_b['id']}/forge/sources",
        json={"kind": "interactive_html", "asset_id": art_id, "revision": 1},
        headers=ACTION_HEADERS,
    )
    assert pub_cross.status_code == 404

    # 3. Iterative refine -> v2
    ref = client.post(
        f"/api/v1/notebooks/{nb_id}/forge/html-artifacts/{art_id}/refine",
        json={"instruction": "补充价格弹性对比说明", "base_revision": 1, "auto_verify": True},
        headers=ACTION_HEADERS,
    )
    assert ref.status_code == 200
    art_v2 = ref.json()
    assert art_v2["current_revision"] == 2
    assert len(art_v2["versions"]) == 2
    assert "价格弹性对比" in art_v2["current_html"]

    # Fetching original v1 explicitly still returns v1 HTML (for citation jump after refine!)
    v1_fetch = client.get(
        f"/api/v1/notebooks/{nb_id}/forge/html-artifacts/{art_id}?revision=1"
    )
    assert v1_fetch.status_code == 200
    assert v1_fetch.json()["current_revision"] == 1
    assert "价格弹性对比" not in v1_fetch.json()["current_html"]

    # 4. Restore v1 -> creates v3 snapshot matching v1
    restored = client.post(
        f"/api/v1/notebooks/{nb_id}/forge/html-artifacts/{art_id}/restore",
        json={"revision": 1},
        headers=ACTION_HEADERS,
    )
    assert restored.status_code == 200
    assert restored.json()["current_revision"] == 3
    assert len(restored.json()["versions"]) == 3
    assert "价格弹性对比" not in restored.json()["current_html"]

    # 4b. Dedicated /preview HTTP endpoint returns strict sandbox CSP without weakening parent app CSP
    prev_resp = client.get(f"/api/v1/notebooks/{nb_id}/forge/html-artifacts/{art_id}/preview?revision=1")
    assert prev_resp.status_code == 200
    assert "text/html" in prev_resp.headers["content-type"]
    prev_csp = prev_resp.headers.get("content-security-policy", "")
    assert "default-src 'none'" in prev_csp
    assert "script-src 'unsafe-inline'" in prev_csp
    assert "connect-src 'none'" in prev_csp
    assert "frame-ancestors 'self'" in prev_csp
    assert "data-forge-bridge" in prev_resp.text
    health_csp = client.get("/api/v1/health").headers.get("content-security-policy", "")
    assert "script-src 'self'" in health_csp
    assert "unsafe-inline" not in health_csp.split("script-src")[1].split(";")[0]

    # 5. Export standalone offline HTML
    exp = client.get(f"/api/v1/notebooks/{nb_id}/forge/html-artifacts/{art_id}/export")
    assert exp.status_code == 200
    assert "text/html" in exp.headers["content-type"]
    assert "data-forge-bridge" not in exp.text
    assert STRICT_PREVIEW_CSP in exp.text

    # 6. Appears in Forge feed & library & supports rename + delete
    feed = client.get(f"/api/v1/notebooks/{nb_id}/forge/feed").json()
    assert any(item["id"] == art_id and item["kind"] == "interactive_html" for item in feed)

    ren = client.patch(
        f"/api/v1/notebooks/{nb_id}/forge/artifacts/interactive_html/{art_id}/title",
        json={"title": "微观供求与税收交互实验"},
        headers=ACTION_HEADERS,
    )
    assert ren.status_code == 200
    assert ren.json()["title"] == "微观供求与税收交互实验"

    # Cross-course get fails with 404
    assert client.get(f"/api/v1/notebooks/{nb_b['id']}/forge/html-artifacts/{art_id}").status_code == 404

    deleted = client.delete(
        f"/api/v1/notebooks/{nb_id}/forge/html-artifacts/{art_id}",
        headers=ACTION_HEADERS,
    )
    assert deleted.status_code == 200
    assert deleted.json()["deleted"] is True


def test_v26a1_lab_ui_bundler_deterministic_math_healer_and_patch():
    raw = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="UTF-8">
  <!-- forge:ui -->
  <title>B+ 树实验</title>
</head>
<body>
  <div class="lab-shell">
    <p>$$0 < t < a - c$$</p>
  </div>
  <script>
    for (let i = 0; i < 5; i++) { void i; }
  </script>
</body>
</html>"""
    healed = heal_source_html(raw)
    assert r"0 \lt t \lt a - c" in healed
    # JS `<` inside <script> MUST NOT be touched
    assert "for (let i = 0; i < 5; i++)" in healed

    res = bundle_interactive_html(raw, mode="preview", visual_style="editorial")
    assert "lab_ui" in res.libs_inlined
    assert 'data-forge-lib="lab_ui"' in res.bundled_html
    assert 'data-style="editorial"' in res.bundled_html
    assert 'data-forge-guard="1"' in res.bundled_html

    # Modular prompt stays compact (< 2,500 chars vs legacy 5,002 chars)
    sim_prompt = _load_interactive_html_skill_prompt("simulator", "lab")
    assert len(sim_prompt) < 2500
    assert "Demo First" in sim_prompt or "首屏即活物" in sim_prompt
    assert "data_report" not in sim_prompt

    # Surgical search/replace patch modifies targeted lines without rewriting full HTML
    patch_text = (
        "<<<<<<< SEARCH\n"
        "for (let i = 0; i < 5; i++) { void i; }\n"
        "=======\n"
        "for (let i = 0; i < 10; i++) { void i; }\n"
        ">>>>>>> REPLACE"
    )
    patched, count = apply_search_replace_patches(raw, patch_text)
    assert count == 1
    assert "i < 10" in patched
    assert "<title>B+ 树实验</title>" in patched


def test_v26a1_topic_aware_grounding_beats_blind_chapter1(isolated_client):
    client, manager = isolated_client
    nb = client.post("/api/v1/notebooks", json={"title": "数据库系统"}, headers=ACTION_HEADERS).json()
    nb_id = nb["id"]
    now = "2026-12-07T00:00:00Z"

    with manager.lease() as store:
        with store.transaction(write=True) as conn:
            src_id = "src-db-book"
            conn.execute(
                "INSERT INTO sources (id, notebook_id, filename, storage_key, mime, size, sha256, created_at, version, index_status, kind) "
                "VALUES (?, ?, '数据库系统概论.pdf', 'sources/db-book.pdf', 'application/pdf', 10000, 'abc', ?, 1, 'ready', 'pdf')",
                (src_id, nb_id, now),
            )
            # Insert 20 chunks: 1-3 TOC/preface, 4-15 unrelated Chapter 1-5, 16-20 Chapter 9 B+ Tree
            chunk_texts = [
                "目 录\n第1章 绪论 ...... 1\n第9章 B+ 树索引 ...... 240\nISBN 978-7-04-040664-1",
                "前言：本书介绍关系数据库系统基本原理与工程实践，适合高校计算机专业本科教学使用。",
                "第1章 绪论：数据库系统由数据库、数据库管理系统、应用程序和数据库管理员组成。",
            ] + [
                f"第{(i // 3) + 2}章 关系代数与 SQL 基础片段 {i}：SELECT FROM WHERE 连接查询与视图定义。"
                for i in range(12)
            ] + [
                "第9章 关系数据库存储与索引：B+ 树是一种平衡多路查找树，所有数据记录指针都存放在叶子节点。",
                "B+ 树插入分裂规则：m 阶 B+ 树每个非根叶节点最少包含 ceil(m/2) 个关键字，满 m 个键时分裂并将中间键上浮。",
                "B+ 树叶子节点通过双向链表指针按关键字顺序连接，使范围查询 lo <= k <= hi 只需顺序扫描叶层。",
                "与 B 树相比，B+ 树内部节点不含数据指针，单个磁盘页扇出更大、树高 h 更矮、磁盘 I/O 更稳定。",
                "第10章 事务并发控制：两段锁协议 2PL 与可串行化调度。",
            ]
            for idx, txt in enumerate(chunk_texts, start=1):
                conn.execute(
                    "INSERT INTO source_chunks (id, notebook_id, source_id, source_version, index_version, ordinal, locator_json, text) "
                    "VALUES (?, ?, ?, 1, 1, ?, ?, ?)",
                    (f"chk-{idx}", nb_id, src_id, idx, f'{{"kind":"pdf","page":{idx}}}', txt),
                )

        with store.transaction(write=False) as conn:
            # Topic-aware retrieval MUST fetch the Chapter 9 B+ Tree chunks (ordinals 15-18), NOT TOC/Preface!
            focused = collect_course_evidence(
                conn, nb_id, max_chunks=4, query_hint="B+ 树插入分裂、叶子双向链表与范围查询模拟器"
            )
            joined = "\n".join(c.text for c in focused.chunks)
            assert "B+ 树插入分裂规则" in joined
            assert "双向链表指针" in joined
            assert "ISBN" not in joined

            # Without query_hint, uniform spread sampling covers early, middle, AND late chapters!
            spread = collect_course_evidence(conn, nb_id, max_chunks=4, query_hint=None)
            spread_pages = [c.locator_label for c in spread.chunks]
            assert any("第 20 页" in p or "第 19 页" in p or "第 18 页" in p for p in spread_pages)


def test_v26a2_exam_md_blueprint_requires_index_and_no_math_override(isolated_client):
    """Regression for user bug #2: checked .md with exam types/scores must override DEFAULT_EXAM_SECTIONS."""
    from backend.workspace.forge.exam_service import _build_exam_user_prompt, _resolve_sections
    from backend.workspace.forge.models import ExamPaperCreateRequest

    client, manager = isolated_client
    nb = client.post("/api/v1/notebooks", json={"title": "数据库系统"}, headers=ACTION_HEADERS).json()
    nb_id = nb["id"]
    now = "2026-12-08T00:00:00Z"

    md_content = (
        "# 数据库期末考查说明\n"
        "总分 100 分，时长 120 分钟。\n"
        "一、判断题（10 题 × 1 分，共 10 分）\n"
        "二、名词解释（4 题 × 5 分，共 20 分）\n"
        "三、关系代数与 SQL 编写（3 题 × 10 分，共 30 分）\n"
        "四、范式分解与 E-R 图设计（2 题 × 20 分，共 40 分）\n"
    )

    with manager.lease() as store:
        # Write the .md directly into originals/ in 'not_indexed' state (simulating freshly saved/edited .md!)
        md_id = "src-md-blueprint"
        storage_key = f"{nb_id}/{md_id}.md"
        md_path = store.originals / storage_key
        md_path.parent.mkdir(parents=True, exist_ok=True)
        md_path.write_text(md_content, encoding="utf-8")

        with store.transaction(write=True) as conn:
            conn.execute(
                "INSERT INTO sources (id, notebook_id, filename, storage_key, mime, size, sha256, created_at, version, index_status, kind) "
                "VALUES (?, ?, '数据库说明.md', ?, 'text/markdown', ?, 'sha-md', ?, 1, 'not_indexed', 'markdown')",
                (md_id, nb_id, storage_key, len(md_content.encode("utf-8")), now),
            )
            pdf_id = "src-big-pdf"
            conn.execute(
                "INSERT INTO sources (id, notebook_id, filename, storage_key, mime, size, sha256, created_at, version, index_status, kind) "
                "VALUES (?, ?, '数据库教材.pdf', 'x/book.pdf', 'application/pdf', 900000, 'sha-pdf', ?, 1, 'ready', 'pdf')",
                (pdf_id, nb_id, now),
            )
            for idx in range(1, 15):
                conn.execute(
                    "INSERT INTO source_chunks (id, notebook_id, source_id, source_version, index_version, ordinal, locator_json, text) "
                    "VALUES (?, ?, ?, 1, 1, ?, ?, ?)",
                    (f"pchk-{idx}", nb_id, pdf_id, idx, f'{{"kind":"pdf","page":{idx}}}', f"第 {idx} 章 数据库关系代数与 SQL 规范化内容。"),
                )

        with store.transaction(write=False) as conn:
            with pytest.raises(WorkspaceError, match="1/2"):
                collect_course_evidence(conn, nb_id, source_ids=[md_id, pdf_id])
            assert md_id not in collect_course_evidence(conn, nb_id).source_ids

        with store.transaction(write=True) as conn:
            conn.execute("UPDATE sources SET index_status = 'ready' WHERE id = ?", (md_id,))
            conn.execute(
                "INSERT INTO source_chunks (id, notebook_id, source_id, source_version, index_version, ordinal, locator_json, text) "
                "VALUES ('indexed-md', ?, ?, 1, 1, 1, '{}', ?)", (nb_id, md_id, md_content),
            )
        with store.transaction(write=False) as conn:
            bundle = collect_course_evidence(
                conn, nb_id, source_ids=[md_id, pdf_id], max_chunks=8, query_hint="数据库期末模拟卷"
            )
            assert bundle.has_past_exam_hint is True
            assert "关系代数与 SQL 编写" in bundle.past_exam_excerpt
            assert "范式分解与 E-R 图设计" in bundle.past_exam_excerpt
            # Short .md must appear FIRST ahead of giant PDF chunks
            assert bundle.chunks[0].filename == "数据库说明.md"

            req = ExamPaperCreateRequest(
                title="数据库系统期末模拟卷",
                structure_mode="mimic_past_exam",
                source_ids=[md_id, pdf_id],
            )
            prompt = _build_exam_user_prompt(bundle, req, _resolve_sections(req), req.title)
            assert "严格复刻所选资料中的题型与分值分布" in prompt
            assert "名词解释（4 题 × 5 分，共 20 分）" in prompt
            # Must NOT force the hardcoded default 5-section template when .md blueprint is present!
            assert "请按以下标准均衡结构命题" not in prompt
            assert "单项选择题：5 题，每题 4 分" not in prompt


def test_v26a2_deepseek_thinking_bumps_max_tokens_and_reports_starvation():
    """Regression for user bug #1: DeepSeek thinking=enabled must not be starved by max_tokens=8192."""
    import json
    import httpx
    from backend.workspace.common import WorkspaceError
    from backend.workspace.providers.adapters import run_hub_completion
    from backend.workspace.providers.registry import ProviderRuntimeConfig

    captured_bodies: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        captured_bodies.append(body)
        # Simulate reasoning-only SSE stream (empty content) on call 2, valid content on call 1
        if len(captured_bodies) == 1:
            sse = (
                'data: {"choices":[{"delta":{"reasoning_content":"先规划 B+ 树结构..."}}]}\n\n'
                'data: {"choices":[{"delta":{"content":"<!DOCTYPE html><html></html>"}}]}\n\n'
                "data: [DONE]\n\n"
            )
        else:
            sse = (
                'data: {"choices":[{"delta":{"reasoning_content":"深度思考耗尽..."}}]}\n\n'
                "data: [DONE]\n\n"
            )
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse.encode("utf-8"))

    cfg = ProviderRuntimeConfig(
        id="p-ds",
        preset_id="deepseek",
        name="DeepSeek 深度求索",
        protocol="openai_compat",
        base_url="https://api.deepseek.com/v1",
        api_key="sk-test",
        enabled=True,
        models=[],
    )
    transport = httpx.MockTransport(handler)
    res = asyncio.run(
        run_hub_completion(
            cfg,
            model="deepseek-flash",
            instructions="sys",
            user_prompt="user",
            reasoning_effort="on",
            generation_params={"max_tokens": 8192},
            transport=transport,
        )
    )
    assert "<!DOCTYPE html>" in res.output_text
    assert captured_bodies[0]["thinking"] == {"type": "enabled"}
    assert captured_bodies[0]["max_tokens"] == 65536

    # Call 2: even when generation_params is omitted, DeepSeek thinking mode unlocks 65536 headroom
    # and reports clear starvation message if reasoning exhausts output without content.
    with pytest.raises(WorkspaceError) as exc_info:
        asyncio.run(
            run_hub_completion(
                cfg,
                model="deepseek-flash",
                instructions="sys",
                user_prompt="user",
                reasoning_effort="on",
                generation_params=None,
                transport=transport,
            )
        )
    assert captured_bodies[1]["max_tokens"] == 65536
    assert "深度思考阶段" in exc_info.value.message

    # Anthropic & Gemini thinking-only empty content must also raise starvation error cleanly (no NameError)
    anth_cfg = ProviderRuntimeConfig(
        id="p-anth",
        preset_id="anthropic",
        name="Anthropic",
        protocol="anthropic",
        base_url="https://api.anthropic.com/v1",
        api_key="sk-test",
        enabled=True,
        models=[],
    )
    anth_sse = (
        'data: {"type":"content_block_delta","delta":{"type":"thinking_delta","thinking":"planning..."}}\n\n'
        'data: {"type":"message_delta","delta":{"stop_reason":"max_tokens"}}\n\n'
        'data: {"type":"message_stop"}\n\n'
    ).encode("utf-8")
    with pytest.raises(WorkspaceError) as anth_exc:
        asyncio.run(
            run_hub_completion(
                anth_cfg,
                model="claude-sonnet-4-6",
                instructions="sys",
                user_prompt="user",
                reasoning_effort="high",
                transport=httpx.MockTransport(
                    lambda _r: httpx.Response(200, headers={"content-type": "text/event-stream"}, content=anth_sse)
                ),
            )
        )
    assert "深度思考阶段" in anth_exc.value.message

    gem_cfg = ProviderRuntimeConfig(
        id="p-gem",
        preset_id="gemini",
        name="Gemini",
        protocol="gemini",
        base_url="https://generativelanguage.googleapis.com/v1beta",
        api_key="sk-test",
        enabled=True,
        models=[],
    )
    gem_sse = (
        'data: {"candidates":[{"content":{"parts":[{"text":"thinking...","thought":true}]}}]}\n\n'
        'data: {"candidates":[{"finishReason":"MAX_TOKENS"}]}\n\n'
    ).encode("utf-8")
    with pytest.raises(WorkspaceError) as gem_exc:
        asyncio.run(
            run_hub_completion(
                gem_cfg,
                model="gemini-3-flash-preview",
                instructions="sys",
                user_prompt="user",
                reasoning_effort="high",
                generation_params={"max_tokens": 8192},
                transport=httpx.MockTransport(
                    lambda _r: httpx.Response(200, headers={"content-type": "text/event-stream"}, content=gem_sse)
                ),
            )
        )
    assert "深度思考阶段" in gem_exc.value.message


def test_v26a2_html_bundler_heals_windows_monospace_nsimsun_fallback():
    """Ensure macOS-only monospace stacks get Windows Cascadia Mono/Consolas without corrupting ui-monospace."""
    from backend.workspace.forge.html_bundler import bundle_interactive_html

    raw = (
        "<!DOCTYPE html><html><head><style>"
        "code { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; }"
        ".mono { font-family: monospace; }"
        ".body { font-family: 'Inter', sans-serif; }"
        "</style></head><body><code>WHERE id BETWEEN 15 AND 40</code></body></html>"
    )
    res = bundle_interactive_html(raw, mode="preview")
    # Must NOT corrupt `ui-monospace` into `ui-"Cascadia Mono"`
    assert 'ui-"Cascadia Mono"' not in res.bundled_html
    assert 'font-family: ui-monospace, SFMono-Regular, Menlo, "Cascadia Mono", "Cascadia Code", Consolas, "Microsoft YaHei", monospace;' in res.bundled_html
    assert 'font-family: "Cascadia Mono", "Cascadia Code", Consolas, "Microsoft YaHei", monospace;' in res.bundled_html
    assert 'font-family: \'Inter\', "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif;' in res.bundled_html
