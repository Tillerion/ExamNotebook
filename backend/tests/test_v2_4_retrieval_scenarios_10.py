"""V2-4 Phase D Task 9: 10-scenario real-world multi-source retrieval regression matrix.

Covers all 10 learning scenarios defined in docs/GENERATIVE_UI_V4_PLAN.md §5.3:
  S1. 557B untitled syllabus .md + 500p-scale textbook PDF bookmarks + 9 chapter PPTs (2-hop).
  S2. Deep late-chapter 3rd-level subsections (Ch 8-12, 6.2.7 / 7.3.4, >80 outline nodes & >22K tier).
  S3. Untitled plain text / handwritten notes / CSV spreadsheet mixed with giant PDF (small-source pinning).
  S4. Same concept compared across textbook + teacher PPT + past exam (per-source quota cap prevents monopoly).
  S5. Colloquial zero-keyword-overlap query (BGE semantic recall preserved; no PageIndex short-circuit).
  S6. Named-file / named-chapter targeted query (filename strong weighting & focus).
  S7. Whole-course overview / formulas & exam question types summary (SourceManifest + balanced coverage).
  S8. Multi-turn follow-up deixis + dynamically adding/removing selected_source_ids (strict scope isolation).
  S9. True negative (answer absent from selected sources) in sources_only & mixed modes (zero hallucinated citations).
  S10. Cross-notebook 404 isolation + edited-source re-index version consistency + pin_source_ids retry.
"""

from __future__ import annotations

import json
import time
import uuid
from pathlib import Path
from typing import Any

import httpx
import numpy as np
import pytest
from fastapi.testclient import TestClient

from backend.app import app as fastapi_app
from backend.workspace.knowledge.contracts import (
    INDEX_VERSION,
    PdfLocator,
    SlideLocator,
    SpreadsheetLocator,
    StoredChunk,
    TextLocator,
)
from backend.workspace.knowledge.retrieval_v2 import retrieve_multi_source_v2
from backend.workspace.providers import adapters as hub_adapters


WRITE_HEADERS = {"Origin": "http://127.0.0.1", "X-ExamNotebook-Action": "workspace"}


def _chunk(
    *,
    cid: str,
    sid: str,
    filename: str,
    ordinal: int,
    text: str,
    locator: Any,
    nb: str = "nb-matrix",
) -> StoredChunk:
    return StoredChunk(
        id=cid,
        notebook_id=nb,
        source_id=sid,
        source_version=1,
        index_version=INDEX_VERSION,
        filename=filename,
        ordinal=ordinal,
        locator=locator,
        text=text,
    )


def _wait_ready(client: TestClient, notebook_id: str, source_ids: list[str]) -> None:
    for target_id in source_ids:
        for _ in range(100):
            rows = client.get(f"/api/v1/notebooks/{notebook_id}/sources").json()
            cur = next((s for s in rows if s["id"] == target_id), None)
            if cur and cur["index_status"] == "ready":
                break
            time.sleep(0.05)
        else:
            raise AssertionError(f"Source {target_id} did not become ready in time")


