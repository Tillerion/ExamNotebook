"""Offline answer provider and answer-draft validation tests (P2-05)."""

from __future__ import annotations

import asyncio
from dataclasses import fields, replace

import httpx
import pytest

from backend.tests.fixtures.knowledge.dataset import (
    filter_candidate_chunks,
    load_evaluation_fixture_pack,
)
from backend.workspace.common import WorkspaceError
from backend.workspace.knowledge.answer import (
    INSUFFICIENT_EVIDENCE_MESSAGE,
    InvalidProviderAnswerError,
    build_evidence_and_citations,
    build_insufficient_answer,
    validate_answer,
)
from backend.workspace.knowledge.contracts import (
    AnswerDraft,
    AnswerPart,
    PdfLocator,
    ProviderEvidence,
    RankedChunk,
    StoredChunk,
    TextLocator,
)
from backend.workspace.knowledge.provider import (
    ProviderUnavailableError,
    generate_answer,
    render_literal_evidence,
)
from backend.workspace.knowledge.retrieval import (
    DEFAULT_MIN_SCORE,
    retrieve,
)


def _sample_ranked() -> list[RankedChunk]:
    chunk1 = StoredChunk(
        id="c1-p1",
        notebook_id="nb-python",
        source_id="src-c1",
        source_version=2,
        index_version=1,
        ordinal=1,
        locator=PdfLocator(kind="pdf", page=1),
        text="在 pandas 中，缺失值填补常用 fillna 函数完成。",
        filename="数据清洗.pdf",
    )
    chunk2 = StoredChunk(
        id="c2-l3",
        notebook_id="nb-python",
        source_id="src-c2",
        source_version=1,
        index_version=1,
        ordinal=2,
        locator=TextLocator(kind="text", line_start=3, line_end=4),
        text="groupby 用来按指定键把数据分组，并执行聚合计算。",
        filename="表格处理.md",
    )
    return [
        RankedChunk(chunk=chunk1, score=0.42),
        RankedChunk(chunk=chunk2, score=0.25),
    ]


def test_provider_evidence_exposes_only_citation_id_and_text():
    assert [f.name for f in fields(ProviderEvidence)] == ["citation_id", "text"]
    evidence, citations = build_evidence_and_citations(_sample_ranked())
    assert [(e.citation_id, e.text) for e in evidence] == [
        ("S1", "在 pandas 中，缺失值填补常用 fillna 函数完成。"),
        ("S2", "groupby 用来按指定键把数据分组，并执行聚合计算。"),
    ]
    assert set(citations.keys()) == {"S1", "S2"}
    assert citations["S1"].filename == "数据清洗.pdf"
    assert citations["S1"].locator == PdfLocator(kind="pdf", page=1)
    assert citations["S2"].locator == TextLocator(kind="text", line_start=3, line_end=4)


