"""Phase 2 round-two optional learning-assistance contracts, validation, and E2E API tests."""

from __future__ import annotations

import json
import socket
import time
import uuid
from collections.abc import Callable
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from backend import app as backend_app
from backend import subscription
from backend.workspace.conversations import append_message
from backend.workspace.knowledge import provider as knowledge_provider
from backend.workspace.knowledge.answer import (
    InvalidProviderAnswerError,
    build_evidence_and_citations,
    validate_answer,
)
from backend.workspace.knowledge.contracts import (
    LearningAidRequest,
    PdfLocator,
    RankedChunk,
    StoredChunk,
    TextLocator,
    TurnInput,
)
from backend.workspace.knowledge.provider import (
    WORKSPACE_RESPONSES_ENV,
    build_responses_instructions,
    build_responses_wire_schema,
)
from backend.workspace.knowledge.turns import compute_request_hash

WRITE_HEADERS = {
    "Origin": "http://127.0.0.1",
    "X-ExamNotebook-Action": "workspace",
}
SYNTHETIC_TOKEN = "sn-learning-synthetic-token"


@pytest.fixture(autouse=True)
def _block_non_loopback_sockets(monkeypatch):
    connect = socket.socket.connect

    def guarded_connect(sock, address):
        host = address[0] if isinstance(address, tuple) and address else None
        if host in ("127.0.0.1", "::1", None):
            return connect(sock, address)
        pytest.fail(f"Learning test attempted external connection to {address!r}")

    monkeypatch.setattr(socket.socket, "connect", guarded_connect)
    monkeypatch.delenv(WORKSPACE_RESPONSES_ENV, raising=False)
    monkeypatch.setattr(knowledge_provider, "DEFAULT_RESPONSES_TRANSPORT", None)


def _valid_grant() -> dict[str, Any]:
    return {
        "access_token": SYNTHETIC_TOKEN,
        "expires_at": time.time() + 3600,
        "sub": "learning-synthetic-user",
    }


def _sample_citations():
    c1 = StoredChunk(
        id="e1-p1",
        notebook_id="nb-econ",
        source_id="src-e1",
        source_version=1,
        index_version=1,
        ordinal=1,
        locator=PdfLocator(kind="pdf", page=1),
        text="市场均衡公式：需求 Qd=100-2P，供给 Qs=20+2P，均衡价格 P*=20，均衡数量 Q*=60。",
        filename="市场均衡.pdf",
    )
    c2 = StoredChunk(
        id="e2-l1",
        notebook_id="nb-econ",
        source_id="src-e2",
        source_version=1,
        index_version=1,
        ordinal=1,
        locator=TextLocator(kind="text", line_start=1, line_end=4),
        text="价格 10 元时需求量 80、供给量 40；价格 20 元时需求量 60、供给量 60；价格 30 元时需求量 40、供给量 80。",
        filename="供需数据表.md",
    )
    return build_evidence_and_citations(
        [RankedChunk(chunk=c1, score=0.72), RankedChunk(chunk=c2, score=0.61)]
    )


def _sample_chart(*, data_origin: str = "course", citation_ids: list[str] | None = None):
    return {
        "kind": "chart",
        "chart_type": "line",
        "title": "价格与供需数量对照",
        "data_origin": data_origin,
        "citation_ids": ["S2"] if citation_ids is None else citation_ids,
        "x_label": "价格",
        "y_label": "数量",
        "y_unit": "件",
        "categories": ["10元", "20元", "30元"],
        "series": [
            {"name": "需求量", "values": [80, 60, 40]},
            {"name": "供给量", "values": [40, 60, 80]},
        ],
        "caption": "价格 20 元处需求量与供给量相等。",
    }


def _sample_supply_demand(
    *, data_origin: str = "course", citation_ids: list[str] | None = None
):
    return {
        "kind": "supply_demand",
        "title": "线性供需均衡演示",
        "data_origin": data_origin,
        "citation_ids": ["S1"] if citation_ids is None else citation_ids,
        "params": {
            "demand_intercept": 100,
            "demand_slope": 2,
            "supply_intercept": 20,
            "supply_slope": 2,
        },
        "caption": "调节截距观察均衡价格和数量变化。",
    }