def _build_full_db_11_sources() -> tuple[
    list[StoredChunk],
    dict[str, tuple[int, list[dict[str, Any]]]],
    dict[str, dict[str, Any]],
    dict[str, str],
]:
    """Build an 11-source Database Systems course: 500p textbook (110+ bookmarks) + 9 PPTs + 557B syllabus."""
    nb = "nb-db-11"
    ids: dict[str, str] = {
        "syllabus": "src-syl-557b",
        "book": "src-book-500p",
    }
    chunks: list[StoredChunk] = []
    meta: dict[str, dict[str, Any]] = {}
    outlines: dict[str, tuple[int, list[dict[str, Any]]]] = {}

    syllabus_text = (
        "《数据库系统》期末考试题型及范围\n\n"
        "1. 单选 (10分) (第1, 2, 3, 4, 5, 6, 7, 11, 12章)\n"
        "2. 填空 (10分) (第1, 2, 3, 4, 5, 6, 7, 11, 12章)\n"
        "3. 数据库设计与创建 (20分左右) (第3章，第5章，第7章)\n"
        "4. 关系代数 (15分左右) (第2章)\n"
        "5. SQL命令 (20分左右) (第3章)\n"
        "6. 关系规范化和模式分解 (20分左右) (第6章)\n"
        "7. 分析论述题 (10分左右)\n\n"
        "第1-7章不考的章节 1.5, 2.5, 5.5, 5.6, 5.7, 6.2.7, 6.2.8, 6.5.4, 7.3.3, 7.3.4"
    )
    chunks.append(
        _chunk(
            cid="c-syl-1",
            nb=nb,
            sid=ids["syllabus"],
            filename="《数据库系统》期末考试题型及范围.md",
            ordinal=1,
            text=syllabus_text,
            locator=TextLocator(kind="text", line_start=1, line_end=11),
        )
    )
    meta[ids["syllabus"]] = {
        "filename": "《数据库系统》期末考试题型及范围.md",
        "kind": "markdown",
        "byte_size": len(syllabus_text.encode("utf-8")),
        "toc_source": "filename_root",
    }

    # Build 12 chapters with >95 hierarchical bookmark nodes (exceeding legacy 80-node cap)
    book_nodes: list[dict[str, Any]] = []
    ord_i = 1
    node_i = 1

    special_sections: dict[int, list[tuple[str, int, str]]] = {
        1: [
            ("1.1 数据库系统概述", 2, "数据、数据库、DBMS 与数据库系统的核心定义。"),
            ("1.5 数据库系统的组成", 28, "硬件平台、数据库、DBMS、应用系统、DBA 与用户组成。"),
        ],
        2: [
            ("2.1 关系数据结构及形式化定义", 42, "域、笛卡尔积、关系、候选码与主码定义。"),
            ("2.4 关系代数", 55, "选择、投影、连接、除运算与等值/自然连接。"),
            ("2.5 关系演算", 67, "元组关系演算语言 ALPHA 与域关系演算语言 QBE。"),
        ],
        3: [
            ("3.1 SQL 概述", 85, "SQL 数据定义 DDL、查询、更新 DML 与控制 DCL。"),
            ("3.4 数据查询 SELECT", 98, "嵌套查询、聚集函数 GROUP BY 与 HAVING 过滤。"),
        ],
        4: [
            ("4.2 数据库安全性控制", 132, "自主存取控制 DAC（GRANT/REVOKE）与强制存取控制 MAC。"),
        ],
        5: [
            ("5.1 实体完整性", 155, "PRIMARY KEY 主码非空唯一性约束。"),
            ("5.5 断言", 172, "CREATE ASSERTION 声明跨多表通用完整性约束。"),
            ("5.6 触发器", 176, "CREATE TRIGGER 事件-条件-动作(ECA)规则与 BEFORE/AFTER 触发。"),
            ("5.7 完整性约束命名子句与违约处理", 181, "CONSTRAINT 命名、NO ACTION 与 CASCADE 级联策略。"),
        ],
        6: [
            ("6.2.5 BCNF", 195, "BCNF 要求每一个非平凡函数依赖的决定因素都包含码。"),
            ("6.2.7 多值依赖", 201, "多值依赖 X->->Y 的对称性、传递性与平凡多值依赖性质。"),
            ("6.2.8 4NF", 204, "第四范式要求关系模式中不允许存在非平凡且非函数依赖的多值依赖。"),
            ("6.5.4 模式分解的算法", 218, "既具有无损连接性又保持函数依赖的 3NF 合成算法。"),
        ],
        7: [
            ("7.3.3 E-R图向关系模型的转换", 231, "实体型以及 1:1、1:n、m:n 联系向关系模式转换规则。"),
            ("7.3.4 数据模型的优化", 235, "确定数据依赖、消除冗余联系、水平分解与垂直分解优化。"),
        ],
        8: [
            ("8.1 嵌入式SQL", 260, "游标 CURSOR 机制与主变量通信区 SQLCA。"),
            ("8.3.2 存储过程优化", 274, "服务端预编译过程化 SQL 降低网络往返。"),
        ],
        9: [
            ("9.2.3 代数优化启发式规则", 295, "选择运算尽可能先做、投影与选择同时进行。"),
        ],
        10: [
            ("10.4.2 基于日志的恢复策略", 322, "UNDO 撤销与 REDO 重做、先写日志 WAL 原则。"),
        ],
        11: [
            ("11.3.2 两段锁协议 2PL", 358, "扩展阶段只加锁不解锁，收缩阶段只解锁不加锁，保证可串行化。"),
            ("11.6.3 封锁粒度与意向锁", 374, "IS、IX、SIX 意向锁矩阵提高多粒度并发检测效率。"),
        ],
        12: [
            ("12.2.4 分布式两阶段提交 2PC", 412, "协调者准备投票与提交两阶段保障原子性。"),
        ],
    }

    for ch in range(1, 13):
        ch_start = ord_i
        ch_page = (ch - 1) * 35 + 1
        ch_title = f"第{ch}章 数据库核心主题{ch}"
        chunks.append(
            _chunk(
                cid=f"c-book-{ord_i}",
                nb=nb,
                sid=ids["book"],
                filename="数据库系统概论(第6版).pdf",
                ordinal=ord_i,
                text=f"{ch_title} 本章导论与体系框架。" + ("数据库系统教材正文章节背景推演。" * 36),
                locator=PdfLocator(kind="pdf", page=ch_page),
            )
        )
        ord_i += 1

        # Add 6 filler subsections per chapter so total outline nodes cleanly exceed 95 (>80)
        sub_list = list(special_sections.get(ch, []))
        for extra_k in range(1, 7):
            sec_tag = f"{ch}.{extra_k + 10}"
            sub_list.append(
                (
                    f"{sec_tag} 专题扩展{ch}_{extra_k}",
                    ch_page + extra_k * 2,
                    f"第{ch}章专题{extra_k}的补充案例分析与习题讲解。",
                )
            )

        for title, page, body in sub_list:
            s_ord = ord_i
            level = 3 if title.count(".") >= 2 else 2
            chunks.append(
                _chunk(
                    cid=f"c-book-{ord_i}",
                    nb=nb,
                    sid=ids["book"],
                    filename="数据库系统概论(第6版).pdf",
                    ordinal=ord_i,
                    text=f"{title}\n{body}\n" + ("教材详细推导与例题剖析。" * 42),
                    locator=PdfLocator(kind="pdf", page=page),
                )
            )
            ord_i += 1
            book_nodes.append(
                {
                    "node_id": f"N{node_i}",
                    "level": level,
                    "title": title,
                    "chunk_start": s_ord,
                    "chunk_end": s_ord,
                    "locator": {"kind": "pdf", "page": page},
                }
            )
            node_i += 1

        book_nodes.append(
            {
                "node_id": f"N{node_i}",
                "level": 1,
                "title": ch_title,
                "chunk_start": ch_start,
                "chunk_end": ord_i - 1,
                "locator": {"kind": "pdf", "page": ch_page},
            }
        )
        node_i += 1

    book_nodes.sort(key=lambda item: (item["chunk_start"], item["level"]))
    outlines[ids["book"]] = (1, book_nodes)
    meta[ids["book"]] = {
        "filename": "数据库系统概论(第6版).pdf",
        "kind": "pdf",
        "byte_size": 18_500_000,
        "toc_source": "pdf_bookmarks",
    }

    ppt_specs = [
        ("ppt1", "第1章绪论.pptx", "第1章 绪论：三级模式两层映像与 1.5 数据库系统的组成。"),
        ("ppt2", "第2章关系模型.pptx", "第2章 关系模型：关系代数除法与 2.5 关系演算概览。"),
        ("ppt3a", "第3章数据库标准语言SQL-1.pptx", "第3章 SQL-1：CREATE TABLE、外码与基础 SELECT 查询。"),
        ("ppt3b", "第3章数据库标准语言SQL-2.pptx", "第3章 SQL-2：相关子查询、EXISTS 量化与视图更新规则。"),
        ("ppt4", "第4章 数据库安全性.pptx", "第4章 安全性：GRANT WITH GRANT OPTION 级联回收与角色。"),
        ("ppt5", "第5章 数据库完整性.ppt", "第5章 完整性：5.5 断言 CREATE ASSERTION 与 5.6 触发器 ECA 规则。"),
        ("ppt6a", "第6章 关系数据理论1.pptx", "第6章 关系数据理论1：1NF/2NF/3NF/BCNF 判定例题对比。"),
        ("ppt6b", "第6章 关系数据理论2（新）.pptx", "第6章 关系数据理论2：6.2.7 多值依赖、6.2.8 4NF 与 6.5.4 模式分解算法。"),
        ("ppt7", "第7章数据库设计-1.ppt", "第7章 数据库设计：7.3.3 E-R图向关系模型转换与 7.3.4 数据模型优化。"),
    ]
    for key, fname, summary in ppt_specs:
        sid = f"src-{key}"
        ids[key] = sid
        for slide_idx in range(1, 5):
            chunks.append(
                _chunk(
                    cid=f"c-{key}-{slide_idx}",
                    nb=nb,
                    sid=sid,
                    filename=fname,
                    ordinal=slide_idx,
                    text=f"{summary} [Slide {slide_idx}] " + ("课堂重点板书与例题拆解。" * 45),
                    locator=SlideLocator(kind="slide", slide=slide_idx * 4),
                )
            )
        meta[sid] = {"filename": fname, "kind": "presentation", "byte_size": 2_400_000, "toc_source": "heuristic"}

    return chunks, outlines, meta, ids


