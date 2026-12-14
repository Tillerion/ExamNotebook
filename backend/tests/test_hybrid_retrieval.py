"""Tests for semantic chunking, local ONNX embeddings, hybrid RRF retrieval, and direct-read turns."""

from __future__ import annotations

import json
import time
import uuid
from pathlib import Path

import httpx
import numpy as np
import pytest
from fastapi.testclient import TestClient

from backend.app import app as fastapi_app
from backend.workspace.db import WorkspaceManager
from backend.workspace.knowledge import provider as knowledge_provider
from backend.workspace.knowledge.chunk import chunk_segments, extract_source_outline
from backend.workspace.knowledge.contracts import (
    INDEX_VERSION,
    MAX_CHUNK_CHARS,
    RESPONSES_MAX_EVIDENCE_CHARS,
    RESPONSES_TOP_K,
    StoredChunk,
    TextLocator,
)
from backend.workspace.knowledge.embeddings import (
    DISABLE_EMBEDDINGS_ENV,
    backfill_source_embeddings_sync,
    embed_passages,
    embed_query,
    find_sources_missing_embeddings,
    load_chunk_embeddings,
)
from backend.workspace.knowledge.extract import extract_source
from backend.workspace.knowledge.index_store import (
    load_current_chunks,
    load_source_outlines,
)
from backend.workspace.knowledge.retrieval import (
    build_direct_read_blocks,
    format_outlines_map,
    retrieve_hybrid,
)

WRITE_HEADERS = {
    "Origin": "http://127.0.0.1:8146",
    "X-ExamNotebook-Action": "workspace",
}


def _make_sample_exam_markdown() -> str:
    return "\n".join(
        [
            "# 西方经济学核心考点复习",
            "",
            "---",
            "",
            "## 第一章 需求、供给与均衡价格",
            "",
            "需求法则指出，在其他条件不变的情况下，商品价格与需求量呈反向变动关系。",
            "",
            "供给法则指出，商品价格与供给量呈同向变动关系。市场均衡发生在需求量等于供给量的价格水平。",
            "",
            "---",
            "",
            "### 典型计算题 1：税收归宿",
            "",
            "**题目**：已知某商品需求函数为 $Q_d = 100 - 2P$，供给函数为 $Q_s = -20 + 2P$。若政府向生产者征收每单位 10 元的从量税，试求税后均衡价格、交易量以及买卖双方各自承担的税负。",
            "",
            "**【标准解答】**",
            "",
            "1. 税前均衡：$100 - 2P = -20 + 2P \\Rightarrow P_0 = 30, Q_0 = 40$。",
            "2. 征税后生产者实际获得 $P_s = P_d - 10$，代入供给函数得 $Q_s = -20 + 2(P_d - 10) = 2P_d - 40$。",
            "3. 联立求解：$100 - 2P_d = 2P_d - 40 \\Rightarrow P_d = 35, P_s = 25, Q_1 = 30$。",
            "4. 买方承担 $35 - 30 = 5$ 元，卖方承担 $30 - 25 = 5$ 元，因为该点供需斜率绝对值相等。",
            "",
            "---",
            "",
            "## 第二章 消费者效用理论",
            "",
            "基数效用论假设效用可以精确计量，核心规律是边际效用递减规律。",
            "",
            "序数效用论通过无差异曲线与预算约束线分析消费者均衡，均衡条件为 $MRS_{12} = \\frac{P_1}{P_2}$。",
            "",
            "### 典型计算题 2：效用最大化",
            "",
            "**题目**：设某消费者效用函数为 $U = X^{0.5} Y^{0.5}$，收入 $M = 200$，价格 $P_X = 4, P_Y = 5$，求最优消费组合。",
            "",
            "**【标准解答】**",
            "",
            "由柯布-道格拉斯效用函数性质，消费者将一半收入用于 $X$，一半用于 $Y$，故 $X^* = 100/4 = 25$，$Y^* = 100/5 = 20$。",
            "",
            "## 第三章 生产与成本理论",
            "",
            "短期生产函数呈现边际报酬递减规律，总产量、平均产量与边际产量之间存在严格对应关系。",
            "",
            "长期平均成本曲线（LAC）是无数条短期平均成本曲线（SAC）的包络线，反映规模经济与规模不经济。",
            "",
            "## 第四章 市场结构与博弈论",
            "",
            "完全竞争市场短期均衡条件为 $P = MR = SMC$，停止营业点为 $P = \\min AVC$。",
            "",
            "垄断市场中边际收益低于价格，厂商按 $MR = MC$ 决定产量并产生无谓损失（DWL）。",
            "",
            "寡头市场常用古诺模型、斯塔克尔伯格模型与囚徒困境分析企业间的策略互动。",
        ]
    )