def test_offline_provider_is_deterministic_across_all_modes():
    evidence, citations = build_evidence_and_citations(_sample_ranked())

    # sources_only with evidence
    draft_a = asyncio.run(generate_answer("缺失值填补用什么函数", "sources_only", evidence))
    draft_b = asyncio.run(generate_answer("缺失值填补用什么函数", "sources_only", evidence))
    assert draft_a == draft_b
    validated_sources = validate_answer(draft_a, "sources_only", "offline", citations)
    assert validated_sources.schema_version == 2
    assert validated_sources.mode == "sources_only"
    assert validated_sources.provider == "offline"
    assert [p.origin for p in validated_sources.parts] == ["course", "course"]
    assert [p.citation_ids for p in validated_sources.parts] == [["S1"], ["S2"]]
    assert [c.citation_id for c in validated_sources.citations] == ["S1", "S2"]
    assert validated_sources.parts[0].markdown == render_literal_evidence(evidence[0].text)
    assert "资料依据" not in validated_sources.parts[0].markdown
    assert "数据清洗.pdf" not in validated_sources.parts[0].markdown

    # sources_only with empty evidence -> insufficient
    empty_draft = asyncio.run(generate_answer("无命中问题", "sources_only", []))
    validated_empty = validate_answer(empty_draft, "sources_only", "offline", {})
    assert validated_empty == build_insufficient_answer(mode="sources_only", provider="offline")
    assert validated_empty.parts[0].markdown == INSUFFICIENT_EVIDENCE_MESSAGE
    assert validated_empty.citations == []

    # mixed with evidence -> course parts then demo part
    mixed_draft = asyncio.run(generate_answer("缺失值填补用什么函数", "mixed", evidence))
    validated_mixed = validate_answer(mixed_draft, "mixed", "offline", citations)
    assert [p.origin for p in validated_mixed.parts] == ["course", "course", "demo"]
    assert validated_mixed.parts[-1].citation_ids == []
    assert [c.citation_id for c in validated_mixed.citations] == ["S1", "S2"]

    # mixed with no evidence -> demo only
    mixed_empty = asyncio.run(generate_answer("通货膨胀怎样统计", "mixed", []))
    validated_mixed_empty = validate_answer(mixed_empty, "mixed", "offline", {})
    assert [p.origin for p in validated_mixed_empty.parts] == ["demo"]
    assert validated_mixed_empty.citations == []

    # free with no evidence -> demo only
    free_draft = asyncio.run(generate_answer("自由提问", "free", []))
    validated_free = validate_answer(free_draft, "free", "offline", {})
    assert [p.origin for p in validated_free.parts] == ["demo"]
    assert validated_free.citations == []

    # free with evidence is rejected
    with pytest.raises(WorkspaceError) as free_exc:
        asyncio.run(generate_answer("自由提问", "free", evidence))
    assert free_exc.value.code == "invalid_input"


def test_offline_provider_renders_literal_evidence_without_active_markup_breakout():
    hostile_text = (
        "# 标题注入\n"
        "[点击链接](javascript:alert(1)) ![图](https://evil.invalid/x.png)\n"
        "<script>alert('xss')</script>\n"
        "$$E = mc^2$$\n"
        "```python\nprint('fence breakout')\n```"
    )
    rendered = render_literal_evidence(hostile_text)
    # Fence must be strictly longer than the 3-backtick run inside hostile_text.
    assert rendered.startswith("````text\n")
    assert rendered.endswith("\n````")
    assert hostile_text in rendered

    evidence = [ProviderEvidence(citation_id="S1", text=hostile_text)]
    draft = asyncio.run(generate_answer("检查转义", "sources_only", evidence))
    assert draft.parts[0].markdown == rendered
    assert draft.parts[0].markdown.startswith("````text\n")
    assert draft.parts[0].citation_ids == ["S1"]


def test_offline_definition_excerpt_starts_at_answer_and_preserves_original_snapshot():
    definition = "吉芬商品是价格上升时需求量反而增加的商品。"
    text = (
        "前一节回顾市场均衡和价格上限。" * 25
        + "吉芬商品是什么？"
        + definition
        + "它属于收入效应占优的低档品。"
        + "下一节进入对照题。"
    )
    ranked = _sample_ranked()[0]
    ranked = replace(ranked, chunk=replace(ranked.chunk, text=text))
    evidence, citations = build_evidence_and_citations([ranked])
    draft = asyncio.run(generate_answer("吉芬商品是什么？", "sources_only", evidence))
    answer = validate_answer(draft, "sources_only", "offline", citations)
    assert definition in answer.parts[0].markdown
    assert "前一节回顾" not in answer.parts[0].markdown
    assert answer.citations[0].excerpt == text
    assert answer.citations[0].locator == ranked.chunk.locator


def test_validate_answer_keeps_only_actually_cited_snapshots_and_deduplicates_across_parts():
    _, citations = build_evidence_and_citations(_sample_ranked())
    draft = AnswerDraft(
        parts=[
            AnswerPart(origin="course", markdown="第一段引用 S2。", citation_ids=["S2"]),
            AnswerPart(origin="course", markdown="第二段再次引用 S2。", citation_ids=["S2"]),
        ]
    )
    result = validate_answer(draft, "sources_only", "offline", citations)
    # Only S2 was cited; S1 must be excluded and S2 must appear once.
    assert [c.citation_id for c in result.citations] == ["S2"]
    assert result.citations[0] == citations["S2"]


