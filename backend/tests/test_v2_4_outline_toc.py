"""Task 7 tests: pypdfium2 PDF native multi-level bookmark TOC, >80 node outlines, and untitled root fallback."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient
from pypdf import PdfWriter

from backend.workspace.common import register_workspace_errors
from backend.workspace.db import WorkspaceManager
from backend.workspace.knowledge.chunk import (
    MAX_OUTLINE_ITEMS,
    extract_pdf_native_outline,
    extract_source_outline,
)
from backend.workspace.knowledge.contracts import ChunkDraft, PdfLocator, SlideLocator, TextLocator
from backend.workspace.knowledge.embeddings import DISABLE_EMBEDDINGS_ENV
from backend.workspace.knowledge.index_store import load_source_outlines, rebuild_index
from backend.workspace.knowledge.retrievers.pageindex import PageIndexNode, format_pageindex_tree_for_prompt
from backend.workspace.notebooks import router as notebooks_router
from backend.workspace.sources import router as sources_router

WRITE_HEADERS = {"Origin": "http://127.0.0.1", "X-ExamNotebook-Action": "workspace"}


def _make_bookmarked_pdf(path: Path, chapters: int = 10, sections_per_ch: int = 12) -> None:
    """Create a multi-page PDF (>120 pages & >120 hierarchical bookmarks via pypdf) readable by pypdfium2."""
    writer = PdfWriter()
    page_idx = 0
    for ch in range(1, chapters + 1):
        writer.add_blank_page(width=400, height=500)
        ch_bm = writer.add_outline_item(title=f"第{ch}章 核心理论 {ch}", page_number=page_idx)
        page_idx += 1
        for sec in range(1, sections_per_ch + 1):
            writer.add_blank_page(width=400, height=500)
            sec_bm = writer.add_outline_item(title=f"{ch}.{sec} 关键节 {sec}", page_number=page_idx, parent=ch_bm)
            page_idx += 1
            if sec % 3 == 0:
                writer.add_blank_page(width=400, height=500)
                writer.add_outline_item(title=f"{ch}.{sec}.1 细节示例", page_number=page_idx, parent=sec_bm)
                page_idx += 1
    with path.open("wb") as fh:
        writer.write(fh)


def test_pdf_native_bookmark_toc_exceeds_80_nodes_and_maps_physical_pages(tmp_path: Path):
    pdf_path = tmp_path / "database_textbook.pdf"
    _make_bookmarked_pdf(pdf_path, chapters=10, sections_per_ch=12)

    # Build 1:1 physical page drafts matching the generated PDF pages
    # 10 chapters * (1 ch page + 12 sec pages + 4 level-3 pages) = 170 pages
    drafts = [
        ChunkDraft(
            ordinal=p,
            locator=PdfLocator(kind="pdf", page=p),
            text=f"第 {p} 页数据库教材正文与定理推导示例内容。",
        )
        for p in range(1, 171)
    ]

    assert MAX_OUTLINE_ITEMS >= 1_000
    outline, toc_source = extract_pdf_native_outline(
        pdf_path, drafts, filename="数据库系统概论.pdf"
    )
    assert toc_source == "pdf_bookmark"
    # 10 L1 + 120 L2 + 40 L3 = 170 bookmark nodes (exceeds legacy 80-node cap cleanly!)
    assert len(outline) == 170
    assert any(item["title"] == "第10章 核心理论 10" for item in outline)

    ch1 = next(item for item in outline if item["title"] == "第1章 核心理论 1")
    ch2 = next(item for item in outline if item["title"] == "第2章 核心理论 2")
    assert ch1["level"] == 1
    assert ch1["page_start"] == 1
    assert ch1["chunk_start"] == 1
    # Level-1 chapter spans through all its child pages up to right before Chapter 2!
    assert ch1["chunk_end"] == int(ch2["chunk_start"]) - 1
    assert ch1["page_end"] == int(ch2["page_start"]) - 1

    # Level-3 nodes also present with exact physical 1-based page numbers
    l3 = [item for item in outline if item["level"] == 3]
    assert len(l3) == 40
    assert l3[0]["title"] == "1.3.1 细节示例"


def test_index_pipeline_persists_toc_source_node_count_and_untitled_root_fallback(tmp_path: Path, monkeypatch):
    monkeypatch.setenv(DISABLE_EMBEDDINGS_ENV, "1")
    mgr = WorkspaceManager(config_root=tmp_path / "cfg", data_root=tmp_path / "data")
    app = FastAPI()
    app.state.workspace = mgr
    register_workspace_errors(app)
    app.include_router(notebooks_router, prefix="/api/v1")
    app.include_router(sources_router, prefix="/api/v1")

    with TestClient(app, base_url="http://127.0.0.1") as client:
        nb = client.post("/api/v1/notebooks", headers=WRITE_HEADERS, json={"title": "数据库复习课"}).json()

        # 1) Upload short headingless 557B syllabus .md file
        syllabus_text = (
            "本学期期末考试重点覆盖：关系代数运算与连接优化、B+ 树索引页分裂过程、"
            "规范化分解判定 3NF 与 BCNF 保持函数依赖、两阶段锁协议与死锁检测机制，"
            "以及 ARIES 日志恢复 CheckPoint 阶段的重做重放顺序。"
        ).encode("utf-8")
        src_md = client.post(
            f"/api/v1/notebooks/{nb['id']}/sources",
            headers=WRITE_HEADERS,
            files={"file": ("期末考纲速记.md", syllabus_text, "text/markdown")},
        ).json()
        res_md = asyncio.run(rebuild_index(mgr, nb["id"], src_md["id"]))
        assert res_md.index_status == "ready"

        props_md = client.get(f"/api/v1/notebooks/{nb['id']}/sources/{src_md['id']}/properties").json()
        assert props_md["outline_node_count"] == 1
        assert props_md["toc_source"] == "fallback_root"

        # 2) Verify PPTX SlideLocator drafts generate slide-level outline titles without '#'
        slide_drafts = [
            ChunkDraft(ordinal=1, locator=SlideLocator(kind="slide", slide=1, object_kind="text"), text="关系代数基本运算符"),
            ChunkDraft(ordinal=2, locator=SlideLocator(kind="slide", slide=2, object_kind="text"), text="B+树分裂条件"),
        ]
        slide_outline = extract_source_outline(slide_drafts, filename="第4讲.pptx")
        assert len(slide_outline) == 2
        assert "第 1 页" in str(slide_outline[0]["title"])
        assert "第 2 页" in str(slide_outline[1]["title"])

        # 3) Verify fallback_root directly via extract_source_outline
        untitled_draft = [
            ChunkDraft(ordinal=1, locator=TextLocator(kind="text", line_start=1, line_end=2), text="无标题备忘：检查 3NF 分解。"),
        ]
        root_out = extract_source_outline(untitled_draft, filename="速记.md")
        assert len(root_out) == 1
        assert root_out[0]["title"] == "速记"
        assert root_out[0]["is_fallback_root"] is True

        with mgr.lease() as store:
            with store.transaction(write=False) as conn:
                outlines = load_source_outlines(conn, nb["id"], [src_md["id"]])
                assert len(outlines[src_md["id"]][1]) == 1
                row = conn.execute(
                    "SELECT toc_source, node_count FROM source_outlines WHERE source_id = ?",
                    (src_md["id"],),
                ).fetchone()
                assert row["toc_source"] == "fallback_root"
                assert row["node_count"] == 1


def test_format_pageindex_tree_for_prompt_preserves_late_l1_chapters():
    nodes: list[PageIndexNode] = []
    for ch in range(1, 25):
        nodes.append(
            PageIndexNode(
                source_id="s1",
                source_version=1,
                filename="textbook.pdf",
                node_id=f"c{ch}",
                global_id=f"T{len(nodes) + 1}",
                level=1,
                title=f"第{ch}章 主干章节",
                chunk_start=ch * 10,
                chunk_end=ch * 10 + 9,
                char_count=3000,
                summary="本章讲述核心原理与算法",
                locator_hint=f"第 {ch * 10} 页",
            )
        )
        for l3 in range(1, 10):
            nodes.append(
                PageIndexNode(
                    source_id="s1",
                    source_version=1,
                    filename="textbook.pdf",
                    node_id=f"s{ch}-{l3}",
                    global_id=f"T{len(nodes) + 1}",
                    level=3,
                    title=f"{ch}.1.{l3} 非常冗长的三级细节小节条目用来测试预算压缩保留主干",
                    chunk_start=ch * 10 + l3,
                    chunk_end=ch * 10 + l3,
                    char_count=300,
                    summary="详尽示例与补充说明内容",
                    locator_hint=f"第 {ch * 10 + l3} 页",
                )
            )
    prompt = format_pageindex_tree_for_prompt(nodes, max_chars=2_400)
    # Chapter 24 MUST still appear even though total tree far exceeds max_chars!
    assert "第1章 主干章节" in prompt
    assert "第24章 主干章节" in prompt


def test_lecture_slides_decimals_and_actual_parent():
    def outline(*lines):
        return extract_source_outline([ChunkDraft(ordinal=i, locator=SlideLocator(slide=i), text=t)
                                       for i, t in enumerate(lines, 1)])
    result = outline("第五讲 电流", "5.1 电阻", "例子", "3.14 米。", "第六讲 电压")
    assert [(n["level"], n["chunk_end"]) for n in result] == [(1,4),(2,4),(3,3),(3,4),(1,5)]
    assert result[1]["title"] == "5.1 电阻"
    assert result[3]["title"].startswith("第 4 页")
    assert [n["level"] for n in outline("第一章 基础","第一讲 电流","第二讲 电阻")] == [1,2,2]


def test_continued_toc_stops_before_dense_prose():
    from backend.workspace.knowledge.chunk import extract_toc_page_outline
    texts = ["目录\n第一章 电路 .... 1\n1.1 电阻 .... 2", "第二章 信号 .... 3\n2.1 电压 .... 4",
             "第一章 电路\n1.1 电阻\n" + "这段是正文。" * 60, "练习","第二章 信号","习题"]
    nodes = extract_toc_page_outline([ChunkDraft(ordinal=i, locator=PdfLocator(page=i), text=t)
                                      for i,t in enumerate(texts,1)])
    assert [n["page_start"] for n in nodes] == [3,4,5,6]


def test_scanned_pages_only_fallback_and_gap():
    nodes = extract_source_outline([ChunkDraft(ordinal=i, locator=PdfLocator(page=i), text=text)
        for i,text in [(1,"电荷守恒\n正负电荷"),(3,"能量转换\n电能与热能")]], filename="扫描.pdf")
    assert nodes[0]["is_fallback_root"]
    assert nodes[0]["missing_pages"] == [2]
    assert nodes[1]["title"] == "电荷守恒" and nodes[2]["page_start"] == 3