def test_semantic_chunking_keeps_problem_and_solution_cohesive_and_extracts_outline(
    tmp_path: Path,
):
    md_path = tmp_path / "exam_notes.md"
    # Exceed SEMANTIC_MERGE_MIN_DOC_CHARS (1,200) to exercise full section merging.
    long_doc = _make_sample_exam_markdown() + "\n\n## 第五章 宏观经济补充\n\n" + (
        "国民收入核算体系通过支出法与收入法衡量国内生产总值，IS-LM模型刻画产品市场与货币市场同时均衡。" * 5
    )
    md_path.write_text(long_doc, encoding="utf-8")

    segments = extract_source("markdown", md_path)
    drafts = chunk_segments(segments)

    # No standalone horizontal rule noise chunks.
    assert all(d.text.strip() != "---" for d in drafts)
    # Cohesive merging keeps chunks compact instead of fragmenting every paragraph/step.
    assert 4 <= len(drafts) <= 16
    assert all(len(d.text) <= MAX_CHUNK_CHARS for d in drafts)

    # Problem 1 statement and its standard solution stay together in the same chunk.
    tax_chunks = [d for d in drafts if "税收归宿" in d.text or "从量税" in d.text]
    assert tax_chunks
    assert any("【标准解答】" in d.text and "买方承担" in d.text for d in tax_chunks)

    # Exact line locators remain monotonically valid.
    for draft in drafts:
        assert isinstance(draft.locator, TextLocator)
        assert draft.locator.line_start >= 1
        assert draft.locator.line_end >= draft.locator.line_start

    # Compact outline captures chapter and problem headings.
    outline = extract_source_outline(drafts)
    titles = [str(item["title"]) for item in outline]
    assert any("第一章" in t for t in titles)
    assert any("第二章" in t for t in titles)
    assert any("第三章" in t for t in titles)
    assert any("第四章" in t for t in titles)