# ---------------------------------------------------------------------------
# Scenario 1: 557B untitled syllabus + 500p PDF + 9 PPTs cross-file 2-hop
# ---------------------------------------------------------------------------
def test_s1_syllabus_557b_textbook_500p_and_9_ppts_two_hop():
    chunks, outlines, meta, ids = _build_full_db_11_sources()
    assert len(outlines[ids["book"]][1]) > 80

    res = retrieve_multi_source_v2(
        "这门课是数据库系统，我上传了一些课件、教材和期末题型说明。期末不考的一些章节，具体是哪些内容？",
        chunks,
        raw_outlines=outlines,
        source_meta_by_id=meta,
        selected_source_ids=list(ids.values()),
        context_tier="balanced",
        is_live=True,
    )

    assert res.retrieval_trace["selected_source_count"] == 11
    assert ids["syllabus"] in res.retrieval_trace["pinned_source_ids"]
    assert res.retrieval_trace["second_hop_triggered"] is True

    combined = "\n".join(ev.text for ev in res.evidence)
    for expected in (
        "1.5 数据库系统的组成",
        "2.5 关系演算",
        "5.5 断言",
        "5.6 触发器",
        "5.7 完整性约束命名子句与违约处理",
        "6.2.7 多值依赖",
        "6.2.8 4NF",
        "6.5.4 模式分解的算法",
        "7.3.3 E-R图向关系模型的转换",
        "7.3.4 数据模型的优化",
    ):
        assert expected in combined, f"S1 missing excluded section: {expected}"

    read_ids = {s["source_id"] for s in res.retrieval_trace["read_sources"]}
    assert {ids["syllabus"], ids["book"]}.issubset(read_ids)
    assert len(read_ids) >= 3  # syllabus + textbook + at least 1 matching PPT