def _sample_quiz(*, citation_ids: list[str] | None = None):
    return {
        "kind": "quiz",
        "title": "随堂小测：市场均衡点",
        "prompt": "当需求函数为 Qd=100-2P、供给函数为 Qs=20+2P 时，市场均衡价格 P* 为多少？",
        "options": [
            {"id": "A", "text": "10"},
            {"id": "B", "text": "20"},
            {"id": "C", "text": "30"},
            {"id": "D", "text": "60"},
        ],
        "correct_option_id": "B",
        "explanation": "令 100 - 2P = 20 + 2P，解得 4P = 80，因此 P* = 20。",
        "citation_ids": ["S1"] if citation_ids is None else citation_ids,
    }


def _sse_completed(answer_payload: dict[str, Any]) -> bytes:
    ev = {
        "type": "response.completed",
        "response": {
            "id": "resp_learning_1",
            "status": "completed",
            "model": "gpt-5-mini-visible",
            "output": [
                {
                    "type": "message",
                    "role": "assistant",
                    "content": [
                        {
                            "type": "output_text",
                            "text": json.dumps(answer_payload, ensure_ascii=False),
                        }
                    ],
                }
            ],
            "usage": {"input_tokens": 180, "output_tokens": 140},
        },
    }
    return (
        f"event: response.completed\ndata: {json.dumps(ev, ensure_ascii=False)}\n\n"
        "data: [DONE]\n\n"
    ).encode("utf-8")


def _parse_sse(body: str) -> list[tuple[str, dict[str, Any]]]:
    frames: list[tuple[str, dict[str, Any]]] = []
    for block in body.replace("\r\n", "\n").split("\n\n"):
        if not block.strip():
            continue
        event_name = None
        data_lines: list[str] = []
        for line in block.split("\n"):
            if line.startswith("event:"):
                event_name = line[len("event:") :].strip()
            elif line.startswith("data:"):
                data_lines.append(line[len("data:") :].strip())
        assert event_name is not None
        frames.append((event_name, json.loads("\n".join(data_lines))))
    return frames


def _make_mock_upstream(
    responder: Callable[[dict[str, Any], httpx.Request], httpx.Response],
    *,
    recorded_bodies: list[dict[str, Any]] | None = None,
) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET" and str(request.url) == f"{subscription.API}/models":
            return httpx.Response(
                200,
                json={"models": [{"slug": "gpt-5-mini-visible", "visibility": "list"}]},
            )
        if request.method == "POST" and str(request.url) == f"{subscription.API}/responses":
            body = json.loads(request.content.decode("utf-8"))
            if recorded_bodies is not None:
                recorded_bodies.append(body)
            return responder(body, request)
        return httpx.Response(404)

    return httpx.MockTransport(handler)


def _seed_indexed_source(
    client: TestClient, notebook_id: str, *, filename: str, content: str
) -> dict[str, Any]:
    mime = "text/markdown" if filename.endswith(".md") else "text/plain"
    upload = client.post(
        f"/api/v1/notebooks/{notebook_id}/sources",
        headers=WRITE_HEADERS,
        files={"file": (filename, content.encode("utf-8"), mime)},
    )
    assert upload.status_code == 201, upload.text
    src = upload.json()
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        sources = client.get(f"/api/v1/notebooks/{notebook_id}/sources").json()
        indexed = next(item for item in sources if item["id"] == src["id"])
        if indexed["index_status"] == "ready":
            return indexed
        time.sleep(0.05)
    pytest.fail(f"Source {filename} did not reach ready state")