def test_direct_read_blocks_cover_full_document_within_20_blocks_without_filename_leak():
    chunks: list[StoredChunk] = []
    for src_idx in range(1, 4):
        src_id = f"src-{src_idx}"
        filename = f"SECRET_EXAM_NOTE_{src_idx}.md"
        for ordinal in range(1, 12):
            heading = f"## 第{ordinal}节 核心知识点 {src_idx}-{ordinal}\n" if ordinal % 2 == 1 else ""
            body = f"{heading}资料{src_idx}第{ordinal}段正文内容：" + ("核心经济原理推导与例题说明。" * 24)
            chunks.append(
                StoredChunk(
                    id=f"{src_id}-c{ordinal}",
                    notebook_id="nb-1",
                    source_id=src_id,
                    source_version=1,
                    index_version=INDEX_VERSION,
                    ordinal=ordinal,
                    locator=TextLocator(
                        kind="text",
                        line_start=ordinal * 10,
                        line_end=ordinal * 10 + 8,
                    ),
                    text=body,
                    filename=filename,
                )
            )

    total_chars = sum(len(c.text) for c in chunks)
    assert 10_000 <= total_chars <= 30_000

    blocks = build_direct_read_blocks(chunks, max_blocks=RESPONSES_TOP_K)
    assert 3 <= len(blocks) <= RESPONSES_TOP_K

    joined_all = "\n".join(b.full_text for b in blocks)
    # 100% of every chunk is preserved in direct-read mode.
    for chunk in chunks:
        assert chunk.text in joined_all

    # Privacy invariant: local filenames never leak into outbound full_text.
    for src_idx in range(1, 4):
        assert f"SECRET_EXAM_NOTE_{src_idx}.md" not in joined_all

    # Every block has valid excerpt <= MAX_CHUNK_CHARS and valid line locator.
    for blk in blocks:
        assert 1 <= len(blk.excerpt) <= MAX_CHUNK_CHARS
        assert isinstance(blk.locator, TextLocator)
        assert blk.locator.line_end >= blk.locator.line_start

    # Multi-source anonymized outline map also avoids filename leakage.
    outline_map = format_outlines_map(
        [
            ["第一章 需求与供给", "第二章 效用论"],
            ["第一章 国民收入核算", "第二章 IS-LM 模型"],
        ]
    )
    assert outline_map is not None
    assert "资料 1" in outline_map and "资料 2" in outline_map
    assert "SECRET_EXAM_NOTE" not in outline_map