# ---------------------------------------------------------------------------
# Scenario 2: Late-chapter deep 3rd-level subsections (>80 nodes, >22K tier)
# ---------------------------------------------------------------------------
def test_s2_late_chapter_deep_third_level_subsections_beyond_legacy_caps():
    chunks, outlines, meta, ids = _build_full_db_11_sources()

    res_agg = retrieve_multi_source_v2(
        "请详细梳理教材后半本 11.6.3 封锁粒度与意向锁、12.2.4 分布式两阶段提交 2PC 以及 7.3.4 数据模型的优化",
        chunks,
        raw_outlines=outlines,
        source_meta_by_id=meta,
        selected_source_ids=[ids["book"], ids["ppt7"], ids["syllabus"]],
        context_tier="aggressive",
        is_live=True,
    )
    combined = "\n".join(ev.text for ev in res_agg.evidence)
    assert "11.6.3 封锁粒度与意向锁" in combined
    assert "12.2.4 分布式两阶段提交 2PC" in combined
    assert "7.3.4 数据模型的优化" in combined
    assert res_agg.retrieval_trace["context_tier"] == "aggressive"


# ---------------------------------------------------------------------------
# Scenario 3: Untitled plain text + CSV spreadsheet mixed with giant PDF
# ---------------------------------------------------------------------------
def test_s3_untitled_txt_and_csv_mixed_with_giant_pdf_never_silently_dropped():
    chunks, outlines, meta, ids = _build_full_db_11_sources()
    note_id = "src-hand-note"
    csv_id = "src-score-csv"

    note_text = "课堂速记：老师口头强调第6章多值依赖不考大题，但事务ACID四大特性和封锁粒度必考填空。"
    csv_text = "题型,分值,重点章节\n单选,10,1-7及11-12章\nSQL命令,20,第3章\n规范化分解,20,第6章"
    extra_chunks = [
        _chunk(
            cid="c-note-1",
            nb="nb-db-11",
            sid=note_id,
            filename="手写课堂速记.txt",
            ordinal=1,
            text=note_text,
            locator=TextLocator(kind="text", line_start=1, line_end=2),
        ),
        _chunk(
            cid="c-csv-1",
            nb="nb-db-11",
            sid=csv_id,
            filename="分值分布表.csv",
            ordinal=1,
            text=csv_text,
            locator=SpreadsheetLocator(kind="spreadsheet", sheet="Sheet1", row_start=1, row_end=4),
        ),
    ]
    extra_meta = {
        **meta,
        note_id: {"filename": "手写课堂速记.txt", "kind": "text", "byte_size": 180, "toc_source": "none"},
        csv_id: {"filename": "分值分布表.csv", "kind": "spreadsheet", "byte_size": 140, "toc_source": "none"},
    }

    res = retrieve_multi_source_v2(
        "老师课堂速记和分值分布里强调了哪些必考点？",
        [*chunks, *extra_chunks],
        raw_outlines=outlines,
        source_meta_by_id=extra_meta,
        selected_source_ids=[ids["book"], note_id, csv_id],
        context_tier="balanced",
        is_live=True,
    )
    pinned = set(res.retrieval_trace["pinned_source_ids"])
    assert {note_id, csv_id}.issubset(pinned)
    combined = "\n".join(ev.text for ev in res.evidence)
    assert "事务ACID四大特性" in combined
    assert "规范化分解,20,第6章" in combined


