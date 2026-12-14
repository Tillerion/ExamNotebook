"""Focused unit and Chinese corpus evaluation tests for knowledge retrieval."""

from __future__ import annotations

import pytest

from backend.tests.fixtures.knowledge.dataset import (
    filter_candidate_chunks,
    load_evaluation_fixture_pack,
    locator_matches,
)
from backend.workspace.common import WorkspaceError
from backend.workspace.knowledge.contracts import (
    INDEX_VERSION,
    MAX_CANDIDATE_CHUNKS,
    MAX_EVIDENCE_CHARS,
    MAX_SELECTED_SOURCES,
    TOP_K,
    StoredChunk,
    TextLocator,
)
from backend.workspace.knowledge.retrieval import (
    DEFAULT_MIN_SCORE,
    extract_char_ngrams,
    normalize_for_matching,
    retrieve,
)


def _chunk(
    chunk_id: str,
    text: str,
    *,
    notebook_id: str = "nb-1",
    source_id: str = "src-1",
    source_version: int = 1,
    index_version: int = INDEX_VERSION,
    ordinal: int = 1,
    filename: str = "notes.txt",
) -> StoredChunk:
    return StoredChunk(
        id=chunk_id,
        notebook_id=notebook_id,
        source_id=source_id,
        source_version=source_version,
        index_version=index_version,
        ordinal=ordinal,
        locator=TextLocator(kind="text", line_start=ordinal, line_end=ordinal),
        text=text,
        filename=filename,
    )


class _CancelledProbeError(Exception):
    pass


def test_normalization_and_word_feature_scope_preserve_original_excerpt():
    raw_text = "ＧＲＯＵＰＢＹ\t\n  用来按指定键分组，不改原文！"
    assert normalize_for_matching(raw_text) == "groupby 用来按指定键分组,不改原文!"

    features = extract_char_ngrams("用GROUPBY，分组！")
    assert "gr" in features
    assert "gro" in features
    assert "分组" in features
    assert all("，" not in feat and "！" not in feat and " " not in feat for feat in features)
    assert "用g" not in features
    assert "y分" not in features

    chunk = _chunk("c1", raw_text)
    results = retrieve("groupby 用来做什么", [chunk], min_score=0.01)
    assert len(results) == 1
    assert results[0].chunk.text == raw_text


def test_no_shared_features_or_empty_query_returns_empty_even_at_zero_threshold():
    chunks = [_chunk("c1", "市场均衡价格由供给曲线与需求曲线共同决定。")]
    assert retrieve("卷积神经网络图像分类", chunks, min_score=0.0) == []
    assert retrieve("   ", chunks, min_score=0.0) == []
    assert retrieve("a b c", chunks, min_score=0.0) == []
    assert retrieve("市场均衡", [], min_score=0.0) == []


def test_deterministic_tie_break_orders_by_source_id_then_ordinal():
    same_text = "缺失值填补常用 fillna 函数完成。"
    chunks = [
        _chunk("c-b2", same_text, source_id="src-b", ordinal=2),
        _chunk("c-a2", same_text, source_id="src-a", ordinal=2),
        _chunk("c-a1", same_text, source_id="src-a", ordinal=1),
        _chunk("c-b1", same_text, source_id="src-b", ordinal=1),
    ]
    results = retrieve("缺失值填补用什么函数", chunks, min_score=0.01)
    assert [(r.chunk.source_id, r.chunk.ordinal) for r in results] == [
        ("src-a", 1),
        ("src-a", 2),
        ("src-b", 1),
        ("src-b", 2),
    ]
    assert len({round(r.score, 12) for r in results}) == 1


def test_evidence_limits_cap_top_k_and_total_chars_without_truncating_chunks():
    many_chunks = [
        _chunk(f"c-{i}", f"均衡价格计算方法说明第{i}条。", source_id="src-1", ordinal=i)
        for i in range(1, 9)
    ]
    top_results = retrieve("均衡价格计算方法", many_chunks, min_score=0.01)
    assert len(top_results) == TOP_K

    # Oversized chunks test the 4,000-char total cap without splitting individual chunks.
    big_body = "需求曲线与均衡价格分析。" * 150  # 1,800 chars each
    small_body = "需求曲线与均衡价格简要说明。"
    mixed_sizes = [
        _chunk("big-1", big_body, source_id="src-1", ordinal=1),
        _chunk("big-2", big_body, source_id="src-1", ordinal=2),
        _chunk("big-3", big_body, source_id="src-1", ordinal=3),
        _chunk("small-4", small_body, source_id="src-1", ordinal=4),
    ]
    budgeted = retrieve("需求曲线与均衡价格", mixed_sizes, min_score=0.01)
    assert sum(len(item.chunk.text) for item in budgeted) <= MAX_EVIDENCE_CHARS
    assert all(
        item.chunk.text in (big_body, small_body) for item in budgeted
    )
    assert len(budgeted) == 3  # two 1,800-char chunks + one small chunk