def test_hybrid_retrieval_24_sources_250k_chars_real_local_bge_embeddings(
    monkeypatch: pytest.MonkeyPatch,
):
    """Benchmark local BAAI/bge-small-zh-v1.5 + RRF hybrid search on a 24-source ~250k-char corpus."""
    monkeypatch.delenv(DISABLE_EMBEDDINGS_ENV, raising=False)

    filler_topics = [
        ("数据结构_红黑树.md", "红黑树是一种自平衡二叉查找树，通过节点红黑着色与左旋右旋操作保证最坏时间复杂度为对数级，广泛应用于关联容器和内核调度器。"),
        ("计算机网络_拥塞控制.md", "TCP拥塞控制包含慢启动、拥塞避免、快重传和快恢复四个阶段，通过维护拥塞窗口动态探测链路带宽并避免网络崩溃。"),
        ("操作系统_虚拟内存.md", "现代操作系统采用请求分页与页表缓冲机制实现虚拟地址到物理地址的映射，缺页中断发生时由页面置换算法淘汰冷页。"),
        ("线性代数_特征值分解.md", "实对称矩阵一定可以正交对角化，不同特征值对应的特征向量彼此正交，这一性质是主成分分析与二次型化简的理论基础。"),
        ("概率论_中心极限定理.md", "独立同分布随机变量在方差有限的条件下，其标准化样本均值随着样本容量趋于无穷大依分布收敛于标准正态分布。"),
        ("数据库系统_事务隔离.md", "多版本并发控制通过维护历史版本快照与读视图，在不阻塞读操作的前提下实现可重复读隔离级别并防止不可重复读现象。"),
        ("编译原理_语法分析.md", "自底向上移进归约分析器根据构造好的分析表决定移进终结符还是按产生式归约非终结符，直到归约为文法开始符号。"),
        ("计量经济学_内生性.md", "当解释变量与随机扰动项存在相关性时，普通最小二乘估计量将失去一致性，需要寻找满足相关性与外生性的工具变量执行两阶段估计。"),
    ]

    chunks: list[StoredChunk] = []
    # Build 24 sources x 15 chunks x ~700 chars ≈ 252,000 characters total.
    for src_idx in range(1, 25):
        topic_file, topic_seed = filler_topics[(src_idx - 1) % len(filler_topics)]
        filename = f"第{src_idx:02d}讲_{topic_file}"
        src_id = f"bench-src-{src_idx:02d}"
        for ordinal in range(1, 16):
            text = f"【{filename} 第{ordinal}节】" + (
                f"第{src_idx}讲第{ordinal}小节详细阐述：{topic_seed} "
                f"本节结合课程案例编号 C{src_idx:02d}-{ordinal:02d} 展开推导与课后思考分析。"
                * 8
            )
            text = text[:700]
            chunks.append(
                StoredChunk(
                    id=f"{src_id}-c{ordinal:02d}",
                    notebook_id="nb-bench",
                    source_id=src_id,
                    source_version=1,
                    index_version=INDEX_VERSION,
                    ordinal=ordinal,
                    locator=TextLocator(
                        kind="text",
                        line_start=(ordinal - 1) * 20 + 1,
                        line_end=ordinal * 20,
                    ),
                    text=text,
                    filename=filename,
                )
            )

    # Plant 3 realistic economics needles across different sources.
    needle_tax = StoredChunk(
        id="bench-src-03-needle-tax",
        notebook_id="nb-bench",
        source_id="bench-src-03",
        source_version=1,
        index_version=INDEX_VERSION,
        ordinal=99,
        locator=TextLocator(kind="text", line_start=310, line_end=325),
        text=(
            "## 税收等价性与税负转嫁规律\n"
            "从量税的税收等价性原理表明：无论税法规定向生产者征收还是向消费者征收，只要供需曲线不变，"
            "税后的实际市场交易量与税负分担比例完全相同。具体而言，税负归宿由供给弹性与需求弹性的相对大小决定，"
            "价格弹性更缺乏（更陡峭）的一方难以通过调整数量躲避税收，因此承担更大比例的实际税收负担。"
        ),
        filename="第03讲_微观经济学_税收归宿.md",
    )
    needle_giffen = StoredChunk(
        id="bench-src-11-needle-giffen",
        notebook_id="nb-bench",
        source_id="bench-src-11",
        source_version=1,
        index_version=INDEX_VERSION,
        ordinal=99,
        locator=TextLocator(kind="text", line_start=410, line_end=424),
        text=(
            "## 吉芬商品的特殊性质\n"
            "吉芬商品是一类极其特殊的低档必需品。当这类商品的市场价格上升时，消费者的实际购买力大幅下降，"
            "负方向的收入效应绝对值超过了替代效应，导致消费者的需求量不但没有减少反而出现上升，"
            "表现为一条向右上方倾斜的异常需求曲线。"
        ),
        filename="第11讲_微观经济学_消费者行为.md",
    )
    needle_liquidity = StoredChunk(
        id="bench-src-19-needle-liquidity",
        notebook_id="nb-bench",
        source_id="bench-src-19",
        source_version=1,
        index_version=INDEX_VERSION,
        ordinal=99,
        locator=TextLocator(kind="text", line_start=510, line_end=525),
        text=(
            "## 凯恩斯流动性陷阱\n"
            "流动性陷阱是指当经济衰退导致名义利率降至接近零的下限区间时，市场普遍预期利率不会继续下降而债券价格只跌不涨，"
            "公众宁愿将所有新增货币以现金形式持有，货币需求曲线变为水平。此时扩张性货币政策完全失效，必须依靠积极的财政政策拉动总需求。"
        ),
        filename="第19讲_宏观经济学_货币政策.md",
    )
    chunks.extend([needle_tax, needle_giffen, needle_liquidity])

    total_corpus_chars = sum(len(c.text) for c in chunks)
    assert total_corpus_chars >= 240_000, f"Expected >=240k chars, got {total_corpus_chars}"

    # Embed all ~363 chunks locally on CPU via BAAI/bge-small-zh-v1.5.
    embedded = embed_passages([c.text for c in chunks])
    assert embedded is not None
    model_name, dim, packed_vectors = embedded
    assert dim == 512 and len(packed_vectors) == len(chunks)
    chunk_embeddings = {
        chunk.id: np.frombuffer(blob, dtype=np.float32)
        for chunk, blob in zip(chunks, packed_vectors, strict=True)
    }

    # Query 1: conversational zero-keyword-overlap semantic paraphrase for tax incidence.
    t0 = time.perf_counter()
    q1 = "政府对商品征税到底买家还是卖家更吃亏？"
    ranked1, mode1 = retrieve_hybrid(
        q1,
        chunks,
        query_embedding=embed_query(q1),
        chunk_embeddings=chunk_embeddings,
        top_k=RESPONSES_TOP_K,
        max_evidence_chars=RESPONSES_MAX_EVIDENCE_CHARS,
    )
    elapsed_q1 = time.perf_counter() - t0
    assert mode1 == "hybrid"
    top5_ids_1 = [item.chunk.id for item in ranked1[:5]]
    assert needle_tax.id in top5_ids_1, f"Expected tax needle in top-5, got {top5_ids_1}"
    assert elapsed_q1 < 3.0, f"Hybrid search took too long: {elapsed_q1:.2f}s"

    # Query 2: conversational paraphrase for Giffen good (no word "吉芬").
    q2 = "什么东西越涨价大家反而买得越多？"
    ranked2, mode2 = retrieve_hybrid(
        q2,
        chunks,
        query_embedding=embed_query(q2),
        chunk_embeddings=chunk_embeddings,
        top_k=RESPONSES_TOP_K,
        max_evidence_chars=RESPONSES_MAX_EVIDENCE_CHARS,
    )
    assert mode2 == "hybrid"
    top5_ids_2 = [item.chunk.id for item in ranked2[:5]]
    assert needle_giffen.id in top5_ids_2, f"Expected giffen needle in top-5, got {top5_ids_2}"

    # Query 3: conversational paraphrase for liquidity trap (no words "凯恩斯"/"流动性陷阱").
    q3 = "利率跌到接近零以后央行继续放水还有用吗？"
    ranked3, mode3 = retrieve_hybrid(
        q3,
        chunks,
        query_embedding=embed_query(q3),
        chunk_embeddings=chunk_embeddings,
        top_k=RESPONSES_TOP_K,
        max_evidence_chars=RESPONSES_MAX_EVIDENCE_CHARS,
    )
    assert mode3 == "hybrid"
    top5_ids_3 = [item.chunk.id for item in ranked3[:5]]
    assert needle_liquidity.id in top5_ids_3, f"Expected liquidity needle in top-5, got {top5_ids_3}"

    # Query 4: completely off-topic question must still refuse cleanly with 0 hits.
    q_off = "量子纠缠态在贝尔不等式实验中的违背如何验证？"
    ranked_off, mode_off = retrieve_hybrid(
        q_off,
        chunks,
        query_embedding=embed_query(q_off),
        chunk_embeddings=chunk_embeddings,
        top_k=RESPONSES_TOP_K,
        max_evidence_chars=RESPONSES_MAX_EVIDENCE_CHARS,
    )
    assert mode_off == "hybrid"
    assert ranked_off == [], f"Expected 0 hits for off-topic query, got {[r.chunk.id for r in ranked_off]}"