# ---------------------------------------------------------------------------
# Scenario 4: Same concept across textbook + PPT + past exam (quota balance)
# ---------------------------------------------------------------------------
def test_s4_cross_source_concept_comparison_prevents_single_source_monopoly():
    nb = "nb-s4"
    book_id, ppt_id, exam_id = "s4-book", "s4-ppt", "s4-exam"
    chunks: list[StoredChunk] = []

    # Textbook has 40 heavy BCNF chunks (>35K chars) trying to drown out PPT and exam
    for i in range(1, 41):
        chunks.append(
            _chunk(
                cid=f"b-{i}",
                nb=nb,
                sid=book_id,
                filename="数据库教材.pdf",
                ordinal=i,
                text=f"教材第6章 BCNF 严格定义与无损连接推导段 {i}：若每个决定因素都包含候选码，则 R∈BCNF。" + ("规范化定理证明过程。" * 65),
                locator=PdfLocator(kind="pdf", page=180 + i),
            )
        )
    for i in range(1, 6):
        chunks.append(
            _chunk(
                cid=f"p-{i}",
                nb=nb,
                sid=ppt_id,
                filename="老师第6章规范化PPT.pptx",
                ordinal=i,
                text=f"老师PPT补充口诀 {i}：BCNF 比 3NF 更严格，彻底消除主属性对候选码的部分与传递依赖。" + ("课堂板书例题。" * 35),
                locator=SlideLocator(kind="slide", slide=i + 10),
            )
        )
    for i in range(1, 5):
        chunks.append(
            _chunk(
                cid=f"e-{i}",
                nb=nb,
                sid=exam_id,
                filename="历年真题汇编.md",
                ordinal=i,
                text=f"2024期末真题第{i}题：给定关系模式 R(S,T,J)，判断其是否满足 BCNF 并说明与 3NF 差异。" + ("真题参考评分标准。" * 35),
                locator=TextLocator(kind="text", line_start=i * 10, line_end=i * 10 + 8),
            )
        )

    res = retrieve_multi_source_v2(
        "对比教材、老师PPT和历年真题中对 BCNF 与 3NF 区别的讲法",
        chunks,
        selected_source_ids=[book_id, ppt_id, exam_id],
        context_tier="balanced",
        is_live=True,
    )
    counts: dict[str, int] = {}
    for snap in res.citations_by_id.values():
        counts[snap.source_id] = counts.get(snap.source_id, 0) + 1
    assert set(counts.keys()) == {book_id, ppt_id, exam_id}
    assert counts[book_id] < len(res.citations_by_id)


# ---------------------------------------------------------------------------
# Scenario 5: Colloquial zero-keyword-overlap query preserves BGE recall
# ---------------------------------------------------------------------------
def test_s5_colloquial_zero_lexical_overlap_preserves_semantic_bge_recall():
    chunks, outlines, meta, ids = _build_full_db_11_sources()
    # Target chunk is 11.3.2 2PL, while query is purely colloquial with zero shared terms
    target_chunk = next(c for c in chunks if "两段锁协议 2PL" in c.text)
    q_vec = np.array([1.0, 0.0, 0.0, 0.0], dtype=np.float32)
    chunk_embeddings: dict[str, Any] = {}
    for c in chunks:
        if c.id == target_chunk.id:
            chunk_embeddings[c.id] = np.array([0.99, 0.05, 0.0, 0.0], dtype=np.float32)
        else:
            chunk_embeddings[c.id] = np.array([0.0, 1.0, 0.0, 0.0], dtype=np.float32)

    res = retrieve_multi_source_v2(
        "两个人同时改同一条账单怎么防止互相把对方写丢了？",
        chunks,
        raw_outlines=outlines,
        source_meta_by_id=meta,
        selected_source_ids=[ids["book"], ids["ppt4"], ids["ppt5"]],
        query_embedding=q_vec,
        chunk_embeddings=chunk_embeddings,
        context_tier="balanced",
        is_live=True,
    )
    assert res.retrieval_mode == "hybrid"
    assert any("两段锁协议 2PL" in ev.text for ev in res.evidence)