def test_validate_answer_rewrites_standalone_insufficient_to_standard_server_text():
    _, citations = build_evidence_and_citations(_sample_ranked())
    draft = AnswerDraft(
        parts=[
            AnswerPart(
                origin="insufficient",
                markdown="模型自定义未授权说明",
                citation_ids=[],
            )
        ]
    )
    result = validate_answer(draft, "sources_only", "offline", citations)
    assert result.parts[0].origin == "insufficient"
    assert result.parts[0].markdown == INSUFFICIENT_EVIDENCE_MESSAGE
    assert result.citations == []


@pytest.mark.parametrize(
    ("raw_draft", "mode", "provider"),
    [
        # Unauthorized citation ID not in candidate map
        (
            {
                "parts": [
                    {"origin": "course", "markdown": "依据如下", "citation_ids": ["S9"]}
                ]
            },
            "sources_only",
            "offline",
        ),
        # Duplicate citation ID within the same part
        (
            {
                "parts": [
                    {
                        "origin": "course",
                        "markdown": "重复引用",
                        "citation_ids": ["S1", "S1"],
                    }
                ]
            },
            "sources_only",
            "offline",
        ),
        # Course part missing citations
        (
            {"parts": [{"origin": "course", "markdown": "无引用", "citation_ids": []}]},
            "sources_only",
            "offline",
        ),
        # Demo part carrying a citation
        (
            {"parts": [{"origin": "demo", "markdown": "演示段", "citation_ids": ["S1"]}]},
            "free",
            "offline",
        ),
        # Insufficient part carrying a citation
        (
            {
                "parts": [
                    {
                        "origin": "insufficient",
                        "markdown": "不够",
                        "citation_ids": ["S1"],
                    }
                ]
            },
            "sources_only",
            "offline",
        ),
        # sources_only cannot mix course and insufficient
        (
            {
                "parts": [
                    {"origin": "course", "markdown": "依据", "citation_ids": ["S1"]},
                    {"origin": "insufficient", "markdown": "不足", "citation_ids": []},
                ]
            },
            "sources_only",
            "offline",
        ),
        # sources_only cannot return demo or general
        (
            {"parts": [{"origin": "demo", "markdown": "演示", "citation_ids": []}]},
            "sources_only",
            "offline",
        ),
        (
            {"parts": [{"origin": "general", "markdown": "常识", "citation_ids": []}]},
            "sources_only",
            "responses",
        ),
        # Provider origin mismatch: offline cannot return general; responses cannot return demo
        (
            {"parts": [{"origin": "general", "markdown": "常识", "citation_ids": []}]},
            "free",
            "offline",
        ),
        (
            {"parts": [{"origin": "demo", "markdown": "演示", "citation_ids": []}]},
            "free",
            "responses",
        ),
        # mixed order violation: demo/general before course
        (
            {
                "parts": [
                    {"origin": "demo", "markdown": "先演示", "citation_ids": []},
                    {"origin": "course", "markdown": "后课程", "citation_ids": ["S1"]},
                ]
            },
            "mixed",
            "offline",
        ),
        (
            {
                "parts": [
                    {"origin": "general", "markdown": "先常识", "citation_ids": []},
                    {"origin": "course", "markdown": "后课程", "citation_ids": ["S1"]},
                ]
            },
            "mixed",
            "responses",
        ),
        # mixed cannot return insufficient
        (
            {"parts": [{"origin": "insufficient", "markdown": "不足", "citation_ids": []}]},
            "mixed",
            "offline",
        ),
        # free cannot return course or insufficient
        (
            {"parts": [{"origin": "course", "markdown": "课程", "citation_ids": ["S1"]}]},
            "free",
            "offline",
        ),
        (
            {"parts": [{"origin": "insufficient", "markdown": "不足", "citation_ids": []}]},
            "free",
            "responses",
        ),
        # Unknown fields at draft or part level
        (
            {
                "parts": [
                    {"origin": "course", "markdown": "依据", "citation_ids": ["S1"]}
                ],
                "filename": "spoofed.pdf",
            },
            "sources_only",
            "offline",
        ),
        (
            {
                "parts": [
                    {
                        "origin": "course",
                        "markdown": "依据",
                        "citation_ids": ["S1"],
                        "url": "https://spoofed.invalid",
                    }
                ]
            },
            "sources_only",
            "offline",
        ),
        # Malformed JSON string
        ("{bad json", "sources_only", "offline"),
        # Whitespace-only markdown
        (
            {"parts": [{"origin": "demo", "markdown": "   \n\t ", "citation_ids": []}]},
            "free",
            "offline",
        ),
        # Null byte in markdown
        (
            {"parts": [{"origin": "demo", "markdown": "非法\x00字符", "citation_ids": []}]},
            "free",
            "offline",
        ),
        # Empty parts list
        ({"parts": []}, "free", "offline"),
        # Exceeds max 6 parts
        (
            {
                "parts": [
                    {"origin": "demo", "markdown": f"段 {i}", "citation_ids": []}
                    for i in range(7)
                ]
            },
            "free",
            "offline",
        ),
    ],
)
def test_validate_answer_rejects_invalid_drafts(raw_draft, mode, provider):
    _, citations = build_evidence_and_citations(_sample_ranked())
    with pytest.raises(InvalidProviderAnswerError) as exc_info:
        validate_answer(raw_draft, mode, provider, citations)
    assert exc_info.value.code == "invalid_provider_answer"
    assert exc_info.value.status == 502