def test_offline_definition_ranks_direct_evidence_and_merges_overlapping_excerpts():
    explanation = (
        "吉芬商品是价格上升时需求量反而增加的商品。"
        "它必须同时满足低档品、收入效应强于替代效应。"
        "价格上涨挤压实际购买力，于是消费者增加对此商品的需求。"
    )
    chunks = [
        _chunk("exercise", "吉芬商品是什么？", ordinal=1),
        _chunk("definition", explanation, ordinal=2),
        _chunk(
            "overlap",
            explanation[18:] + "参见本章小结。",
            ordinal=3,
        ),
        _chunk("repeat", explanation, ordinal=8),
        _chunk(
            "contrast",
            "吉芬商品不同于炫耀性消费品，关键机制是实际购买力下降。",
            source_id="another-book",
        ),
    ]
    results = retrieve("吉芬商品是什么？", chunks, prefer_explanations=True)
    ids = [item.chunk.id for item in results]
    assert ids[0] == "definition"
    assert "contrast" in ids
    assert "overlap" not in ids and "repeat" not in ids
    assert "exercise" not in ids or ids.index("exercise") > ids.index("contrast")
    assert results[0].chunk.text == explanation


def test_offline_definition_does_not_return_question_as_its_only_evidence():
    chunks = [_chunk("exercise", "# 吉芬商品自测\n什么是吉芬商品？\n吉芬商品与一般低档品有哪些区别？")]
    assert retrieve("吉芬商品是什么？", chunks, prefer_explanations=True) == []


def test_offline_matching_references_can_include_question_and_all_matching_anchors():
    chunks = [
        _chunk("question", "什么是吉芬商品？"),
        _chunk("first", "吉芬商品是需求量会随价格上升而增加的商品。", ordinal=4),
        _chunk("reprint", "吉芬商品是需求量会随价格上升而增加的商品。", ordinal=11),
        _chunk("similar", "吉芬曲线在这里与一般商品曲线作比较。", ordinal=15),
    ]
    results = retrieve(
        "列出所有提及吉芬商品的出处",
        chunks,
        min_score=0.85,
        prefer_explanations=True,
    )
    assert {item.chunk.id for item in results} == {"question", "first", "reprint"}


def test_retrieval_budget_exceeded_rejects_oversized_candidate_pools_and_selections():
    too_many_sources = [f"src-{i}" for i in range(MAX_SELECTED_SOURCES + 1)]
    with pytest.raises(WorkspaceError) as exc_info:
        filter_candidate_chunks(
            [],
            notebook_id="nb-1",
            selected_source_ids=too_many_sources,
            current_source_versions={},
        )
    assert exc_info.value.code == "retrieval_budget_exceeded"

    oversized_chunks = [
        _chunk(f"c-{i}", "测试内容", ordinal=i + 1)
        for i in range(MAX_CANDIDATE_CHUNKS + 1)
    ]
    with pytest.raises(WorkspaceError) as chunk_exc:
        retrieve("测试内容", oversized_chunks)
    assert chunk_exc.value.code == "retrieval_budget_exceeded"


@pytest.mark.parametrize("fail_on_call", [1, 2, 3, 4, 5])
def test_retrieve_checks_cancellation_across_pipeline_stages(fail_on_call: int):
    chunks = [
        _chunk(f"c-{i}", f"需求曲线与价格变化第{i}段。", ordinal=i)
        for i in range(1, 10)
    ]
    calls = 0

    def check_cancelled() -> None:
        nonlocal calls
        calls += 1
        if calls == fail_on_call:
            raise _CancelledProbeError(f"cancelled at checkpoint {calls}")

    with pytest.raises(_CancelledProbeError):
        retrieve("需求曲线", chunks, min_score=0.01, check_cancelled=check_cancelled)
    assert calls == fail_on_call