@pytest.fixture
def configured_client(tmp_path, monkeypatch):
    monkeypatch.setenv("EXAMNOTEBOOK_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("EXAMNOTEBOOK_DATA_DIR", str(tmp_path / "workspace"))
    monkeypatch.setattr(subscription, "DIRECTORY", tmp_path / "phase0")
    monkeypatch.setattr(subscription, "RESULT", tmp_path / "phase0" / "last-live.json")
    monkeypatch.setattr(subscription, "grant", lambda: None)
    with TestClient(backend_app.app, base_url="http://127.0.0.1") as client:
        yield client


def test_learning_aid_request_validation_and_request_hash_compatibility():
    # Valid distinct requested and auto kinds
    req = LearningAidRequest(requested=["quiz", "chart"], auto=["supply_demand"])
    assert req.canonical().requested == ["chart", "quiz"]
    assert req.allowed_kinds() == frozenset({"chart", "supply_demand", "quiz"})

    # Rejects duplicates, overlap, and unknown kinds
    with pytest.raises(ValidationError):
        LearningAidRequest(requested=["chart", "chart"], auto=[])
    with pytest.raises(ValidationError):
        LearningAidRequest(requested=["chart"], auto=["chart"])
    with pytest.raises(ValidationError):
        LearningAidRequest.model_validate({"requested": ["unknown"], "auto": []})

    # TurnInput accepts optional learning_aids and rejects malformed payloads
    parsed = TurnInput.model_validate(
        {
            "run_id": str(uuid.uuid4()),
            "question": "解释市场均衡",
            "mode": "free",
            "selected_source_ids": [],
            "provider": "responses",
            "learning_aids": {"requested": ["chart"], "auto": ["quiz"]},
        }
    )
    assert parsed.learning_aids is not None
    assert parsed.learning_aids.requested == ["chart"]
    assert parsed.learning_aids.auto == ["quiz"]

    # Request hash preserves legacy digest when learning_aids is omitted OR empty
    legacy_offline = compute_request_hash("问题", "free", [])
    empty_offline = compute_request_hash(
        "问题", "free", [], learning_aids=LearningAidRequest()
    )
    assert legacy_offline == empty_offline

    legacy_live = compute_request_hash("问题", "free", [], provider="responses")
    empty_live = compute_request_hash(
        "问题",
        "free",
        [],
        provider="responses",
        learning_aids=LearningAidRequest(requested=[], auto=[]),
    )
    assert legacy_live == empty_live

    # Order-insensitive within requested/auto, but distinct across manual/auto/empty
    h_req_ab = compute_request_hash(
        "问题",
        "free",
        [],
        provider="responses",
        learning_aids=LearningAidRequest(requested=["chart", "quiz"]),
    )
    h_req_ba = compute_request_hash(
        "问题",
        "free",
        [],
        provider="responses",
        learning_aids=LearningAidRequest(requested=["quiz", "chart"]),
    )
    h_auto = compute_request_hash(
        "问题",
        "free",
        [],
        provider="responses",
        learning_aids=LearningAidRequest(auto=["chart", "quiz"]),
    )
    assert h_req_ab == h_req_ba
    assert h_req_ab != legacy_live
    assert h_req_ab != h_auto


def test_wire_schema_and_instructions_only_propose_allowed_kinds():
    # Disabled / empty -> exact legacy wire schema without learning_blocks
    bare_schema = build_responses_wire_schema("sources_only", ["S1"], learning_aids=None)
    assert bare_schema["required"] == ["parts"]
    assert "learning_blocks" not in bare_schema["properties"]
    assert bare_schema == build_responses_wire_schema(
        "sources_only", ["S1"], learning_aids=LearningAidRequest()
    )
    bare_instructions = build_responses_instructions(
        "sources_only", has_evidence=True, has_context=False, learning_aids=None
    )
    assert "learning_blocks" not in bare_instructions

    # Single allowed kind -> array items is directly that object schema (no anyOf needed)
    chart_only = build_responses_wire_schema(
        "sources_only",
        ["S1"],
        learning_aids=LearningAidRequest(requested=["chart"]),
    )
    assert set(chart_only["required"]) == {"parts", "learning_blocks"}
    items = chart_only["properties"]["learning_blocks"]["items"]
    assert items["properties"]["kind"]["enum"] == ["chart"]
    assert items["properties"]["data_origin"]["enum"] == ["course"]
    assert items["additionalProperties"] is False

    # Multiple allowed kinds -> anyOf restricted ONLY to allowed kinds + OpenAI strict compliance
    two_kinds = build_responses_wire_schema(
        "mixed",
        ["S1", "S2"],
        learning_aids=LearningAidRequest(requested=["supply_demand"], auto=["quiz"]),
    )
    variants = two_kinds["properties"]["learning_blocks"]["items"]["anyOf"]
    assert [v["properties"]["kind"]["enum"][0] for v in variants] == [
        "supply_demand",
        "quiz",
    ]
    assert variants[0]["properties"]["data_origin"]["enum"] == ["course", "example"]
    dumped = json.dumps(two_kinds)
    for banned in (
        "minLength",
        "maxLength",
        "minItems",
        "maxItems",
        "minimum",
        "maximum",
        "$defs",
        "$ref",
    ):
        assert banned not in dumped

    # Free mode restricts chart/supply_demand data_origin strictly to ["example"]
    free_schema = build_responses_wire_schema(
        "free",
        [],
        learning_aids=LearningAidRequest(requested=["chart", "supply_demand"]),
    )
    free_variants = free_schema["properties"]["learning_blocks"]["items"]["anyOf"]
    assert free_variants[0]["properties"]["data_origin"]["enum"] == ["example"]
    assert free_variants[1]["properties"]["data_origin"]["enum"] == ["example"]

    instr = build_responses_instructions(
        "mixed",
        has_evidence=True,
        has_context=False,
        learning_aids=LearningAidRequest(requested=["chart"], auto=["quiz"]),
    )
    assert "chart" in instr
    assert "quiz" in instr
    assert "supply_demand" not in instr


def test_validate_answer_accepts_full_sourced_and_mixed_example_learning_blocks():
    _, citations = _sample_citations()

    # 1) sources_only with sourced explanation (S1), sourced chart (S2), sourced supply/demand (S1), sourced quiz (S1)
    draft_so = {
        "parts": [
            {
                "origin": "course",
                "markdown": "根据课程资料，需求 $Q_d=100-2P$ 与供给 $Q_s=20+2P$ 在 $P^*=20, Q^*=60$ 处达到均衡。",
                "citation_ids": ["S1"],
            }
        ],
        "learning_blocks": [_sample_chart(), _sample_supply_demand(), _sample_quiz()],
    }
    validated = validate_answer(
        draft_so,
        "sources_only",
        "responses",
        citations,
        allowed_learning_kinds={"chart", "supply_demand", "quiz"},
    )
    assert validated.learning_blocks is not None
    assert [b.kind for b in validated.learning_blocks] == [
        "chart",
        "supply_demand",
        "quiz",
    ]
    # Citations include S1 (from part/sim/quiz) AND S2 (cited ONLY by the chart!)
    assert [c.citation_id for c in validated.citations] == ["S1", "S2"]

    # 2) mixed with illustrative example simulation + unsourced quiz + sourced chart
    draft_mixed = {
        "parts": [
            {
                "origin": "course",
                "markdown": "课程给出了价格与供需数量的对应数据。",
                "citation_ids": ["S2"],
            },
            {
                "origin": "general",
                "markdown": "下面附带一组示例参数供滑动观察。",
                "citation_ids": [],
            },
        ],
        "learning_blocks": [
            _sample_chart(data_origin="course", citation_ids=["S2"]),
            _sample_supply_demand(data_origin="example", citation_ids=[]),
            _sample_quiz(citation_ids=[]),
        ],
    }
    validated_mixed = validate_answer(
        draft_mixed,
        "mixed",
        "responses",
        citations,
        allowed_learning_kinds={"chart", "supply_demand", "quiz"},
    )
    assert validated_mixed.learning_blocks is not None
    assert [c.citation_id for c in validated_mixed.citations] == ["S2"]

    # 3) auto enabled but model returns learning_blocks=[] -> omitted in serialized bare output
    bare_from_auto = validate_answer(
        {
            "parts": [{"origin": "general", "markdown": "纯文字回答。", "citation_ids": []}],
            "learning_blocks": [],
        },
        "free",
        "responses",
        {},
        allowed_learning_kinds={"quiz"},
    )
    assert bare_from_auto.learning_blocks is None
    assert "learning_blocks" not in bare_from_auto.model_dump(mode="json")


@pytest.mark.parametrize(
    ("name", "raw_draft", "mode", "allowed_kinds"),
    [
        (
            "disallowed_when_all_disabled",
            {
                "parts": [{"origin": "general", "markdown": "ok", "citation_ids": []}],
                "learning_blocks": [_sample_quiz(citation_ids=[])],
            },
            "free",
            set(),
        ),
        (
            "empty_array_when_all_disabled",
            {
                "parts": [{"origin": "general", "markdown": "ok", "citation_ids": []}],
                "learning_blocks": [],
            },
            "free",
            set(),
        ),
        (
            "disallowed_kind_not_requested",
            {
                "parts": [{"origin": "general", "markdown": "ok", "citation_ids": []}],
                "learning_blocks": [_sample_quiz(citation_ids=[])],
            },
            "free",
            {"chart"},
        ),
        (
            "duplicate_kind",
            {
                "parts": [{"origin": "general", "markdown": "ok", "citation_ids": []}],
                "learning_blocks": [
                    _sample_quiz(citation_ids=[]),
                    _sample_quiz(citation_ids=[]),
                ],
            },
            "free",
            {"quiz"},
        ),
        (
            "sources_only_rejects_example_chart",
            {
                "parts": [{"origin": "course", "markdown": "ok", "citation_ids": ["S1"]}],
                "learning_blocks": [_sample_chart(data_origin="example", citation_ids=[])],
            },
            "sources_only",
            {"chart"},
        ),
        (
            "sources_only_rejects_example_supply_demand",
            {
                "parts": [{"origin": "course", "markdown": "ok", "citation_ids": ["S1"]}],
                "learning_blocks": [
                    _sample_supply_demand(data_origin="example", citation_ids=[])
                ],
            },
            "sources_only",
            {"supply_demand"},
        ),
        (
            "sources_only_rejects_unsourced_quiz",
            {
                "parts": [{"origin": "course", "markdown": "ok", "citation_ids": ["S1"]}],
                "learning_blocks": [_sample_quiz(citation_ids=[])],
            },
            "sources_only",
            {"quiz"},
        ),
        (
            "sources_only_insufficient_rejects_blocks",
            {
                "parts": [
                    {
                        "origin": "insufficient",
                        "markdown": "当前所选资料中没有找到足够依据。",
                        "citation_ids": [],
                    }
                ],
                "learning_blocks": [_sample_quiz(citation_ids=["S1"])],
            },
            "sources_only",
            {"quiz"},
        ),
        (
            "course_chart_missing_citation",
            {
                "parts": [{"origin": "course", "markdown": "ok", "citation_ids": ["S1"]}],
                "learning_blocks": [_sample_chart(data_origin="course", citation_ids=[])],
            },
            "mixed",
            {"chart"},
        ),
        (
            "example_chart_with_citation",
            {
                "parts": [{"origin": "general", "markdown": "ok", "citation_ids": []}],
                "learning_blocks": [
                    _sample_chart(data_origin="example", citation_ids=["S1"])
                ],
            },
            "mixed",
            {"chart"},
        ),
        (
            "free_mode_rejects_course_data_origin",
            {
                "parts": [{"origin": "general", "markdown": "ok", "citation_ids": []}],
                "learning_blocks": [_sample_chart(data_origin="course", citation_ids=["S1"])],
            },
            "free",
            {"chart"},
        ),
        (
            "free_mode_rejects_quiz_citation",
            {
                "parts": [{"origin": "general", "markdown": "ok", "citation_ids": []}],
                "learning_blocks": [_sample_quiz(citation_ids=["S1"])],
            },
            "free",
            {"quiz"},
        ),
        (
            "unknown_citation_in_block",
            {
                "parts": [{"origin": "course", "markdown": "ok", "citation_ids": ["S1"]}],
                "learning_blocks": [_sample_chart(data_origin="course", citation_ids=["S9"])],
            },
            "sources_only",
            {"chart"},
        ),
        (
            "chart_series_length_mismatch",
            {
                "parts": [{"origin": "general", "markdown": "ok", "citation_ids": []}],
                "learning_blocks": [
                    {
                        **_sample_chart(data_origin="example", citation_ids=[]),
                        "series": [{"name": "A", "values": [10, 20]}],
                    }
                ],
            },
            "free",
            {"chart"},
        ),
        (
            "chart_bool_and_non_finite_values",
            {
                "parts": [{"origin": "general", "markdown": "ok", "citation_ids": []}],
                "learning_blocks": [
                    {
                        **_sample_chart(data_origin="example", citation_ids=[]),
                        "series": [{"name": "A", "values": [True, 20, 30]}],
                    }
                ],
            },
            "free",
            {"chart"},
        ),
        (
            "chart_nan_value",
            {
                "parts": [{"origin": "general", "markdown": "ok", "citation_ids": []}],
                "learning_blocks": [
                    {
                        **_sample_chart(data_origin="example", citation_ids=[]),
                        "series": [{"name": "A", "values": [float("nan"), 20, 30]}],
                    }
                ],
            },
            "free",
            {"chart"},
        ),
        (
            "supply_demand_out_of_bounds",
            {
                "parts": [{"origin": "general", "markdown": "ok", "citation_ids": []}],
                "learning_blocks": [
                    {
                        **_sample_supply_demand(data_origin="example", citation_ids=[]),
                        "params": {
                            "demand_intercept": 200,
                            "demand_slope": 2,
                            "supply_intercept": 20,
                            "supply_slope": 2,
                        },
                    }
                ],
            },
            "free",
            {"supply_demand"},
        ),
        (
            "quiz_wrong_correct_id",
            {
                "parts": [{"origin": "general", "markdown": "ok", "citation_ids": []}],
                "learning_blocks": [
                    {
                        **_sample_quiz(citation_ids=[]),
                        "options": [
                            {"id": "A", "text": "选项1"},
                            {"id": "B", "text": "选项2"},
                        ],
                        "correct_option_id": "C",
                    }
                ],
            },
            "free",
            {"quiz"},
        ),
        (
            "quiz_non_sequential_ids",
            {
                "parts": [{"origin": "general", "markdown": "ok", "citation_ids": []}],
                "learning_blocks": [
                    {
                        **_sample_quiz(citation_ids=[]),
                        "options": [
                            {"id": "A", "text": "选项1"},
                            {"id": "C", "text": "选项2"},
                        ],
                        "correct_option_id": "A",
                    }
                ],
            },
            "free",
            {"quiz"},
        ),
        (
            "raw_svg_injection_in_title",
            {
                "parts": [{"origin": "general", "markdown": "ok", "citation_ids": []}],
                "learning_blocks": [
                    {
                        **_sample_chart(data_origin="example", citation_ids=[]),
                        "title": "<svg onload=alert(1)>恶意图</svg>",
                    }
                ],
            },
            "free",
            {"chart"},
        ),
        (
            "raw_html_script_in_quiz",
            {
                "parts": [{"origin": "general", "markdown": "ok", "citation_ids": []}],
                "learning_blocks": [
                    {
                        **_sample_quiz(citation_ids=[]),
                        "explanation": "答案见 <script>alert(1)</script>",
                    }
                ],
            },
            "free",
            {"quiz"},
        ),
        (
            "raw_link_in_caption",
            {
                "parts": [{"origin": "general", "markdown": "ok", "citation_ids": []}],
                "learning_blocks": [
                    {
                        **_sample_supply_demand(data_origin="example", citation_ids=[]),
                        "caption": "详情见 https://evil.example/payload",
                    }
                ],
            },
            "free",
            {"supply_demand"},
        ),
        (
            "markdown_link_in_quiz_option",
            {
                "parts": [{"origin": "general", "markdown": "ok", "citation_ids": []}],
                "learning_blocks": [
                    {
                        **_sample_quiz(citation_ids=[]),
                        "options": [
                            {"id": "A", "text": "[点我](javascript:alert(1))"},
                            {"id": "B", "text": "正常选项"},
                        ],
                        "correct_option_id": "B",
                    }
                ],
            },
            "free",
            {"quiz"},
        ),
    ],
)
def test_validate_answer_rejects_invalid_and_disallowed_learning_blocks(
    name, raw_draft, mode, allowed_kinds
):
    _, citations = _sample_citations()
    cits = {} if mode == "free" else citations
    with pytest.raises(InvalidProviderAnswerError) as exc_info:
        validate_answer(
            raw_draft,
            mode,
            "responses",
            cits,
            allowed_learning_kinds=allowed_kinds,
        )
    assert exc_info.value.code == "invalid_provider_answer", name
    assert exc_info.value.status == 502, name


def test_real_workbench_turns_persistence_idempotency_and_disallowed_rejection(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("EXAMNOTEBOOK_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setenv("EXAMNOTEBOOK_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv(WORKSPACE_RESPONSES_ENV, "1")
    monkeypatch.setattr(subscription, "DIRECTORY", tmp_path / "phase0")
    monkeypatch.setattr(subscription, "RESULT", tmp_path / "phase0" / "last-live.json")
    monkeypatch.setattr(subscription, "grant", _valid_grant)

    recorded_bodies: list[dict[str, Any]] = []

    def respond(body: dict[str, Any], _req: httpx.Request) -> httpx.Response:
        last_text = body["input"][-1]["content"]
        schema_props = body["text"]["format"]["schema"]["properties"]

        if "越权返回小测" in last_text:
            # Rogue upstream attempts to emit a quiz even though schema did not allow quiz
            return httpx.Response(
                200,
                headers={"Content-Type": "text/event-stream"},
                content=_sse_completed(
                    {
                        "parts": [
                            {
                                "origin": "course",
                                "markdown": "正常解释。",
                                "citation_ids": ["S1"],
                            }
                        ],
                        "learning_blocks": [_sample_quiz(citation_ids=["S1"])],
                    }
                ),
            )

        if "完整学习辅助" in last_text:
            assert "learning_blocks" in schema_props
            return httpx.Response(
                200,
                headers={"Content-Type": "text/event-stream"},
                content=_sse_completed(
                    {
                        "parts": [
                            {
                                "origin": "course",
                                "markdown": "根据课程讲义，需求 $Q_d = 100 - 2P$ 与供给 $Q_s = 20 + 2P$ 在 $P^*=20, Q^*=60$ 处达到市场均衡。",
                                "citation_ids": ["S1"],
                            }
                        ],
                        "learning_blocks": [
                            _sample_chart(data_origin="course", citation_ids=["S1"]),
                            _sample_supply_demand(
                                data_origin="course", citation_ids=["S1"]
                            ),
                            _sample_quiz(citation_ids=["S1"]),
                        ],
                    }
                ),
            )

        # Bare turn (all disabled / untriggered manual)
        assert "learning_blocks" not in schema_props
        return httpx.Response(
            200,
            headers={"Content-Type": "text/event-stream"},
            content=_sse_completed(
                {
                    "parts": [
                        {
                            "origin": "course",
                            "markdown": "仅输出文字与引用：均衡价格满足 $Q_d = Q_s$。",
                            "citation_ids": ["S1"],
                        }
                    ]
                }
            ),
        )

    monkeypatch.setattr(
        knowledge_provider,
        "DEFAULT_RESPONSES_TRANSPORT",
        _make_mock_upstream(respond, recorded_bodies=recorded_bodies),
    )

    with TestClient(backend_app.app, base_url="http://127.0.0.1") as client:
        nb_id = client.post(
            "/api/v1/notebooks", json={"title": "微观经济学"}, headers=WRITE_HEADERS
        ).json()["id"]
        conv_id = client.post(
            f"/api/v1/notebooks/{nb_id}/conversations",
            json={"title": "均衡专题"},
            headers=WRITE_HEADERS,
        ).json()["id"]
        src = _seed_indexed_source(
            client,
            nb_id,
            filename="市场均衡讲义.md",
            content=(
                "# 市场均衡\n"
                "市场均衡公式：需求 Qd=100-2P，供给 Qs=20+2P，均衡价格 P*=20，均衡数量 Q*=60。\n"
                "价格 10 元时需求量 80、供给量 40；价格 20 元时需求量 60、供给量 60；价格 30 元时需求量 40、供给量 80。\n"
            ),
        )

        # Seed a legacy Phase 1 v1 message pair to verify mixed history readability
        with backend_app.app.state.workspace.lease() as store:
            append_message(store, nb_id, conv_id, "user", "Phase 1 历史提问")
            append_message(store, nb_id, conv_id, "assistant", "Phase 1 历史纯文本回复")

        turns_url = f"/api/v1/notebooks/{nb_id}/conversations/{conv_id}/turns"

        # 1) Bare turn (no learning_aids) -> bare answer + citations, no learning_blocks key
        bare_run_id = str(uuid.uuid4())
        r_bare = client.post(
            turns_url,
            headers=WRITE_HEADERS,
            json={
                "run_id": bare_run_id,
                "question": "怎么求市场均衡价格？",
                "mode": "sources_only",
                "selected_source_ids": [src["id"]],
                "provider": "responses",
            },
        )
        assert r_bare.status_code == 200
        bare_completed = _parse_sse(r_bare.text)[-1][1]
        bare_asst = bare_completed["messages"][1]["content_json"]
        assert "learning_blocks" not in bare_asst
        assert [c["citation_id"] for c in bare_asst["citations"]] == ["S1"]

        # Replaying same run_id with empty learning_aids={} matches legacy hash!
        r_bare_replay = client.post(
            turns_url,
            headers=WRITE_HEADERS,
            json={
                "run_id": bare_run_id,
                "question": "怎么求市场均衡价格？",
                "mode": "sources_only",
                "selected_source_ids": [src["id"]],
                "provider": "responses",
                "learning_aids": {"requested": [], "auto": []},
            },
        )
        assert r_bare_replay.status_code == 200
        assert _parse_sse(r_bare_replay.text) == [("completed", bare_completed)]

        # Reusing same run_id with CHANGED auxiliary request -> 409 run_conflict!
        r_conflict = client.post(
            turns_url,
            headers=WRITE_HEADERS,
            json={
                "run_id": bare_run_id,
                "question": "怎么求市场均衡价格？",
                "mode": "sources_only",
                "selected_source_ids": [src["id"]],
                "provider": "responses",
                "learning_aids": {"requested": ["chart"], "auto": []},
            },
        )
        assert r_conflict.status_code == 409
        assert r_conflict.json()["detail"]["code"] == "run_conflict"

        # 2) Rogue upstream emits disallowed quiz when disabled -> 502 invalid_provider_answer & nothing saved
        r_rogue = client.post(
            turns_url,
            headers=WRITE_HEADERS,
            json={
                "run_id": str(uuid.uuid4()),
                "question": "市场均衡越权返回小测",
                "mode": "sources_only",
                "selected_source_ids": [src["id"]],
                "provider": "responses",
            },
        )
        assert r_rogue.status_code == 200
        rogue_frames = _parse_sse(r_rogue.text)
        assert rogue_frames[-1][0] == "error"
        assert rogue_frames[-1][1]["code"] == "invalid_provider_answer"

        # 3) Full turn with all 3 requested learning blocks -> validated, persisted, idempotent
        full_run_id = str(uuid.uuid4())
        r_full = client.post(
            turns_url,
            headers=WRITE_HEADERS,
            json={
                "run_id": full_run_id,
                "question": "市场均衡完整学习辅助",
                "mode": "sources_only",
                "selected_source_ids": [src["id"]],
                "provider": "responses",
                "learning_aids": {
                    "requested": ["chart", "supply_demand", "quiz"],
                    "auto": [],
                },
            },
        )
        assert r_full.status_code == 200
        full_completed = _parse_sse(r_full.text)[-1][1]
        full_asst = full_completed["messages"][1]["content_json"]
        assert [b["kind"] for b in full_asst["learning_blocks"]] == [
            "chart",
            "supply_demand",
            "quiz",
        ]
        assert full_asst["citations"][0]["citation_id"] == "S1"

        # Changed auxiliary request on full_run_id -> 409 run_conflict
        r_full_conflict = client.post(
            turns_url,
            headers=WRITE_HEADERS,
            json={
                "run_id": full_run_id,
                "question": "市场均衡完整学习辅助",
                "mode": "sources_only",
                "selected_source_ids": [src["id"]],
                "provider": "responses",
                "learning_aids": {"requested": ["chart"], "auto": ["quiz"]},
            },
        )
        assert r_full_conflict.status_code == 409
        assert r_full_conflict.json()["detail"]["code"] == "run_conflict"

    # 4) Restart app completely and disable Responses: verify legacy v1 + bare v2 + learning v2 all read cleanly,
    #    and committed learning turn still replays idempotently!
    monkeypatch.delenv(WORKSPACE_RESPONSES_ENV, raising=False)
    monkeypatch.setattr(subscription, "grant", lambda: None)

    with TestClient(backend_app.app, base_url="http://127.0.0.1") as restarted:
        history = restarted.get(
            f"/api/v1/notebooks/{nb_id}/conversations/{conv_id}/messages"
        )
        assert history.status_code == 200
        items = history.json()
        assert len(items) == 6
        assert items[0]["content_json"] == {"text": "Phase 1 历史提问"}
        assert items[1]["content_json"] == {"text": "Phase 1 历史纯文本回复"}
        assert "learning_blocks" not in items[3]["content_json"]
        assert [b["kind"] for b in items[5]["content_json"]["learning_blocks"]] == [
            "chart",
            "supply_demand",
            "quiz",
        ]

        # Idempotent replay of full_run_id across restart even with Responses disabled
        r_replay = restarted.post(
            turns_url,
            headers=WRITE_HEADERS,
            json={
                "run_id": full_run_id,
                "question": "市场均衡完整学习辅助",
                "mode": "sources_only",
                "selected_source_ids": [src["id"]],
                "provider": "responses",
                "learning_aids": {
                    "requested": ["quiz", "chart", "supply_demand"],
                    "auto": [],
                },
            },
        )
        assert r_replay.status_code == 200
        assert _parse_sse(r_replay.text) == [("completed", full_completed)]