def test_validate_answer_accepts_valid_responses_provider_mixed_and_free_drafts():
    _, citations = build_evidence_and_citations(_sample_ranked())
    mixed_raw = (
        '{"parts":['
        '{"origin":"course","markdown":"课程结论 [S1]","citation_ids":["S1"]},'
        '{"origin":"general","markdown":"通用背景补充","citation_ids":[]}'
        "]}"
    )
    mixed = validate_answer(mixed_raw, "mixed", "responses", citations)
    assert mixed.provider == "responses"
    assert [p.origin for p in mixed.parts] == ["course", "general"]
    assert [c.citation_id for c in mixed.citations] == ["S1"]

    free = validate_answer(
        {"parts": [{"origin": "general", "markdown": "自由常识回答", "citation_ids": []}]},
        "free",
        "responses",
        {},
    )
    assert free.provider == "responses"
    assert free.citations == []


@pytest.mark.parametrize("mode", ["sources_only", "mixed", "free"])
def test_live_responses_channel_is_refused_and_makes_no_network_calls(monkeypatch, mode):
    monkeypatch.setenv("EXAMNOTEBOOK_WORKSPACE_RESPONSES", "0")
    def fail_network(*args, **kwargs):
        raise AssertionError("Offline provider must never initiate HTTP requests")

    monkeypatch.setattr(httpx.AsyncClient, "request", fail_network)
    monkeypatch.setattr(httpx.AsyncClient, "stream", fail_network)

    evidence = (
        [ProviderEvidence(citation_id="S1", text="需求曲线表示价格与需求量的关系。")]
        if mode != "free"
        else []
    )
    with pytest.raises(ProviderUnavailableError) as exc_info:
        asyncio.run(generate_answer("什么是需求曲线", mode, evidence, provider="responses"))
    assert exc_info.value.code == "provider_unavailable"
    assert exc_info.value.status == 503


def test_retrieval_to_offline_answer_pipeline_on_synthetic_chinese_corpus():
    pack = load_evaluation_fixture_pack()
    case = pack.calibration_cases[0]  # 缺失值填补用什么函数 -> C1 page 1
    candidates = filter_candidate_chunks(
        pack.all_chunks,
        notebook_id=case.notebook_id,
        selected_source_ids=case.selected_source_ids,
        current_source_versions=pack.current_source_versions,
    )
    ranked = retrieve(case.question, candidates, min_score=DEFAULT_MIN_SCORE)
    evidence, citations = build_evidence_and_citations(ranked)
    draft = asyncio.run(generate_answer(case.question, "sources_only", evidence))
    answer = validate_answer(draft, "sources_only", "offline", citations)

    assert answer.schema_version == 2
    assert answer.provider == "offline"
    assert answer.citations
    assert answer.citations[0].source_id == case.expected_source_id
    assert answer.citations[0].locator == case.expected_locator
    assert answer.citations[0].excerpt == ranked[0].chunk.text