# ---------------------------------------------------------------------------
# Scenario 6: Named-file / named-chapter targeted query
# ---------------------------------------------------------------------------
def test_s6_named_file_and_chapter_targeted_query_focuses_correctly():
    chunks, outlines, meta, ids = _build_full_db_11_sources()

    res = retrieve_multi_source_v2(
        "第4章 数据库安全性.pptx 里关于 GRANT 级联回收是怎么讲的？",
        chunks,
        raw_outlines=outlines,
        source_meta_by_id=meta,
        selected_source_ids=list(ids.values()),
        context_tier="balanced",
        is_live=True,
    )
    top_sources = [res.citations_by_id[f"S{i}"].source_id for i in range(1, min(6, len(res.citations_by_id) + 1))]
    assert ids["ppt4"] in top_sources
    assert any("GRANT WITH GRANT OPTION" in ev.text for ev in res.evidence)


# ---------------------------------------------------------------------------
# Scenario 7: Whole-course overview & exam formula/type summary
# ---------------------------------------------------------------------------
def test_s7_whole_course_overview_manifest_and_cross_source_coverage():
    chunks, outlines, meta, ids = _build_full_db_11_sources()

    res = retrieve_multi_source_v2(
        "帮我总览整门课所有资料的知识框架、各章核心主题与期末高频题型汇总",
        chunks,
        raw_outlines=outlines,
        source_meta_by_id=meta,
        selected_source_ids=list(ids.values()),
        context_tier="balanced",
        is_live=True,
    )
    assert "【本轮已选资料档案袋（共 11 份资料" in res.source_manifest_text
    for fname in ("数据库系统概论(第6版).pdf", "《数据库系统》期末考试题型及范围.md", "第7章数据库设计-1.ppt"):
        assert fname in res.source_manifest_text
    assert len(res.retrieval_trace["read_sources"]) >= 4


def test_s9_pageindex_zero_domain_hit_rejected_on_unrelated_negative_query():
    """Guard against PageIndex letting unrelated textbook chapters through solely on repeated generic verbs."""
    chunks, outlines, meta, ids = _build_full_db_11_sources()
    book_only_chunks = [c for c in chunks if c.source_id == ids["book"]]
    res = retrieve_multi_source_v2(
        "请推导量子力学薛定谔方程的波函数坍缩过程。",
        book_only_chunks,
        raw_outlines={ids["book"]: outlines[ids["book"]]},
        source_meta_by_id={ids["book"]: meta[ids["book"]]},
        selected_source_ids=[ids["book"]],
        context_tier="balanced",
        is_live=True,
    )
    assert res.evidence == []
    assert res.citations_by_id == {}