def test_retrieve_checks_cancellation_during_document_frequency_aggregation():
    chunks = [_chunk("c-0", "需求曲线与市场均衡价格说明。", ordinal=1)] + [
        _chunk(f"c-{i}", f"其他章节无关文本编号{i}。", ordinal=i + 1)
        for i in range(1, 100)
    ]
    calls = 0

    def cancel_during_df() -> None:
        nonlocal calls
        calls += 1
        # Stage 1 runs 1 (entry) + 1 (stage) + 3 (indices 32, 64, 96) = 5 calls;
        # call 7 lands inside the Stage 2 document-frequency aggregation loop.
        if calls == 7:
            raise _CancelledProbeError("cancelled mid-df")

    with pytest.raises(_CancelledProbeError, match="cancelled mid-df"):
        retrieve("需求曲线", chunks, min_score=0.01, check_cancelled=cancel_during_df)
    assert calls == 7


def test_distractors_are_excluded_before_scoring():
    pack = load_evaluation_fixture_pack()
    python_nb = pack.notebook_ids_by_key["python_data"]
    selected_python = [pack.source_ids_by_key["C1"], pack.source_ids_by_key["C2"]]

    candidates = filter_candidate_chunks(
        pack.all_chunks,
        notebook_id=python_nb,
        selected_source_ids=selected_python,
        current_source_versions=pack.current_source_versions,
    )
    assert candidates
    assert all(chunk.notebook_id == python_nb for chunk in candidates)
    assert all(chunk.source_id in selected_python for chunk in candidates)
    assert all(
        chunk.source_version == pack.current_source_versions[chunk.source_id]
        for chunk in candidates
    )
    assert all(chunk.index_version == INDEX_VERSION for chunk in candidates)

    # Distractor source IDs and stale versions must never appear in candidates.
    candidate_ids = {chunk.id for chunk in candidates}
    assert all("stale" not in cid for cid in candidate_ids)
    assert pack.source_ids_by_key["C_UNSELECTED"] not in {c.source_id for c in candidates}
    assert pack.source_ids_by_key["ML_CROSS_COURSE"] not in {c.source_id for c in candidates}
    assert pack.source_ids_by_key["E1"] not in {c.source_id for c in candidates}


def test_chinese_calibration_split_at_frozen_default_threshold():
    pack = load_evaluation_fixture_pack()
    positives = [case for case in pack.calibration_cases if case.positive]
    negatives = [case for case in pack.calibration_cases if not case.positive]
    assert len(positives) == 6
    assert len(negatives) == 2

    hits = 0
    for case in positives:
        candidates = filter_candidate_chunks(
            pack.all_chunks,
            notebook_id=case.notebook_id,
            selected_source_ids=case.selected_source_ids,
            current_source_versions=pack.current_source_versions,
        )
        results = retrieve(case.question, candidates, min_score=DEFAULT_MIN_SCORE)
        assert results, f"{case.case_id} unexpectedly returned no evidence"
        if any(
            item.chunk.source_id == case.expected_source_id
            and case.expected_locator is not None
            and locator_matches(item.chunk.locator, case.expected_locator)
            for item in results
        ):
            hits += 1
    assert hits == 6

    for case in negatives:
        candidates = filter_candidate_chunks(
            pack.all_chunks,
            notebook_id=case.notebook_id,
            selected_source_ids=case.selected_source_ids,
            current_source_versions=pack.current_source_versions,
        )
        results = retrieve(case.question, candidates, min_score=DEFAULT_MIN_SCORE)
        assert results == [], f"{case.case_id} unexpectedly matched: {results}"