def test_migration_7_embedding_persistence_and_backfill(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    data_dir = tmp_path / "data"
    config_dir = tmp_path / "config"
    monkeypatch.setenv("EXAMNOTEBOOK_DATA_DIR", str(data_dir))
    monkeypatch.setenv("EXAMNOTEBOOK_CONFIG_DIR", str(config_dir))
    # First index with embeddings disabled to simulate a pre-upgrade ready source.
    monkeypatch.setenv(DISABLE_EMBEDDINGS_ENV, "1")

    with TestClient(fastapi_app, base_url="http://127.0.0.1:8146") as client:
        nb = client.post(
            "/api/v1/notebooks",
            headers=WRITE_HEADERS,
            json={"title": "微观经济学测试课"},
        ).json()
        src = client.post(
            f"/api/v1/notebooks/{nb['id']}/sources",
            headers=WRITE_HEADERS,
            files={
                "file": (
                    "复习提纲.md",
                    _make_sample_exam_markdown().encode("utf-8"),
                    "text/markdown",
                )
            },
        ).json()
        for _ in range(50):
            sources = client.get(f"/api/v1/notebooks/{nb['id']}/sources").json()
            cur = next(s for s in sources if s["id"] == src["id"])
            if cur["index_status"] == "ready":
                break
            time.sleep(0.05)
        assert cur["index_status"] == "ready"

    manager = WorkspaceManager()
    with manager.lease() as store:
        with store.transaction(write=False) as conn:
            chunks = load_current_chunks(conn, nb["id"], [src["id"]])
            outlines = load_source_outlines(conn, nb["id"], [src["id"]])
            missing = find_sources_missing_embeddings(conn)
            assert len(chunks) >= 4
            assert src["id"] in outlines
            assert len(outlines[src["id"]][1]) >= 4
            assert any(item[1] == src["id"] for item in missing)
            assert load_chunk_embeddings(conn, notebook_id=nb["id"], source_ids=[src["id"]]) == {}

    # Now enable local embeddings and run lazy background backfill.
    monkeypatch.delenv(DISABLE_EMBEDDINGS_ENV, raising=False)
    inserted = backfill_source_embeddings_sync(
        manager,
        initial_root=data_dir,
        notebook_id=nb["id"],
        source_id=src["id"],
        source_version=int(src["version"]),
    )
    assert inserted == len(chunks)
    with manager.lease() as store:
        with store.transaction(write=False) as conn:
            loaded = load_chunk_embeddings(conn, notebook_id=nb["id"], source_ids=[src["id"]])
            assert len(loaded) == len(chunks)
            assert all(vec.shape == (512,) for vec in loaded.values())
            assert find_sources_missing_embeddings(conn) == []


def _parse_sse_events(body: str) -> list[tuple[str, dict]]:
    events: list[tuple[str, dict]] = []
    event_name = ""
    data_lines: list[str] = []
    for raw_line in body.splitlines():
        line = raw_line.strip()
        if not line:
            if event_name and data_lines:
                events.append((event_name, json.loads("\n".join(data_lines))))
            event_name = ""
            data_lines = []
            continue
        if line.startswith("event:"):
            event_name = line[len("event:") :].strip()
        elif line.startswith("data:"):
            data_lines.append(line[len("data:") :].strip())
    return events


def _sse_completed_response(payload: dict) -> bytes:
    output_text = json.dumps(payload, ensure_ascii=False)
    response_obj = {
        "id": "resp_test_direct_read",
        "status": "completed",
        "model": "gpt-5-mini-visible",
        "output": [
            {
                "type": "message",
                "role": "assistant",
                "content": [{"type": "output_text", "text": output_text}],
            }
        ],
        "usage": {"input_tokens": 1200, "output_tokens": 180},
    }
    return (
        f"event: response.completed\n"
        f"data: {json.dumps({'type': 'response.completed', 'response': response_obj}, ensure_ascii=False)}\n\n"
    ).encode("utf-8")


def test_responses_turn_direct_read_and_offtopic_refusal(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setenv("EXAMNOTEBOOK_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("EXAMNOTEBOOK_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv(knowledge_provider.WORKSPACE_RESPONSES_ENV, "1")
    monkeypatch.setenv(DISABLE_EMBEDDINGS_ENV, "1")

    recorded_bodies: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/models"):
            return httpx.Response(
                200,
                json={"models": [{"slug": "gpt-5-mini-visible", "visibility": "list"}]},
            )
        body = json.loads(request.content.decode("utf-8"))
        recorded_bodies.append(body)
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=_sse_completed_response(
                {
                    "parts": [
                        {
                            "origin": "course",
                            "markdown": "本资料包含供需均衡与税收归宿 [S1]、效用最大化 [S2] 以及市场结构 [S3] 等核心章节。",
                            "citation_ids": ["S1", "S2", "S3"],
                        }
                    ]
                }
            ),
        )

    monkeypatch.setattr(
        knowledge_provider,
        "DEFAULT_RESPONSES_TRANSPORT",
        httpx.MockTransport(handler),
    )
    monkeypatch.setattr(
        knowledge_provider.subscription,
        "grant",
        lambda: {"access_token": "tok_synthetic", "account_id": "acct_1", "expires_at": 9_999_999_999},
    )

    with TestClient(fastapi_app, base_url="http://127.0.0.1:8146") as client:
        nb = client.post(
            "/api/v1/notebooks",
            headers=WRITE_HEADERS,
            json={"title": "西方经济学冲刺"},
        ).json()
        conv = client.post(
            f"/api/v1/notebooks/{nb['id']}/conversations",
            headers=WRITE_HEADERS,
            json={"title": "直读验收"},
        ).json()

        # Upload a ~2.5k char multi-chapter markdown document (> 1.2k chars -> triggers Direct-Read).
        secret_name = "SECRET_ECON_REVIEW_2026.md"
        src = client.post(
            f"/api/v1/notebooks/{nb['id']}/sources",
            headers=WRITE_HEADERS,
            files={
                "file": (
                    secret_name,
                    (_make_sample_exam_markdown() + "\n\n" + _make_sample_exam_markdown()).encode("utf-8"),
                    "text/markdown",
                )
            },
        ).json()

        # Wait for background indexing to settle.
        for _ in range(50):
            sources = client.get(f"/api/v1/notebooks/{nb['id']}/sources").json()
            cur = next(s for s in sources if s["id"] == src["id"])
            if cur["index_status"] == "ready":
                break
            time.sleep(0.05)
        assert cur["index_status"] == "ready"

        turns_url = f"/api/v1/notebooks/{nb['id']}/conversations/{conv['id']}/turns"

        # 1) Direct-Read overview query: full text packed into S1..SN, retrieval_mode == "direct_read"
        r1 = client.post(
            turns_url,
            headers=WRITE_HEADERS,
            json={
                "run_id": str(uuid.uuid4()),
                "question": "总结这份资料的核心章节和计算大题",
                "mode": "sources_only",
                "selected_source_ids": [src["id"]],
                "provider": "responses",
            },
        )
        assert r1.status_code == 200
        events1 = _parse_sse_events(r1.text)
        assert events1[-1][0] == "completed"
        asst1 = events1[-1][1]["messages"][1]["content_json"]
        assert asst1["retrieval_mode"] == "direct_read"
        assert [c["citation_id"] for c in asst1["citations"]] == ["S1", "S2", "S3"]
        assert len(recorded_bodies) == 1

        outbound_str = json.dumps(recorded_bodies[0], ensure_ascii=False)
        assert secret_name not in outbound_str
        assert "西方经济学冲刺" not in outbound_str
        assert "古诺模型" in outbound_str  # Deep end-of-document content is visible via direct-read!
        assert "税收归宿" in outbound_str

        # 2) Off-topic sources_only query must STILL short-circuit with 0 LLM calls.
        r2 = client.post(
            turns_url,
            headers=WRITE_HEADERS,
            json={
                "run_id": str(uuid.uuid4()),
                "question": "量子力学薛定谔猫佯谬的数学推导是什么？",
                "mode": "sources_only",
                "selected_source_ids": [src["id"]],
                "provider": "responses",
            },
        )
        assert r2.status_code == 200
        events2 = _parse_sse_events(r2.text)
        assert events2[-1][0] == "completed"
        asst2 = events2[-1][1]["messages"][1]["content_json"]
        assert asst2["parts"][0]["origin"] == "insufficient"
        assert asst2["citations"] == []
        assert len(recorded_bodies) == 1  # No extra LLM call made!