# ---------------------------------------------------------------------------
# Scenario 8, 9, 10: Full HTTP API + SQLite + Indexing end-to-end checks
# ---------------------------------------------------------------------------
def test_s8_s9_s10_api_followup_scope_negative_and_cross_course_isolation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    """End-to-end HTTP verification of S8 (follow-up + scope change), S9 (true negative), S10 (isolation + re-index + pin)."""
    monkeypatch.setenv("EXAMNOTEBOOK_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("EXAMNOTEBOOK_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("EXAMNOTEBOOK_DISABLE_LOCAL_EMBEDDINGS", "1")

    captured_prompts: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        msgs = body.get("messages") or []
        last_prompt = str(msgs[-1].get("content", ""))
        captured_prompts.append(last_prompt)

        # In Scenario 9 mixed mode negative test, return general knowledge with NO citations
        if "薛定谔方程" in last_prompt:
            reply_text = "当前所选数据库资料中未涉及量子力学内容；从物理学常识补充：薛定谔方程描述波函数随时间演化。"
        else:
            reply_text = "根据已选课程资料整理核心结论 [S1]。"
        sse = (
            f"data: {json.dumps({'choices': [{'index': 0, 'delta': {'content': reply_text}}], 'usage': {'prompt_tokens': 30, 'completion_tokens': 22}}, ensure_ascii=False)}\n\n"
            "data: [DONE]\n\n"
        )
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse)

    monkeypatch.setattr(hub_adapters, "DEFAULT_HUB_TRANSPORT", httpx.MockTransport(handler))

    with TestClient(fastapi_app, base_url="http://127.0.0.1") as client:
        prov = client.post(
            "/api/v1/providers",
            headers=WRITE_HEADERS,
            json={"preset_id": "deepseek", "name": "DS Matrix", "api_key": "sk-matrix-987654", "enabled": True},
        ).json()

        nb_a = client.post("/api/v1/notebooks", headers=WRITE_HEADERS, json={"title": "数据库系统A"}).json()
        nb_b = client.post("/api/v1/notebooks", headers=WRITE_HEADERS, json={"title": "操作系统B"}).json()
        conv_a = client.post(
            f"/api/v1/notebooks/{nb_a['id']}/conversations",
            headers=WRITE_HEADERS,
            json={"title": "数据库主对话"},
        ).json()
        conv_b = client.post(
            f"/api/v1/notebooks/{nb_b['id']}/conversations",
            headers=WRITE_HEADERS,
            json={"title": "OS主对话"},
        ).json()

        # Large files (>45KB) so retrieval_v2 runs multi-path rather than trivial tiny-file direct read
        text_a1 = "# 第6章 关系规范化\nBCNF 要求每一个非平凡函数依赖的决定因素都包含码。\n\n" + ("关系规范化理论推导细节。" * 4200)
        text_a2 = "# 第11章 并发控制\n两段锁协议 2PL 保证冲突可串行化，封锁粒度含意向锁。\n\n" + ("事务调度与死锁检测细节。" * 4200)
        text_b1 = "# 进程调度\n短作业优先 SJF 与多级反馈队列 MLFQ。\n\n" + ("操作系统进程调度实验说明。" * 4200)

        src_a1 = client.post(
            f"/api/v1/notebooks/{nb_a['id']}/sources",
            headers=WRITE_HEADERS,
            files={"file": ("db_ch6.md", text_a1.encode("utf-8"), "text/markdown")},
        ).json()
        src_a2 = client.post(
            f"/api/v1/notebooks/{nb_a['id']}/sources",
            headers=WRITE_HEADERS,
            files={"file": ("db_ch11.md", text_a2.encode("utf-8"), "text/markdown")},
        ).json()
        src_b1 = client.post(
            f"/api/v1/notebooks/{nb_b['id']}/sources",
            headers=WRITE_HEADERS,
            files={"file": ("os_sched.md", text_b1.encode("utf-8"), "text/markdown")},
        ).json()
        _wait_ready(client, nb_a["id"], [src_a1["id"], src_a2["id"]])
        _wait_ready(client, nb_b["id"], [src_b1["id"]])

        # --- S8: Multi-turn follow-up + changing selected_source_ids enforces strict scope ---
        t1 = client.post(
            f"/api/v1/notebooks/{nb_a['id']}/conversations/{conv_a['id']}/turns",
            headers=WRITE_HEADERS,
            json={
                "run_id": str(uuid.uuid4()),
                "question": "解释一下 BCNF 范式的核心要求",
                "mode": "sources_only",
                "selected_source_ids": [src_a1["id"]],
                "provider": "hub",
                "provider_id": prov["id"],
                "model": prov["models"][0]["id"],
                "recipients": dict(primary=prov["recipient_revision"], backup=None, vision=None),
                "response_format": "v4",
            },
        )
        assert t1.status_code == 200 and "event: completed" in t1.text
        assert "db_ch11.md" not in captured_prompts[-1]

        # Turn 2 removes src_a1 and selects ONLY src_a2 with a follow-up question
        t2 = client.post(
            f"/api/v1/notebooks/{nb_a['id']}/conversations/{conv_a['id']}/turns",
            headers=WRITE_HEADERS,
            json={
                "run_id": str(uuid.uuid4()),
                "question": "那它和两段锁协议 2PL 有什么联系？继续讲讲这份资料里的重点",
                "mode": "sources_only",
                "selected_source_ids": [src_a2["id"]],
                "provider": "hub",
                "provider_id": prov["id"],
                "model": prov["models"][0]["id"],
                "recipients": dict(primary=prov["recipient_revision"], backup=None, vision=None),
                "response_format": "v4",
            },
        )
        assert t2.status_code == 200 and "event: completed" in t2.text
        # Strict scope: src_a1 MUST NOT leak into Turn 2's manifest or evidence!
        assert "db_ch6.md" not in captured_prompts[-1]
        assert "db_ch11.md" in captured_prompts[-1]

        # --- S9: True negative in sources_only (returns insufficient directly) and mixed (zero fabricated citations) ---
        t_neg_strict = client.post(
            f"/api/v1/notebooks/{nb_a['id']}/conversations/{conv_a['id']}/turns",
            headers=WRITE_HEADERS,
            json={
                "run_id": str(uuid.uuid4()),
                "question": "请推导量子力学薛定谔方程的波函数坍缩",
                "mode": "sources_only",
                "selected_source_ids": [src_a1["id"]],
                "provider": "hub",
                "provider_id": prov["id"],
                "model": prov["models"][0]["id"],
                "recipients": dict(primary=prov["recipient_revision"], backup=None, vision=None),
                "response_format": "v4",
            },
        )
        assert t_neg_strict.status_code == 200 and "event: completed" in t_neg_strict.text

        t_neg_mixed = client.post(
            f"/api/v1/notebooks/{nb_a['id']}/conversations/{conv_a['id']}/turns",
            headers=WRITE_HEADERS,
            json={
                "run_id": str(uuid.uuid4()),
                "question": "请推导量子力学薛定谔方程的波函数坍缩",
                "mode": "mixed",
                "selected_source_ids": [src_a1["id"]],
                "provider": "hub",
                "provider_id": prov["id"],
                "model": prov["models"][0]["id"],
                "recipients": dict(primary=prov["recipient_revision"], backup=None, vision=None),
                "response_format": "v4",
            },
        )
        assert t_neg_mixed.status_code == 200 and "event: completed" in t_neg_mixed.text

        hist_a = client.get(f"/api/v1/notebooks/{nb_a['id']}/conversations/{conv_a['id']}/messages").json()
        asst_a = [m for m in hist_a if m["role"] == "assistant"]
        # Turn 3 (sources_only true negative): server-standard insufficient with zero citations
        assert "没有找到足够依据" in asst_a[2]["content_json"]["raw_text"]
        assert asst_a[2]["content_json"]["citations"] == []
        # Turn 4 (mixed true negative): zero hallucinated citations
        assert asst_a[3]["content_json"]["citations"] == []

        # --- S10: Cross-notebook 404 isolation + edited source re-index + pin_source_ids ---
        cross = client.post(
            f"/api/v1/notebooks/{nb_b['id']}/conversations/{conv_b['id']}/turns",
            headers=WRITE_HEADERS,
            json={
                "run_id": str(uuid.uuid4()),
                "question": "查数据库考纲",
                "mode": "sources_only",
                "selected_source_ids": [src_a1["id"]],
                "provider": "hub",
                "provider_id": prov["id"],
                "model": prov["models"][0]["id"],
                "recipients": dict(primary=prov["recipient_revision"], backup=None, vision=None),
                "response_format": "v4",
            },
        )
        assert cross.status_code in (404, 422)

        # Upload syllabus in Notebook A, then update/edit its markdown content and verify new version hits immediately
        syl = client.post(
            f"/api/v1/notebooks/{nb_a['id']}/sources",
            headers=WRITE_HEADERS,
            files={"file": ("考纲.md", "不考章节：1.5".encode("utf-8"), "text/markdown")},
        ).json()
        _wait_ready(client, nb_a["id"], [syl["id"]])

        upd = client.put(
            f"/api/v1/notebooks/{nb_a['id']}/sources/{syl['id']}/content",
            headers=WRITE_HEADERS,
            json={"content": "最新修订考纲：新增不考 7.3.4 数据模型优化，保留 6.2.5 BCNF 必考。"},
        )
        assert upd.status_code == 200, upd.text
        _wait_ready(client, nb_a["id"], [syl["id"]])

        t_pin = client.post(
            f"/api/v1/notebooks/{nb_a['id']}/conversations/{conv_a['id']}/turns",
            headers=WRITE_HEADERS,
            json={
                "run_id": str(uuid.uuid4()),
                "question": "最新修订考纲写了什么？",
                "mode": "sources_only",
                "selected_source_ids": [src_a1["id"], src_a2["id"], syl["id"]],
                "pin_source_ids": [syl["id"]],
                "provider": "hub",
                "provider_id": prov["id"],
                "model": prov["models"][0]["id"],
                "recipients": dict(primary=prov["recipient_revision"], backup=None, vision=None),
                "response_format": "v4",
            },
        )
        assert t_pin.status_code == 200 and "event: completed" in t_pin.text
        chat_prompts = [p for p in captured_prompts if '"existing_active_facts"' not in p]
        assert chat_prompts and "新增不考 7.3.4 数据模型优化" in chat_prompts[-1]
        hist_after = client.get(f"/api/v1/notebooks/{nb_a['id']}/conversations/{conv_a['id']}/messages").json()
        last_trace = [m for m in hist_after if m["role"] == "assistant"][-1]["content_json"]["retrieval_trace"]
        assert syl["id"] in last_trace["pinned_source_ids"]