def test_natural_language_filler_overview_and_calculation_collection_queries():
    from backend.workspace.knowledge.retrieval import (
        build_source_structure_digest,
        expand_chunk_with_neighbors,
    )

    chunks = [
        _chunk("c1", "第一章 需求、供给和均衡价格", ordinal=1),
        _chunk("c2", "弹性与税收归宿：需求弹性越小，买家承担税负越多。", ordinal=2),
        _chunk("c3", "思考题第 7 题（教材 p.89）", ordinal=3),
        _chunk(
            "c4",
            "**题目**：政府对每辆汽车征收 1000 美元的税收，向买家和卖家征税后果是否相同？",
            ordinal=4,
        ),
        _chunk("c5", "**【标准解答】** 向买家和卖家征税的经济后果完全相同（税收等价性）。", ordinal=5),
        _chunk("c6", "第二章 消费者选择", ordinal=6),
        _chunk("c7", "**题目**：什么是边际替代率？为什么会递减？", ordinal=7),
        _chunk(
            "c8",
            "**题目**：已知某消费者效用函数 $U = Q_1 Q_2$，预算 $I = 100$，求最优消费组合。",
            ordinal=8,
        ),
        _chunk("c9", "第三章 企业的生产和成本", ordinal=9),
        _chunk(
            "c10",
            "**题目**：设某企业短期边际成本函数为 $MC = 3Q^2 - 12Q + 10$，当 $Q=5$ 时 $TC=100$，求总成本函数。",
            ordinal=10,
        ),
    ]

    # 1. Conversational filler around a specific problem still finds both concept & problem chunk
    tax_hits = retrieve("讲解下与税收归宿有关的那道题目", chunks, min_score=DEFAULT_MIN_SCORE)
    tax_ids = [h.chunk.id for h in tax_hits]
    assert "c2" in tax_ids and "c4" in tax_ids

    # Neighbor expansion pulls the header and standard answer along with c4
    by_key = {(c.source_id, c.source_version, c.ordinal): c for c in chunks}
    expanded = expand_chunk_with_neighbors(chunks[3], by_key)
    assert "思考题第 7 题" in expanded
    assert "税收等价性" in expanded

    # 2. Calculation problem listing ranks quantitative problems ahead of conceptual questions
    calc_hits = retrieve("这份资料里面的重点计算大题罗列一下", chunks, min_score=DEFAULT_MIN_SCORE)
    calc_ids = [h.chunk.id for h in calc_hits]
    assert "c8" in calc_ids[:2] and "c10" in calc_ids[:2]
    calc_digest = build_source_structure_digest(chunks, question="这份资料里面的重点计算大题罗列一下")
    assert calc_digest is not None
    assert "MC = 3Q^2" in calc_digest
    assert "什么是边际替代率" not in calc_digest

    # 3. Document overview / chapter summary returns chapter chunks + complete outline digest
    overview_hits = retrieve(
        "我现在引用了这个文件，总结下这个文件的核心章节",
        chunks,
        min_score=DEFAULT_MIN_SCORE,
    )
    assert overview_hits
    outline_digest = build_source_structure_digest(
        chunks, question="我现在引用了这个文件，总结下这个文件的核心章节"
    )
    assert outline_digest is not None
    assert "第一章 需求、供给和均衡价格" in outline_digest
    assert "第二章 消费者选择" in outline_digest
    assert "第三章 企业的生产和成本" in outline_digest

    # 4. Off-topic domain question still returns empty
    assert retrieve("量子力学薛定谔方程怎么推导", chunks, min_score=DEFAULT_MIN_SCORE) == []


def test_chinese_holdout_split_meets_phase2_acceptance_thresholds():
    pack = load_evaluation_fixture_pack()
    positives = [case for case in pack.holdout_cases if case.positive]
    negatives = [case for case in pack.holdout_cases if not case.positive]
    assert len(positives) == 8
    assert len(negatives) == 4

    hits = 0
    for case in positives:
        candidates = filter_candidate_chunks(
            pack.all_chunks,
            notebook_id=case.notebook_id,
            selected_source_ids=case.selected_source_ids,
            current_source_versions=pack.current_source_versions,
        )
        assert all(
            chunk.notebook_id == case.notebook_id
            and chunk.source_id in case.selected_source_ids
            and chunk.source_version == pack.current_source_versions[chunk.source_id]
            and chunk.index_version == INDEX_VERSION
            for chunk in candidates
        )
        results = retrieve(case.question, candidates, min_score=DEFAULT_MIN_SCORE)
        if any(
            item.chunk.source_id == case.expected_source_id
            and case.expected_locator is not None
            and locator_matches(item.chunk.locator, case.expected_locator)
            for item in results
        ):
            hits += 1

    assert hits >= 7, f"Holdout positive Hit@5 below contract threshold: {hits}/8"

    for case in negatives:
        candidates = filter_candidate_chunks(
            pack.all_chunks,
            notebook_id=case.notebook_id,
            selected_source_ids=case.selected_source_ids,
            current_source_versions=pack.current_source_versions,
        )
        results = retrieve(case.question, candidates, min_score=DEFAULT_MIN_SCORE)
        assert results == [], f"Holdout negative {case.case_id} returned {results}"
