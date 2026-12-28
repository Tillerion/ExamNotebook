"""Task 8 regression suite for V2-4 five-layer retrieval, quotas, 2-hop, and pin_source_ids."""

from __future__ import annotations

import json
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
    DocxLocator,
    PdfLocator,
    SlideLocator,
    StoredChunk,
    TextLocator,
)
from backend.workspace.knowledge.retrieval_v2 import (
    build_selected_sources_manifest,
    resolve_evidence_budget,
    retrieve_multi_source_v2,
    score_filenames_and_metadata,
)
from backend.workspace.providers import adapters as hub_adapters


WRITE_HEADERS = {"Origin": "http://127.0.0.1", "X-ExamNotebook-Action": "workspace"}


def _make_chunk(
    *,
    cid: str,
    nb: str = "nb-1",
    sid: str,
    filename: str,
    ordinal: int,
    text: str,
    locator: Any,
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


def _build_large_db_corpus() -> tuple[
    list[StoredChunk],
    dict[str, tuple[int, list[dict[str, Any]]]],
    dict[str, dict[str, Any]],
    dict[str, str],
]:
    """Construct a 500p-equivalent DB textbook (>120k chars) + 9 PPTs + 557B untitled syllabus."""
    chunks: list[StoredChunk] = []
    sids: dict[str, str] = {}

    sid_syllabus = "00000000-0000-0000-0000-000000000001"
    sids["syllabus"] = sid_syllabus
    syllabus_text = (
        "关系代数基本运算（选择、投影、连接、除法）\n"
        "规范化理论：1NF/2NF/3NF/BCNF、函数依赖、无损连接分解\n"
        "事务与并发控制：ACID性质、两段锁协议2PL、冲突可串行化\n"
        "故障恢复与索引：ARIES日志恢复、redo与undo、B+树索引结构与分裂\n"
        "请结合教材第6至第11章概念与课件例题复习，关注BCNF分解与2PL死锁判别。"
    )
    chunks.append(
        _make_chunk(
            cid="c-syl-1",
            sid=sid_syllabus,
            filename="2026数据库考研考纲.md",
            ordinal=1,
            locator=TextLocator(kind="text", line_start=1, line_end=5),
            text=syllabus_text,
        )
    )

    sid_book = "00000000-0000-0000-0000-000000000002"
    sids["book"] = sid_book
    chapters = [
        (1, "第1章 数据库系统绪论", "数据模型与三层模式结构概述。"),
        (2, "第2章 关系模型与关系代数", "选择、投影、自然连接和除法算子等价变换规则。"),
        (3, "第3章 SQL语言基础", "视图定义、嵌套查询与聚集分组筛选 HAVING。"),
        (4, "第4章 数据库安全性与完整性", "自主访问控制 GRANT/REVOKE 与实体参照完整性。"),
        (5, "第5章 关系数据理论基础", "属性闭包计算算法与最小函数依赖集求解。"),
        (6, "第6章 规范化理论与BCNF", "若关系模式每个非平凡函数依赖 X->Y 中 X 均包含超码，则属于 BCNF 范式。分解需满足无损连接性。"),
        (7, "第7章 数据库设计ER转换", "ER模型向关系模式转换及冗余依赖消除。"),
        (8, "第8章 索引与B+树优化", "B+树索引所有关键字均落在叶子节点并形成有序链表，阶数 m 决定分裂阈值。"),
        (9, "第9章 事务管理与2PL并发控制", "严格两段锁协议 2PL（Strict 2PL）要求持有排他锁直到事务提交或回滚，保证冲突可串行化且避免级联回滚。"),
        (10, "第10章 故障恢复与ARIES", "ARIES 恢复算法包含分析、Redo 重做与 Undo 回滚三个阶段，配合 WAL 先写日志原则。"),
        (11, "第11章 查询处理与优化", "基于代价的物理计划选择与流水线连接。"),
        (12, "第12章 分布式数据库", "两阶段提交 2PC 协议与分片透明性。"),
    ]
    raw_book_outlines: list[dict[str, Any]] = []
    ord_counter = 1
    for ch_no, ch_title, core_body in chapters:
        ch_start = ord_counter
        # ~10 chunks per chapter * 1,100 chars = ~132,000 chars total (~500p textbook scale)
        for sub in range(1, 11):
            page_no = (ch_no - 1) * 40 + sub * 4
            filler = f"第{ch_no}章教材正文第{page_no}页补充推导说明与背景铺垫。" * 42
            body = (
                f"{ch_title} · {ch_no}.{sub} 节\n{core_body}\n{filler}"
                if sub in (3, 7)
                else f"{ch_title} 第{page_no}页扩展论述。\n{filler}"
            )
            chunks.append(
                _make_chunk(
                    cid=f"c-book-{ord_counter}",
                    sid=sid_book,
                    filename="数据库系统概论（第5版）.pdf",
                    ordinal=ord_counter,
                    locator=PdfLocator(kind="pdf", page=page_no),
                    text=body,
                )
            )
            ord_counter += 1
        raw_book_outlines.append(
            {
                "node_id": f"N{ch_no}",
                "level": 1,
                "title": ch_title,
                "chunk_start": ch_start,
                "chunk_end": ord_counter - 1,
                "locator": {"kind": "pdf", "page": (ch_no - 1) * 40 + 4},
                "summary": core_body,
            }
        )

    # 9 PPT files (> 3,500 chars each so they aren't trivially pinned as tiny files)
    ppt_topics = [
        (1, "绪论与体系结构", "三层模式两级映像保证逻辑与物理独立性。"),
        (2, "关系代数例题课", "除法运算例题：查询选修全部课程的学生学号。"),
        (3, "SQL复杂查询专题", "相关子查询 EXISTS 与 NOT EXISTS 例题演示。"),
        (4, "约束与触发器", "断言 ASSERTION 与行级触发器应用实例。"),
        (5, "函数依赖求闭包", "公理系统 Armstrong 推导出传递规则与伪传递律。"),
        (6, "规范化与BCNF例题", "PPT第6章经典例题：给定 R(A,B,C,D) 分解为 BCNF 并检验无损连接与保持依赖。"),
        (7, "ER模型设计实验", "强实体与弱实体联系转换案例解析。"),
        (8, "B+树插入分裂演示", "PPT第8章图解：3阶B+树连续插入键值触发叶节点与内节点分裂流程。"),
        (9, "并发控制与ARIES恢复", "PPT第9章例题：分析 T1 与 T2 交叉调度的优先图环路检测冲突可串行化，以及 ARIES 检查点恢复日志。"),
    ]
    raw_outlines: dict[str, tuple[int, list[dict[str, Any]]]] = {
        sid_book: (len(raw_book_outlines), raw_book_outlines),
        sid_syllabus: (1, [{"node_id": "N1", "level": 1, "title": "2026数据库考研考纲.md", "chunk_start": 1, "chunk_end": 1}]),
    }
    source_meta: dict[str, dict[str, Any]] = {
        sid_syllabus: {"filename": "2026数据库考研考纲.md", "kind": "markdown", "byte_size": len(syllabus_text.encode("utf-8")), "toc_source": "fallback_root"},
        sid_book: {"filename": "数据库系统概论（第5版）.pdf", "kind": "pdf", "byte_size": 520_000, "toc_source": "pdf_bookmark"},
    }

    for idx, (ppt_no, title, highlight) in enumerate(ppt_topics, start=1):
        sid = f"00000000-0000-0000-0000-00000000010{idx}"
        sids[f"ppt{ppt_no}"] = sid
        fname = f"Ch0{ppt_no}_{title}.pptx"
        ppt_nodes: list[dict[str, Any]] = []
        for s_idx in range(1, 5):
            slide_text = (
                f"{fname} Slide {s_idx}：{highlight}\n"
                + ("课堂板书推演与步骤讲解补充说明。" * 55)
            )
            chunks.append(
                _make_chunk(
                    cid=f"c-ppt{ppt_no}-{s_idx}",
                    sid=sid,
                    filename=fname,
                    ordinal=s_idx,
                    locator=SlideLocator(kind="slide", slide=s_idx),
                    text=slide_text,
                )
            )
            ppt_nodes.append(
                {
                    "node_id": f"S{s_idx}",
                    "level": 1,
                    "title": f"第{s_idx}页 · {title}",
                    "chunk_start": s_idx,
                    "chunk_end": s_idx,
                    "locator": {"kind": "slide", "slide": s_idx},
                }
            )
        raw_outlines[sid] = (len(ppt_nodes), ppt_nodes)
        source_meta[sid] = {"filename": fname, "kind": "slides", "byte_size": 48_000, "toc_source": "slide_title"}

    return chunks, raw_outlines, source_meta, sids


def test_layer1_manifest_and_small_source_pinning_plus_2hop_with_500p_pdf_and_9_ppts():
    chunks, raw_outlines, source_meta, sids = _build_large_db_corpus()

    items, manifest = build_selected_sources_manifest(
        chunks,
        raw_outlines,
        source_meta_by_id=source_meta,
    )
    assert len(items) == 11
    assert "2026数据库考研考纲.md" in manifest
    assert "数据库系统概论（第5版）.pdf" in manifest
    assert "短文件保底直读" in manifest

    res = retrieve_multi_source_v2(
        "请按照考纲梳理本次期末考试核心重点，并指出教材和哪些PPT课件有对应例题",
        chunks,
        raw_outlines=raw_outlines,
        source_meta_by_id=source_meta,
        context_tier="balanced",
        is_live=True,
    )

    assert sids["syllabus"] in {ev.source_id for ev in res.citations_by_id.values()}
    assert sids["syllabus"] in res.retrieval_trace["pinned_source_ids"]
    # Explicit real filename headers injected into ProviderEvidence while excerpts stay clean.
    assert any("[来源：2026数据库考研考纲.md" in ev.text for ev in res.evidence)
    assert all(not snap.excerpt.startswith("[来源：") for snap in res.citations_by_id.values())

    # Automatic lightweight 2-hop MUST trigger from untitled考纲.md -> textbook late chapters + matching PPTs!
    assert res.retrieval_trace["second_hop_triggered"] is True
    assert len(res.retrieval_trace["second_hop_queries"]) >= 1

    # Quota balancing prevents the 132k PDF from starving PPTs: multiple PPTs must appear alongside textbook.
    hit_sids = {snap.source_id for snap in res.citations_by_id.values()}
    assert sids["book"] in hit_sids
    ppt_hits = [sid for key, sid in sids.items() if key.startswith("ppt") and sid in hit_sids]
    assert len(ppt_hits) >= 4
    assert len(res.retrieval_trace["read_sources"]) + len(res.retrieval_trace["unread_sources"]) == 11


def test_filename_chapter_boost_and_no_pageindex_short_circuit_on_semantic_colloquial_query():
    chunks, raw_outlines, source_meta, sids = _build_large_db_corpus()
    items, _ = build_selected_sources_manifest(chunks, raw_outlines, source_meta_by_id=source_meta)

    f_scores = score_filenames_and_metadata("第6章 PPT 例题怎么做的？", items)
    assert f_scores[sids["ppt6"]] > f_scores.get(sids["ppt2"], 0.0)

    res_fname = retrieve_multi_source_v2(
        "第七章课件 ER 模型怎么设计？",
        chunks,
        raw_outlines=raw_outlines,
        source_meta_by_id=source_meta,
        is_live=True,
    )
    top_3_sids = [c.chunk.source_id for c in res_fname.ranked[:4]]
    assert sids["ppt7"] in top_3_sids or sids["book"] in top_3_sids

    # Colloquial zero-keyword-overlap query with synthetic BGE embedding hitting late Chapter 10 ARIES:
    # must NOT short-circuit away BGE results even though textbook > 45k chars and has 12 outline nodes!
    dim = 16
    q_vec = np.zeros(dim, dtype=np.float32)
    q_vec[3] = 1.0
    target_chunk = next(c for c in chunks if c.id == "c-book-93")  # Ch10 ARIES
    other_vec = np.zeros(dim, dtype=np.float32)
    other_vec[0] = 1.0
    target_vec = np.zeros(dim, dtype=np.float32)
    target_vec[3] = 0.96
    target_vec[1] = 0.28
    chunk_embs = {c.id: (target_vec if c.id == target_chunk.id else other_vec) for c in chunks}

    res_sem = retrieve_multi_source_v2(
        "系统突然断电崩溃了，还没落盘的改动怎么保住又不会乱掉？",
        chunks,
        raw_outlines=raw_outlines,
        source_meta_by_id=source_meta,
        query_embedding=q_vec,
        chunk_embeddings=chunk_embs,
        is_live=True,
    )
    assert res_sem.retrieval_mode == "hybrid"
    assert any(c.chunk.id == target_chunk.id for c in res_sem.ranked[:8])


def test_dynamic_context_tier_budgets_and_offtopic_negative_safety():
    b_bal = resolve_evidence_budget("balanced", is_live=True, source_count=10)
    b_agg = resolve_evidence_budget("aggressive", is_live=True, source_count=10)
    b_ext = resolve_evidence_budget("extreme", is_live=True, source_count=10)
    assert (b_bal.max_items, b_bal.max_chars) == (20, 22_000)
    assert (b_agg.max_items, b_agg.max_chars) == (28, 42_000)
    assert (b_ext.max_items, b_ext.max_chars) == (36, 72_000)

    chunks, raw_outlines, source_meta, sids = _build_large_db_corpus()
    # Extreme tier returns > 20 items cleanly across sources when needed
    res_ext = retrieve_multi_source_v2(
        "总结全部章节与PPT核心考点",
        chunks,
        raw_outlines=raw_outlines,
        source_meta_by_id=source_meta,
        context_tier="extreme",
        is_live=True,
    )
    assert len(res_ext.evidence) > 20
    assert len(res_ext.evidence) <= 36

    # Negative off-topic query WITHOUT small pinned file returns ZERO hits (zero fabricated refs)
    large_only = [c for c in chunks if c.source_id != sids["syllabus"]]
    res_off_large = retrieve_multi_source_v2(
        "量子计算机拓扑量子比特门容错率计算方法",
        large_only,
        raw_outlines=raw_outlines,
        source_meta_by_id=source_meta,
        is_live=True,
    )
    assert res_off_large.evidence == []
    assert res_off_large.retrieval_trace["second_hop_triggered"] is False

    # Negative off-topic query WITH small考纲 must NOT falsely trigger 2-hop into large textbook chapters!
    res_off_mixed = retrieve_multi_source_v2(
        "量子计算机拓扑量子比特门容错率计算方法",
        chunks,
        raw_outlines=raw_outlines,
        source_meta_by_id=source_meta,
        is_live=True,
    )
    assert res_off_mixed.retrieval_trace["second_hop_triggered"] is False
    assert all(snap.source_id == sids["syllabus"] for snap in res_off_mixed.citations_by_id.values())


def test_api_pin_source_ids_validation_and_v4_retrieval_trace_e2e(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setenv("EXAMNOTEBOOK_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("EXAMNOTEBOOK_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("EXAMNOTEBOOK_DISABLE_LOCAL_EMBEDDINGS", "1")

    seen_prompts: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        msgs = body.get("messages") or []
        seen_prompts.append(str(msgs[-1].get("content", "")))
        reply_text = "根据资料整理：BCNF与严格2PL要点已覆盖 [S1]。"
        sse = (
            f"data: {json.dumps({'choices': [{'index': 0, 'delta': {'content': reply_text}}], 'usage': {'prompt_tokens': 20, 'completion_tokens': 18}}, ensure_ascii=False)}\n\n"
            "data: [DONE]\n\n"
        )
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse)

    monkeypatch.setattr(hub_adapters, "DEFAULT_HUB_TRANSPORT", httpx.MockTransport(handler))

    with TestClient(fastapi_app, base_url="http://127.0.0.1") as client:
        prov_res = client.post(
            "/api/v1/providers",
            headers=WRITE_HEADERS,
            json={
                "preset_id": "deepseek",
                "name": "DeepSeek Mock",
                "api_key": "sk-test-pin-123456",
                "enabled": True,
            },
        )
        assert prov_res.status_code in (200, 201), prov_res.text
        prov = prov_res.json()
        nb_res = client.post("/api/v1/notebooks", headers=WRITE_HEADERS, json={"title": "数据库系统"})
        assert nb_res.status_code in (200, 201), nb_res.text
        nb = nb_res.json()
        conv = client.post(
            f"/api/v1/notebooks/{nb['id']}/conversations",
            headers=WRITE_HEADERS,
            json={"title": "五层检索测试"},
        ).json()

        # Upload >45KB book file + second distinct file outside direct-read ceiling
        big_text = "# 第一章 关系规范化\nBCNF要求决定因素包含超码。\n\n" + ("关系模型理论推演细节。" * 4200)
        ppt9_text = "# Ch09 故障恢复\nARIES 日志包含重做分析阶段与检查点。\n\n" + ("PPT课堂例题推演记录。" * 4200)
        src1 = client.post(
            f"/api/v1/notebooks/{nb['id']}/sources",
            headers=WRITE_HEADERS,
            files={"file": ("数据库教材.md", big_text.encode("utf-8"), "text/markdown")},
        ).json()
        src2 = client.post(
            f"/api/v1/notebooks/{nb['id']}/sources",
            headers=WRITE_HEADERS,
            files={"file": ("Ch09_故障恢复.md", ppt9_text.encode("utf-8"), "text/markdown")},
        ).json()
        import time

        for target_id in (src1["id"], src2["id"]):
            for _ in range(80):
                srcs = client.get(f"/api/v1/notebooks/{nb['id']}/sources").json()
                cur = next((s for s in srcs if s["id"] == target_id), None)
                if cur and cur["index_status"] == "ready":
                    break
                time.sleep(0.05)

        # Reject pin outside selected_source_ids cleanly
        bad = client.post(
            f"/api/v1/notebooks/{nb['id']}/conversations/{conv['id']}/turns",
            headers=WRITE_HEADERS,
            json={
                "run_id": str(uuid.uuid4()),
                "question": "解释 BCNF",
                "mode": "sources_only",
                "selected_source_ids": [src1["id"]],
                "pin_source_ids": [src2["id"]],
                "provider": "hub",
                "provider_id": prov["id"],
                "model": prov["models"][0]["id"],
                "recipients": dict(primary=prov["recipient_revision"], backup=None, vision=None),
                "response_format": "v4",
            },
        )
        assert bad.status_code == 422

        # Turn 1: ask only about BCNF -> src2 may be unread, trace shows read + unread
        r1 = client.post(
            f"/api/v1/notebooks/{nb['id']}/conversations/{conv['id']}/turns",
            headers=WRITE_HEADERS,
            json={
                "run_id": str(uuid.uuid4()),
                "question": "BCNF范式的定义是什么？",
                "mode": "sources_only",
                "selected_source_ids": [src1["id"], src2["id"]],
                "provider": "hub",
                "provider_id": prov["id"],
                "model": prov["models"][0]["id"],
                "recipients": dict(primary=prov["recipient_revision"], backup=None, vision=None),
                "response_format": "v4",
            },
        )
        assert r1.status_code == 200
        assert "event: completed" in r1.text, r1.text

        # Turn 2: pin src2 explicitly -> must inject SourceManifest + pin src2 into read_sources & pinned_source_ids
        r2 = client.post(
            f"/api/v1/notebooks/{nb['id']}/conversations/{conv['id']}/turns",
            headers=WRITE_HEADERS,
            json={
                "run_id": str(uuid.uuid4()),
                "question": "BCNF范式的定义是什么？",
                "mode": "sources_only",
                "selected_source_ids": [src1["id"], src2["id"]],
                "pin_source_ids": [src2["id"]],
                "provider": "hub",
                "provider_id": prov["id"],
                "model": prov["models"][0]["id"],
                "recipients": dict(primary=prov["recipient_revision"], backup=None, vision=None),
                "response_format": "v4",
            },
        )
        assert r2.status_code == 200
        assert "event: completed" in r2.text, r2.text
        assert "【本轮已选资料档案袋" in seen_prompts[-1]
        assert "数据库教材.md" in seen_prompts[-1]
        assert "Ch09_故障恢复.md" in seen_prompts[-1]

        hist = client.get(f"/api/v1/notebooks/{nb['id']}/conversations/{conv['id']}/messages").json()
        assistant_msgs = [m for m in hist if m["role"] == "assistant"]
        assert len(assistant_msgs) == 2
        trace1 = assistant_msgs[0]["content_json"]["retrieval_trace"]
        trace2 = assistant_msgs[1]["content_json"]["retrieval_trace"]
        assert trace1["selected_source_count"] == 2
        assert src2["id"] in trace2["pinned_source_ids"]
        assert any(s["source_id"] == src2["id"] for s in trace2["read_sources"])


def test_retrieval_v2_dotted_section_numbers_two_hop_syllabus_to_textbook_and_ppts():
    """Exact reproduction of《数据库系统》557B syllabus dotted-section exclusion list -> textbook + PPT 2-hop."""
    nb = "nb-db-dotted"
    syllabus_id = "src-syllabus"
    book_id = "src-textbook"
    ppt5_id = "src-ppt5"
    ppt6_id = "src-ppt6"

    syllabus_text = (
        "《数据库系统》期末考试题型及范围\n\n"
        "1. 单选 (10分) (第1, 2, 3, 4, 5, 6, 7, 11, 12章)\n"
        "2. 填空 (10分) (第1, 2, 3, 4, 5, 6, 7, 11, 12章)\n"
        "3. 数据库设计与创建 (20分左右) (第3章，第5章，第7章)\n"
        "4. 关系代数 (15分左右) (第2章)\n"
        "5. SQL命令 (20分左右) (第3章)\n"
        "6. 关系规范化和模式分解 (20分左右) (第6章)\n"
        "7. 分析论述题 (10分左右)\n\n"
        "第1-7章不考的章节 1.5, 2.5, 5.5-5.7, 6.2.7, 6.2.8, 6.5.4, 7.3.3, 7.3.4"
    )
    chunks: list[StoredChunk] = [
        _make_chunk(
            cid="c-syl-1",
            nb=nb,
            sid=syllabus_id,
            filename="《数据库系统》期末考试题型及范围.md",
            ordinal=1,
            text=syllabus_text,
            locator=TextLocator(kind="text", line_start=1, line_end=11),
        )
    ]

    # Build a large textbook (>50K chars) with multi-level bookmarks including every excluded section
    sections = [
        ("1.1 数据库系统概述", 1, "数据库基本概念与数据管理发展历程。"),
        ("1.5 数据库系统的组成", 28, "数据库系统由硬件平台、数据库、DBMS、应用系统与DBA组成。"),
        ("2.1 关系数据结构", 42, "关系模型的数据结构与域、笛卡尔积定义。"),
        ("2.5 关系演算", 67, "元组关系演算语言ALPHA与域关系演算语言QBE。"),
        ("3.1 SQL概述", 85, "SQL集数据定义、查询、操纵与控制于一体。"),
        ("4.1 数据库安全性概述", 130, "存取控制与DAC/MAC机制。"),
        ("5.1 实体完整性", 155, "PRIMARY KEY与主码非空唯一性规则。"),
        ("5.5 断言", 172, "CREATE ASSERTION 定义跨表通用完整性约束。"),
        ("5.6 触发器", 176, "CREATE TRIGGER 事件-条件-动作(ECA)规则。"),
        ("5.7 完整性约束命名子句与违约处理", 181, "CONSTRAINT命名及CASCADE/NO ACTION策略。"),
        ("6.2.5 BCNF", 195, "每一个决定因素都包含码。"),
        ("6.2.7 多值依赖", 201, "设R(U)关系模式，X->->Y多值依赖的严格定义与性质。"),
        ("6.2.8 4NF", 204, "第四范式要求消除非平凡且非函数依赖的多值依赖。"),
        ("6.5.4 模式分解的算法", 218, "无损连接性与保持函数依赖分解的合成算法。"),
        ("7.3.3 E-R图向关系模型的转换", 231, "实体型与1:1、1:n、m:n联系向关系模式的映射规则。"),
        ("7.3.4 数据模型的优化", 235, "确定数据依赖、消除冗余联系、水平/垂直分解优化。"),
        ("11.1 并发控制概述", 310, "封锁协议与两段锁2PL。"),
    ]
    book_outlines: list[dict[str, Any]] = []
    ord_counter = 1
    for idx, (title, page, body) in enumerate(sections, start=1):
        level = 3 if title.count(".") >= 2 else 2
        filler = f"{title} 教材正文详解：{body} " + ("关系数据库理论与工程实践背景阐述。" * 120)
        # Split into 2 chunks per section so textbook comfortably exceeds 45K direct-read ceiling
        c1_ord = ord_counter
        chunks.append(
            _make_chunk(
                cid=f"c-book-{ord_counter}",
                nb=nb,
                sid=book_id,
                filename="数据库系统概论(第6版).pdf",
                ordinal=ord_counter,
                text=f"{title}\n{body}\n" + ("教材详细论证。" * 95),
                locator=PdfLocator(kind="pdf", page=page),
            )
        )
        ord_counter += 1
        chunks.append(
            _make_chunk(
                cid=f"c-book-{ord_counter}",
                nb=nb,
                sid=book_id,
                filename="数据库系统概论(第6版).pdf",
                ordinal=ord_counter,
                text=filler[:760],
                locator=PdfLocator(kind="pdf", page=page + 1),
            )
        )
        ord_counter += 1
        book_outlines.append(
            {
                "node_id": f"N{idx}",
                "level": level,
                "title": title,
                "chunk_start": c1_ord,
                "chunk_end": ord_counter - 1,
                "locator": {"kind": "pdf", "page": page},
            }
        )

    chunks.append(
        _make_chunk(
            cid="c-ppt5-1",
            nb=nb,
            sid=ppt5_id,
            filename="第5章 数据库完整性.ppt",
            ordinal=1,
            text="第5章 数据库完整性：5.5 断言 CREATE ASSERTION 与 5.6 触发器 ECA 规则课堂讲解。" + ("完整性PPT扩展说明。" * 240),
            locator=SlideLocator(kind="slide", slide=24),
        )
    )
    chunks.append(
        _make_chunk(
            cid="c-ppt6-1",
            nb=nb,
            sid=ppt6_id,
            filename="第6章 关系数据理论2（新）.pptx",
            ordinal=1,
            text="第6章 关系数据理论：6.2.7 多值依赖、6.2.8 4NF、6.5.4 模式分解的算法。" + ("规范化PPT推导。" * 240),
            locator=SlideLocator(kind="slide", slide=19),
        )
    )

    res = retrieve_multi_source_v2(
        "这门课是数据库系统，我上传了一些课件、教材和期末题型说明。期末不考的一些章节，具体是哪些内容？",
        chunks,
        raw_outlines={book_id: (1, book_outlines)},
        selected_source_ids=[syllabus_id, book_id, ppt5_id, ppt6_id],
        context_tier="balanced",
        is_live=True,
    )

    assert syllabus_id in res.retrieval_trace["pinned_source_ids"]
    assert res.retrieval_trace["second_hop_triggered"] is True
    combined_ev = "\n".join(ev.text for ev in res.evidence)
    expected_excluded = [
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
    ]
    for title in expected_excluded:
        assert title in combined_ev, f"Missing excluded section in evidence: {title}"
        assert title in res.source_manifest_text, f"Missing matched outline digest entry: {title}"
    # Also ensure textbook AND PPTs are read alongside the pinned syllabus
    read_ids = {s["source_id"] for s in res.retrieval_trace["read_sources"]}
    assert {syllabus_id, book_id}.issubset(read_ids)
    assert (ppt5_id in read_ids) or (ppt6_id in read_ids)


def test_turn_service_v4_retrieval_calls_embed_query_with_spec_correctly(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    """Regression guard for turns.py: embed_query_with_spec receives unpacked model_storage_key/hub_runtime/cloud_model_id."""
    import backend.workspace.knowledge.turns as turns_mod

    monkeypatch.setenv("EXAMNOTEBOOK_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("EXAMNOTEBOOK_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("EXAMNOTEBOOK_DISABLE_LOCAL_EMBEDDINGS", "1")

    called_kwargs: list[dict[str, Any]] = []

    def fake_load_chunk_embeddings(conn, *, notebook_id, source_ids, model_name):
        # Return one fake vector keyed to the first chunk in DB so query embedding path runs
        row = conn.execute(
            "SELECT id FROM source_chunks WHERE notebook_id = ? LIMIT 1",
            (notebook_id,),
        ).fetchone()
        if row is None:
            return {}
        return {str(row["id"]): np.array([1.0, 0.0, 0.0, 0.0], dtype=np.float32)}

    def fake_embed_query_with_spec(
        query: str,
        *,
        model_storage_key: str,
        hub_runtime: Any = None,
        cloud_model_id: str | None = None,
    ):
        called_kwargs.append(
            {
                "query": query,
                "model_storage_key": model_storage_key,
                "hub_runtime": hub_runtime,
                "cloud_model_id": cloud_model_id,
            }
        )
        return np.array([1.0, 0.0, 0.0, 0.0], dtype=np.float32)

    monkeypatch.setattr(turns_mod, "load_chunk_embeddings", fake_load_chunk_embeddings)
    monkeypatch.setattr(turns_mod, "embed_query_with_spec", fake_embed_query_with_spec)

    def handler(request: httpx.Request) -> httpx.Response:
        sse = (
            f"data: {json.dumps({'choices': [{'index': 0, 'delta': {'content': 'BCNF 要求决定因素包含超码 [S1]。'}}]}, ensure_ascii=False)}\n\n"
            "data: [DONE]\n\n"
        )
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse)

    monkeypatch.setattr(hub_adapters, "DEFAULT_HUB_TRANSPORT", httpx.MockTransport(handler))

    with TestClient(fastapi_app, base_url="http://127.0.0.1") as client:
        prov = client.post(
            "/api/v1/providers",
            headers=WRITE_HEADERS,
            json={"preset_id": "deepseek", "name": "DS", "api_key": "sk-embed-test-1234", "enabled": True},
        ).json()
        nb = client.post("/api/v1/notebooks", headers=WRITE_HEADERS, json={"title": "向量路径回归"}).json()
        conv = client.post(
            f"/api/v1/notebooks/{nb['id']}/conversations",
            headers=WRITE_HEADERS,
            json={"title": "向量检索"},
        ).json()
        big_text = "# 第一章 关系规范化\nBCNF要求决定因素包含超码。\n\n" + ("关系模型理论推演细节。" * 4200)
        src = client.post(
            f"/api/v1/notebooks/{nb['id']}/sources",
            headers=WRITE_HEADERS,
            files={"file": ("数据库教材.md", big_text.encode("utf-8"), "text/markdown")},
        ).json()
        import time

        for _ in range(80):
            cur = next((s for s in client.get(f"/api/v1/notebooks/{nb['id']}/sources").json() if s["id"] == src["id"]), None)
            if cur and cur["index_status"] == "ready":
                break
            time.sleep(0.05)

        res = client.post(
            f"/api/v1/notebooks/{nb['id']}/conversations/{conv['id']}/turns",
            headers=WRITE_HEADERS,
            json={
                "run_id": str(uuid.uuid4()),
                "question": "BCNF的定义是什么？",
                "mode": "sources_only",
                "selected_source_ids": [src["id"]],
                "provider": "hub",
                "provider_id": prov["id"],
                "model": prov["models"][0]["id"],
                "recipients": dict(primary=prov["recipient_revision"], backup=None, vision=None),
                "response_format": "v4",
            },
        )
        assert res.status_code == 200
        assert "event: completed" in res.text, res.text
        assert len(called_kwargs) == 1
        assert called_kwargs[0]["model_storage_key"]



@pytest.mark.parametrize("kind", ["pdf", "slide"])
@pytest.mark.parametrize("strategy,pin", [("auto", False), ("hybrid", True), ("hybrid", False)])
def test_merged_citation_excerpt_matches_its_actual_page(kind, strategy, pin):
    sid = str(uuid.uuid4())
    chunks = [
        _make_chunk(
            cid=f"part-{i}", sid=sid, filename="合成讲义." + ("pdf" if kind == "pdf" else "pptx"),
            ordinal=i, locator=PdfLocator(page=i) if kind == "pdf" else SlideLocator(slide=i),
            text=f"第{i}页 " + ("青松实验霜叶组终审合格率 73.82% 复核编号 12987" if i == 36
                              else "测量数据需要核对样本基数和计算方法。"),
        )
        for i in range(1, 39)
    ]
    result = retrieve_multi_source_v2(
        "青松实验霜叶组的终审合格率和复核编号？", chunks,
        retrieval_strategy=strategy, pin_source_ids=[sid] if pin else [],
    )
    evidence = next(ev for ev in result.evidence if "12987" in ev.text)
    assert "第1页 " in evidence.text and "第38页 " in evidence.text
    snap = result.citations_by_id[evidence.citation_id]
    assert snap.locator == chunks[35].locator
    assert snap.excerpt == chunks[35].text
    assert "合并片段" in evidence.text
    assert f"【定位摘录】\n{snap.excerpt}\n【定位摘录结束】" in evidence.text
    assert evidence.text.index("第1页 ") < evidence.text.index("【定位摘录】") < evidence.text.index("第38页 ")
    assert evidence.text.count("12987") == 1


@pytest.mark.parametrize("kind", ["pdf", "slide", "docx"])
@pytest.mark.parametrize("size", [12, 38])
@pytest.mark.parametrize("strategy,pin", [("auto", False), ("hybrid", True), ("hybrid", False)])
def test_two_distinct_measurements_have_independent_citation_targets(kind, size, strategy, pin):
    sid = str(uuid.uuid4())
    records = {2: "苍鹭站终测水位为16.75米。", 11: "白鹭站终测水位为11.25米。"}
    chunks = [
        _make_chunk(
            cid=f"station-{i}", sid=sid, filename="测量讲义." + kind, ordinal=i,
            locator={"pdf": PdfLocator(page=i), "slide": SlideLocator(slide=i),
                     "docx": DocxLocator(block_index=i, object_kind="table")}[kind],
            text=f"记录{i:02d}号 " + records.get(i, "操作规程。应核对水尺零点，统一按米登记。"),
        )
        for i in range(1, size + 1)
    ]
    result = retrieve_multi_source_v2(
        "苍鹭站和白鹭站的终测水位各是多少米？分别引用两站的原记录，并计算相差多少米。",
        chunks, retrieval_strategy=strategy, pin_source_ids=[sid] if pin else [],
    )
    assert len(result.evidence) <= 20
    for ch in chunks:
        assert sum(ch.text in ev.text for ev in result.evidence) == 1
    for i, record in records.items():
        ev = next(e for e in result.evidence if record in e.text)
        snap = result.citations_by_id[ev.citation_id]
        assert snap.locator == chunks[i - 1].locator
        assert snap.excerpt == chunks[i - 1].text


@pytest.mark.parametrize("repeated", [True, False])
def test_repeated_generic_pages_do_not_use_up_slots_before_the_two_relevant_records(repeated):
    sid = str(uuid.uuid4())
    chunks = [
        _make_chunk(cid=f"page-{i}", sid=sid, filename="水位.pdf", ordinal=i,
                    locator=PdfLocator(page=i), text=f"记录 {i} " + (
                        "苍鹭站终测水位 16.75" if i == 36 else "白鹭站终测水位 11.25" if i == 37
                        else ("测量" if repeated or i == 3 else "") + "校正标尺和日期。" * 10
                    ))
        for i in range(1, 39)
    ]
    result = retrieve_multi_source_v2("测量讲义中苍鹭站和白鹭站的终测水位是多少？", chunks)
    assert len(result.evidence) < 10
    if not repeated:
        weak = next(ev for ev in result.evidence if "记录 3 " in ev.text)
        assert "【定位摘录】\n记录 3 " in weak.text
    for value, page in [("16.75", 36), ("11.25", 37)]:
        hit = next(ev for ev in result.evidence if value in ev.text)
        assert result.citations_by_id[hit.citation_id].locator == PdfLocator(page=page)


def test_repeated_matches_respect_budget_and_preserve_every_original_chunk():
    sid = str(uuid.uuid4())
    chunks = [
        _make_chunk(cid=f"p-{i}", sid=sid, filename="水位.pdf", ordinal=i,
                    locator=PdfLocator(page=i), text=f"终测水位 记录{i:02d}号。")
        for i in range(1, 43)
    ]
    result = retrieve_multi_source_v2("终测水位有哪些？", chunks)
    assert len(result.evidence) == 20
    assert len(result.ranked) == len(result.citations_by_id) == len(result.evidence)
    for ev, ranked in zip(result.evidence, result.ranked, strict=True):
        snap = result.citations_by_id[ev.citation_id]
        assert snap.locator == ranked.chunk.locator
        assert snap.excerpt in ev.text
    assert all(sum(ch.text in item.text for item in result.evidence) == 1 for ch in chunks)


@pytest.mark.parametrize("strategy", ["auto", "hybrid"])
def test_short_multi_page_sources_cannot_crowd_out_last_matching_page(strategy):
    chunks = [
        _make_chunk(cid=f"{sid}-{page}", sid=sid, filename=f"{sid}.pdf", ordinal=page,
                    locator=PdfLocator(page=page),
                    text=f"{sid} 第{page}页 " + ("霜河站终测水位及复核号 QZ174，水位13.25米。"
                        if sid == "c" and page == 8 else "目录与记录须知。"))
        for sid in ("a", "b", "c") for page in range(1, 9)
    ]
    result = retrieve_multi_source_v2("霜河站终测水位及复核号是什么？", chunks, retrieval_strategy=strategy)
    assert len(result.evidence) <= 20
    assert any(s.source_id == "c" and s.locator.page == 8 and "QZ174" in s.excerpt
               for s in result.citations_by_id.values())


def test_tiny_pdfs_under_direct_read_budget_still_include_every_page():
    chunks = [
        _make_chunk(cid=f"{sid}-{page}", sid=sid, filename=f"{sid}.pdf", ordinal=page,
                    locator=PdfLocator(page=page), text=f"记录-{sid}-{page}。")
        for sid in ("a", "b", "c") for page in range(1, 9)
    ]
    result = retrieve_multi_source_v2("请列出所有记录。", chunks)
    assert result.retrieval_mode == "direct_read"
    assert set(result.retrieval_trace["pinned_source_ids"]) == {"a", "b", "c"}
    assert len(result.evidence) <= 20
    assert all(sum(ch.text in hit.chunk.text for hit in result.ranked) == 1 for ch in chunks)


def test_earlier_file_repeated_matches_cannot_starve_later_file_citations():
    chunks = [
        _make_chunk(cid=f"{sid}-{page}", sid=sid, filename=f"{sid}.pdf", ordinal=page,
                    locator=PdfLocator(page=page), text=f"记录-{sid}-{page}。" + (
                        "苍鹭站终测水位16.75米" if sid == "b" and page == 8 else
                        "白鹭站终测水位11.25米" if sid == "b" and page == 9 else
                        "终测水位" if sid == "a" else "目录"
                    ))
        for sid, pages in (("a", 25), ("b", 9)) for page in range(1, pages + 1)
    ]
    res = retrieve_multi_source_v2("苍鹭站和白鹭站的终测水位相差多少？", chunks)
    assert len(res.evidence) <= 20
    for page, value in ((8, "16.75"), (9, "11.25")):
        hit = next(ev for ev in res.evidence if value in ev.text)
        assert res.citations_by_id[hit.citation_id].locator == PdfLocator(page=page)


@pytest.mark.parametrize("selected", [[], ["a"]])
def test_explicit_selection_limits_retrieval_even_with_extra_chunks(selected):
    chunks = [_make_chunk(cid=s, sid=s, filename=f"{s}.pdf", ordinal=1,
                          locator=PdfLocator(page=1), text=f"合格率-{s}") for s in ("a", "b")]
    manifest, _ = build_selected_sources_manifest(chunks, selected_source_ids=selected)
    assert [m.source_id for m in manifest] == selected
    result = retrieve_multi_source_v2("合格率是多少？", chunks, selected_source_ids=selected)
    assert [m.source_id for m in result.manifest_items] == selected
    assert "b.pdf" not in result.source_manifest_text
    assert all("合格率-b" not in hit.text for hit in result.evidence)
