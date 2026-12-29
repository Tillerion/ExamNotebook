"""V2-6d Regression tests: Visual Report PDF, Teaching PPT (skill + dual export), Multi-vendor TTS & Podcast Audio Overview."""

from __future__ import annotations

import asyncio
import io
import json
from pathlib import Path
import sqlite3
from typing import Any
import uuid

from fastapi.testclient import TestClient
from pptx import Presentation
from pydantic import ValidationError
import pytest

from backend.app import app
from backend.workspace.common import WorkspaceError
from backend.workspace.db import WorkspaceManager, utc_now
from backend.workspace.forge import audio_service, llm_bridge
from backend.workspace.forge.llm_bridge import ForgeLLMResult, ForgeRuntimeTarget
from backend.workspace.forge.ppt_exporter import export_presentation_pdf, export_presentation_pptx
from backend.workspace.forge.ppt_service import (
    PresentationResponse,
    SlideCard,
    SlideColumn,
    SlideItem,
    SlideMetric,
    SlideQuiz,
    SlideStep,
    SlideTable,
)
from backend.workspace.forge.report_pdf import compile_report_pdf
from backend.workspace.forge.audio_service import sanitize_spoken_script_text
from backend.workspace.providers import tts_adapter
from backend.workspace.providers.registry import (
    ProviderCreatePayload,
    ProviderModelEntry,
    SlotUpdateItem,
    create_provider,
    save_capability_slots,
)
from backend.workspace.providers.tts_adapter import (
    estimate_mp3_duration_seconds,
    prepare_text_for_tts,
    strip_id3_frames,
)

WRITE = {"Origin": "http://127.0.0.1:8146", "X-ExamNotebook-Action": "workspace"}


def _make_valid_mp3_bytes(frame_count: int = 20) -> bytes:
    """Build valid MPEG-1 Layer III 128kbps 44.1kHz frames (~26.12ms each) for deterministic offline tests."""
    # Sync 0xFFE + MPEG1 (3) + Layer III (1) + no CRC (1) => 0xFF 0xFB
    # Bitrate idx 9 (128kbps) + SR idx 0 (44100Hz) + padding 0 => 0x90 0x00; frame size = 417 bytes
    frame = b"\xff\xfb\x90\x00" + (b"\x00" * 413)
    return frame * frame_count


@pytest.fixture()
def audio_workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("EXAMNOTEBOOK_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("EXAMNOTEBOOK_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("EXAMNOTEBOOK_PUBLIC_EGRESS_ONLY", "0")
    with TestClient(app, base_url="http://127.0.0.1:8146") as client:
        nb_id = client.post("/api/v1/notebooks", json={"title": "音频回归"}, headers=WRITE).json()["id"]
        with app.state.workspace.lease() as store:
            yield store, nb_id


def _audio_request(count: int = 1) -> audio_service.AudioOverviewCreateRequest:
    return audio_service.AudioOverviewCreateRequest(
        confirmed_turns=[audio_service.AudioScriptTurn(text=f"第{i}段") for i in range(count)]
    )


def test_audio_first_failure_stops_queued_turns_and_drains_siblings(audio_workspace, monkeypatch):
    store, nb_id = audio_workspace
    started, cancelled = [], []

    async def run():
        release = asyncio.Event()
        ready = asyncio.Event()

        async def synth(conn, *, text, **kwargs):
            started.append(text)
            if len(started) == 3:
                ready.set()
            if text == "第0段":
                await ready.wait()
                raise WorkspaceError(502, "tts_upstream_error", "fixture failure")
            try:
                await release.wait()
            except asyncio.CancelledError:
                cancelled.append(text)
                raise
            return _make_valid_mp3_bytes()

        monkeypatch.setattr(tts_adapter, "synthesize_speech_bytes", synth)
        try:
            with pytest.raises(WorkspaceError, match="fixture failure"):
                await audio_service.create_audio_overview(store, nb_id, _audio_request(8))
            assert started == ["第0段", "第1段", "第2段"]
            assert sorted(cancelled) == ["第1段", "第2段"]
        finally:
            release.set()

    asyncio.run(run())
    with store.transaction(write=False) as conn:
        assert audio_service.list_audio_overviews(conn, nb_id) == []


@pytest.mark.parametrize("bad", [b"", b"<html>error</html>" * 10, _make_valid_mp3_bytes(1)[:-1]])
def test_audio_invalid_turn_cannot_be_saved_as_ready(audio_workspace, monkeypatch, bad):
    store, nb_id = audio_workspace

    async def synth(conn, *, text, **kwargs):
        return bad if text == "第1段" else _make_valid_mp3_bytes()

    monkeypatch.setattr(tts_adapter, "synthesize_speech_bytes", synth)
    with pytest.raises(WorkspaceError) as rejected:
        asyncio.run(audio_service.create_audio_overview(store, nb_id, _audio_request(2)))
    assert rejected.value.status == 502
    with store.transaction(write=False) as conn:
        assert audio_service.list_audio_overviews(conn, nb_id) == []
    assert not list((store.root / "forge_audio" / nb_id).glob("*.mp3"))


@pytest.mark.parametrize("count", [0, 41])
def test_audio_confirmed_script_rejects_invalid_size(count):
    with pytest.raises(ValidationError):
        _audio_request(count)


def test_audio_rejects_truncated_last_frame_even_after_complete_frames(audio_workspace, monkeypatch):
    store, nb_id = audio_workspace

    async def synth(conn, **kwargs):
        return _make_valid_mp3_bytes(5)[:-1]

    monkeypatch.setattr(tts_adapter, "synthesize_speech_bytes", synth)
    with pytest.raises(WorkspaceError, match="音频"):
        asyncio.run(audio_service.create_audio_overview(store, nb_id, _audio_request()))


def test_audio_rollback_only_removes_uncommitted_recording(audio_workspace, monkeypatch):
    store, nb_id = audio_workspace

    async def synth(conn, **kwargs):
        return _make_valid_mp3_bytes()

    monkeypatch.setattr(tts_adapter, "synthesize_speech_bytes", synth)
    saved = asyncio.run(audio_service.create_audio_overview(store, nb_id, _audio_request()))
    with store.transaction(write=True) as conn:
        conn.execute("""CREATE TRIGGER reject_audio BEFORE INSERT ON forge_audio_overviews
                        BEGIN SELECT RAISE(ABORT, 'fixture rollback'); END""")
    with pytest.raises(sqlite3.IntegrityError, match="fixture rollback"):
        asyncio.run(audio_service.create_audio_overview(store, nb_id, _audio_request()))
    folder = store.root / "forge_audio" / nb_id
    assert list(folder.glob("*.mp3")) == [folder / f"{saved.id}.mp3"]
    assert audio_service.get_audio_overview_bytes(store, nb_id, saved.id)[0] == _make_valid_mp3_bytes()


def test_presentation_retry_reuses_reviewed_plan_and_original_model(audio_workspace, monkeypatch):
    from types import SimpleNamespace
    from backend.workspace.forge import jobs, ppt_service
    from backend.workspace.forge.models import ForgeJobCreateRequest

    store, nb_id = audio_workspace
    queue = jobs.ForgeJobManager()
    attempts = []
    plan = [{"index": i, "title": f"手改标题{i}"} for i in range(1, 5)]

    def resolve(conn, *, provider_id, model, **kwargs):
        default = "new" if attempts else "initial"
        cfg = SimpleNamespace(id=provider_id or default, recipient_revision=provider_id or default)
        return ForgeRuntimeTarget(kind="hub", cfg=cfg, model_id=model or default)

    async def generate(target, *, user_prompt, **kwargs):
        assert "手改标题2" in user_prompt
        attempts.append((target.cfg.id, target.model_id))
        return ForgeLLMResult(text=json.dumps({"slides": plan[:3] if len(attempts) == 1 else plan}),
                              generation_mode="llm", provider_name="Test", model=target.model_id)

    monkeypatch.setattr(jobs, "resolve_forge_provider_runtime", resolve)
    monkeypatch.setattr(ppt_service, "resolve_forge_provider_runtime", resolve)
    monkeypatch.setattr(llm_bridge, "call_forge_llm_with_runtime", generate)

    async def run():
        req = ForgeJobCreateRequest(kind="presentation", payload={
            "source_ids": [], "allow_free_generation": True, "slide_count": 4, "outline": plan,
        })
        job = queue.start_job(app.state.workspace, nb_id, req)
        await queue._tasks[job.id]
        assert queue.get_job(nb_id, job.id).state == "failed"
        assert "手改标题2" not in queue.get_job(nb_id, job.id).model_dump_json()
        with store.transaction(write=False) as conn:
            assert ppt_service.list_presentations(conn, nb_id) == []
        retry = queue.retry_job(app.state.workspace, nb_id, job.id)
        await queue._tasks[retry.id]
        assert queue.get_job(nb_id, retry.id).state == "completed"
        assert queue._jobs[retry.id].retry_request is None
        assert [j.id for j in queue.list_jobs(nb_id)] == [retry.id]

    asyncio.run(run())
    assert attempts == [("initial", "initial")] * 2
    with store.transaction(write=False) as conn:
        assert len(ppt_service.list_presentations(conn, nb_id)) == 1


def test_audio_retry_keeps_reviewed_text_and_releases_it_after_success(audio_workspace, monkeypatch):
    from backend.workspace.forge.jobs import ForgeJobManager
    from backend.workspace.forge.models import ForgeJobCreateRequest

    store, nb_id = audio_workspace
    jobs = ForgeJobManager()
    attempts = []

    async def synth(conn, *, text, **kwargs):
        attempts.append(text)
        if len(attempts) == 1:
            raise WorkspaceError(502, "tts_upstream_error", "fixture failure")
        return _make_valid_mp3_bytes()

    monkeypatch.setattr(tts_adapter, "synthesize_speech_bytes", synth)

    async def run():
        req = ForgeJobCreateRequest(kind="audio_overview", payload=_audio_request().model_dump())
        job = jobs.start_job(app.state.workspace, nb_id, req)
        await jobs._tasks[job.id]
        assert jobs.get_job(nb_id, job.id).state == "failed"
        assert "第0段" not in jobs.get_job(nb_id, job.id).model_dump_json()
        with pytest.raises(WorkspaceError) as rejected:
            jobs.retry_job(app.state.workspace, "other-notebook", job.id)
        assert rejected.value.status == 404
        retried = jobs.retry_job(app.state.workspace, nb_id, job.id)
        await jobs._tasks[retried.id]
        assert jobs.get_job(nb_id, retried.id).state == "completed"
        assert jobs._jobs[retried.id].retry_request is None
        assert [j.id for j in jobs.list_jobs(nb_id)] == [retried.id]

    asyncio.run(run())
    assert attempts == ["第0段", "第0段"]
    with store.transaction(write=False) as conn:
        assert len(audio_service.list_audio_overviews(conn, nb_id)) == 1


@pytest.mark.parametrize("turns,truncated", [
    ([{"text": "第一段"}], True),
    ([{"text": "第一段"}, {"text": ""}], False),
    ([{"text": "段落"}] * 41, False),
    ({"text": "错误结构"}, False),
])
def test_audio_script_rejects_partial_output_before_synthesis(audio_workspace, monkeypatch, turns, truncated):
    store, nb_id = audio_workspace
    target = ForgeRuntimeTarget(kind="hub", model_id="fixture")
    monkeypatch.setattr(audio_service, "resolve_forge_provider_runtime", lambda *a, **kw: target)

    async def script(*args, **kwargs):
        return ForgeLLMResult(
            text=json.dumps({"turns": turns}), generation_mode="llm", provider_name="Fixture",
            model=target.model_id, truncated=truncated,
        )

    async def unexpected_synthesis(*args, **kwargs):
        pytest.fail("invalid script must not reach speech synthesis")

    monkeypatch.setattr(llm_bridge, "call_forge_llm_with_runtime", script)
    monkeypatch.setattr(tts_adapter, "synthesize_speech_bytes", unexpected_synthesis)
    req = audio_service.AudioOverviewCreateRequest(allow_free_generation=True)
    with pytest.raises(WorkspaceError) as rejected:
        asyncio.run(audio_service.create_audio_overview(store, nb_id, req))
    assert rejected.value.status == 502


def test_audio_preserves_minimax_pauses_without_inserting_temporary_tokens():
    assert sanitize_spoken_script_text("**甲**<#0.5#>乙<#1#>。") == "甲<#0.5#>乙<#1#>。"


@pytest.mark.parametrize("route", ["preview", "create"])
def test_tts_rechecks_selection_after_removal_and_before_preview_cache(tmp_path, monkeypatch, route):
    monkeypatch.setenv("EXAMNOTEBOOK_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("EXAMNOTEBOOK_CONFIG_DIR", str(tmp_path / "config"))
    calls = []

    async def synth(conn, *, model_id, **kwargs):
        calls.append(model_id)
        return _make_valid_mp3_bytes()

    monkeypatch.setattr(tts_adapter, "synthesize_speech_bytes", synth)
    with TestClient(app, base_url="http://127.0.0.1:8146") as client:
        nb_id = client.post("/api/v1/notebooks", json={"title": "fixture"}, headers=WRITE).json()["id"]
        model = {"id": "fixture-tts", "display_name": "Fixture", "enabled": True, "slots": ["tts"]}
        provider = client.post("/api/v1/providers", headers=WRITE, json={
            "name": "Fixture", "preset_id": "custom_openai", "protocol": "openai_compat",
            "base_url": "https://fixture.test/v1", "api_key": "fixture", "models": [model],
        }).json()
        tts = {"engine": "openai_compat", "provider_id": provider["id"], "model_id": model["id"]}

        def submit():
            if route == "preview":
                return client.post("/api/v1/forge/tts/preview", headers=WRITE, json=tts)
            return client.post(f"/api/v1/notebooks/{nb_id}/forge/audio-overviews", headers=WRITE,
                               json={"tts": tts, "confirmed_turns": [{"text": "fixture"}]})

        assert submit().status_code == 200
        assert calls == [model["id"]]
        assert client.patch(f"/api/v1/providers/{provider['id']}", headers=WRITE,
                            json={"models": [{**model, "enabled": False}]}).status_code == 200
        assert all(m["provider_id"] != provider["id"] for m in client.get("/api/v1/forge/tts/options").json()["models"])
        blocked = submit()
        assert blocked.status_code == 422, calls
        assert calls == [model["id"]]
        # An explicit TTS binding is a supported opt-in even when the model list checkbox is off.
        assert client.put("/api/v1/providers/slots", headers=WRITE, json={"slots": [
            {"slot": "tts", "provider_id": provider["id"], "model_id": model["id"]},
        ]}).status_code == 200
        assert submit().status_code == 200
        assert len(calls) == (1 if route == "preview" else 2)


def test_tts_preview_does_not_cache_an_error_page(tmp_path, monkeypatch):
    monkeypatch.setenv("EXAMNOTEBOOK_PUBLIC_EGRESS_ONLY", "0")
    results = iter([b"<html>error</html>" * 12, _make_valid_mp3_bytes()])

    async def synth(*args, **kwargs):
        return next(results)

    monkeypatch.setattr(tts_adapter, "synthesize_speech_bytes", synth)

    def preview():
        return asyncio.run(tts_adapter.synthesize_cached_preview(tmp_path, conn=None, engine="edge_tts"))

    with pytest.raises(WorkspaceError):
        preview()
    assert preview() == (_make_valid_mp3_bytes(), False)
    assert preview() == (_make_valid_mp3_bytes(), True)


def _seed_source(ws: WorkspaceManager, notebook_id: str, filename: str, text: str) -> str:
    sid = str(uuid.uuid4())
    now = utc_now()
    with ws.lease() as store:
        with store.transaction(write=True) as conn:
            conn.execute(
                """
                INSERT INTO sources (
                    id, notebook_id, filename, storage_key, mime, size, sha256,
                    created_at, version, index_status, kind
                ) VALUES (?, ?, ?, ?, 'text/markdown', ?, ?, ?, 1, 'ready', 'markdown')
                """,
                (sid, notebook_id, filename, f"test/{sid}/{filename}", len(text.encode("utf-8")), uuid.uuid4().hex, now),
            )
            conn.execute(
                """
                INSERT INTO source_chunks (
                    id, notebook_id, source_id, source_version, index_version, ordinal,
                    locator_json, text
                ) VALUES (?, ?, ?, 1, 1, 1, '{"kind":"text","line_start":1,"line_end":5}', ?)
                """,
                (str(uuid.uuid4()), notebook_id, sid, text),
            )
    return sid


def test_visual_curated_report_pdf_embeds_svg_mermaid_and_chart() -> None:
    md = (
        "# 可视化研习报告\n\n"
        "核心公式：$E = mc^2$。\n\n"
        "```svg\n"
        '<svg viewBox="0 0 240 90"><rect x="8" y="8" width="224" height="74" rx="8" fill="#eef4ff" stroke="#1d4ed8" stroke-width="2"/><text x="120" y="50" text-anchor="middle" fill="#0f172a" font-size="14">SVG 矢量图</text></svg>\n'
        "```\n\n"
        "```mermaid\n"
        'flowchart LR\n  A["资料输入"] --> B["核心归纳"] --> C["PDF 导出"]\n'
        "```\n\n"
        "```chart\n"
        '{"type":"bar","title":"模块掌握度","labels":["基础","进阶"],"series":[{"name":"正确率","values":[82,94]}]}\n'
        "```\n"
    )
    pdf_bytes, fallback = compile_report_pdf("可视化研习报告", md)
    assert pdf_bytes.startswith(b"%PDF-")
    assert len(pdf_bytes) > 6_000
    assert fallback is False


def test_slide_svg_viewbox_only_is_bounded_and_keeps_aspect(tmp_path: Path) -> None:
    from PIL import Image

    from backend.workspace.forge.visual_rasterizer import VisualBlockSpec, rasterize_visual_blocks

    svg = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 640 340"><rect width="640" height="340" fill="#e90082"/></svg>'
    items = [
        VisualBlockSpec("viewbox", "svg", svg, 980, 460),
        VisualBlockSpec("zero", "svg", svg.replace("640 340", "640 0"), 980, 460),
        VisualBlockSpec("sized", "svg", svg.replace("viewBox", 'width="640" height="340" viewBox'), 980, 460),
        VisualBlockSpec("portrait", "svg", svg.replace("640 340", "170 340"), 980, 460),
    ]
    images = rasterize_visual_blocks(items, tmp_path, timeout_sec=12)
    assert set(images) == {"viewbox", "sized", "portrait"}
    for key, path in images.items():
        with Image.open(path) as image:
            assert 0 < image.width <= 1960 and 0 < image.height <= 920
            assert image.width / image.height == pytest.approx(0.5 if key == "portrait" else 640 / 340, rel=0.005)
            assert image.convert("RGB").getpixel((image.width // 2, image.height // 2)) == (233, 0, 130)


def test_visual_timeout_recovers_only_completed_images(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import subprocess

    from backend.workspace.forge import visual_rasterizer as vr

    def timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired("node", 1, output=b'__VIS_DONE__:"vis_2"\n__VIS_DONE__:"vis_3')

    monkeypatch.setattr(subprocess, "run", timeout)
    items = [vr.VisualBlockSpec(key, "svg", "") for key in ("vis_2", "vis_3")]
    for item in items:
        (tmp_path / f"{item.id}.png").write_bytes(b"file")
    assert vr.rasterize_visual_blocks(items, tmp_path) == {"vis_2": tmp_path / "vis_2.png"}


def test_slide_export_reports_only_bad_page_and_keeps_neighbors(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from pypdf import PdfReader
    from pptx.enum.shapes import MSO_SHAPE_TYPE

    from backend.workspace.forge import ppt_exporter, router

    svg = '<svg viewBox="0 0 640 340"><circle cx="50" cy="40" r="24"/></svg>'
    slides = [
        SlideItem(index=i, layout="diagram_focus", title=f"图示 {i}", visual_kind="svg", visual_code=code)
        for i, code in enumerate([svg, "<svg><rect></svg>", svg], 1)
    ]
    deck = PresentationResponse(
        id="p1", notebook_id="nb1", title="混合课件", theme="academic_blue", difficulty="L2",
        slide_count=3, slides=slides, created_at=utc_now(), updated_at=utc_now(),
    )
    monkeypatch.setattr(router, "get_presentation", lambda *args: deck)
    monkeypatch.setenv("EXAMNOTEBOOK_TEST_MODE", "1")
    monkeypatch.setenv("EXAMNOTEBOOK_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("EXAMNOTEBOOK_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "localappdata"))
    with TestClient(app, base_url="http://127.0.0.1:8146") as client:
        assert Path(app.state.workspace.settings()["path"]).resolve() == (tmp_path / "data").resolve()
        nb = client.post("/api/v1/notebooks", json={"title": "导出回归"}, headers=WRITE).json()["id"]
        url = f"/api/v1/notebooks/{nb}/forge/presentations/p1/export?format="
        pptx, pdf = client.get(url + "pptx"), client.get(url + "pdf")
        for response in (pptx, pdf):
            assert response.status_code == 200
            assert response.headers["X-Missing-Visual-Pages"] == "2"
        reopened = Presentation(io.BytesIO(pptx.content))
        assert [sum(sh.shape_type == MSO_SHAPE_TYPE.PICTURE for sh in sl.shapes) for sl in reopened.slides] == [1, 0, 1]
        assert [len(page.images) for page in PdfReader(io.BytesIO(pdf.content)).pages] == [1, 0, 1]
        assert "X-Missing-Visual-Pages" not in client.get(url + "md").headers
        # The text-only fallback must not claim the images prepared for Chromium.
        monkeypatch.setattr(ppt_exporter, "render_html_to_slides_pdf", lambda html: None)
        fallback = client.get(url + "pdf")
        assert fallback.status_code == 200
        assert fallback.headers["X-Missing-Visual-Pages"] == "1,2,3"


def test_j09_j10_reordered_and_filled_svg_exports_with_real_images_and_missing_warning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Combined J09 + J10: reorder slides, fill one placeholder via versioned visual endpoint, export PPTX/PDF, verify real embedded images and missing-page header."""
    from types import SimpleNamespace
    import zipfile
    from pypdf import PdfReader
    from pptx.enum.shapes import MSO_SHAPE_TYPE

    from backend.workspace.forge import llm_bridge, ppt_service
    from backend.workspace.forge.llm_bridge import ForgeLLMResult, ForgeRuntimeTarget

    monkeypatch.setenv("EXAMNOTEBOOK_TEST_MODE", "1")
    monkeypatch.setenv("EXAMNOTEBOOK_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("EXAMNOTEBOOK_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "localappdata"))
    target = ForgeRuntimeTarget(
        kind="hub", cfg=SimpleNamespace(id="hub1"), model_id="fixture", reasoning_effort=None, display_label="Test"
    )
    monkeypatch.setattr(ppt_service, "resolve_forge_provider_runtime", lambda *a, **kw: target)
    svg_filled = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 640 340"><rect width="640" height="340" fill="#1d4ed8"/></svg>'
    svg_inline = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 640 340"><circle cx="320" cy="170" r="120" fill="#059669"/></svg>'

    async def fake_llm(_target, *, schema_name, **kwargs):
        if schema_name == "forge_presentation_visual_svg":
            return ForgeLLMResult(text=svg_filled, generation_mode="llm", provider_name="Test", model="fixture")
        return ForgeLLMResult(
            text=json.dumps({
                "slides": [
                    {"index": 1, "title": "封面", "layout": "cover"},
                    {"index": 2, "title": "待补图页", "layout": "diagram_focus", "visual_kind": "svg", "visual_id": "fig-2", "visual_brief": "原理图"},
                    {"index": 3, "title": "已有图页", "layout": "diagram_focus", "visual_kind": "svg", "visual_id": "fig-3", "visual_code": svg_inline},
                    {"index": 4, "title": "未补占位页", "layout": "diagram_focus", "visual_kind": "svg", "visual_id": "fig-4", "visual_brief": "留白占位"},
                ]
            }),
            generation_mode="llm",
            provider_name="Test",
            model="fixture",
        )

    monkeypatch.setattr(llm_bridge, "call_forge_llm_with_runtime", fake_llm)
    with TestClient(app, base_url="http://127.0.0.1:8146") as client:
        assert Path(app.state.workspace.settings()["path"]).resolve() == (tmp_path / "data").resolve()
        nb = client.post("/api/v1/notebooks", json={"title": "J09+J10 联合验图"}, headers=WRITE).json()["id"]
        base = f"/api/v1/notebooks/{nb}/forge/presentations"
        created = client.post(
            base,
            json={"source_ids": [], "allow_free_generation": True, "length_preset": "custom", "slide_count": 4},
            headers=WRITE,
        ).json()
        path = f"{base}/{created['id']}"
        # Reorder slides 2 and 3 (keeping original slide.index metadata)
        reordered = list(created["slides"])
        reordered[1], reordered[2] = reordered[2], reordered[1]
        patched = client.patch(path + "/outline", json={"base_revision": 1, "slides": reordered}, headers=WRITE)
        assert patched.status_code == 200
        # Fill the reordered placeholder now at 1-based page 3 with J09 version guards
        filled = client.post(
            path + "/slides/3/visual/generate",
            json={"intent": "fill", "base_revision": 2, "visual_id": "fig-2", "expected_status": "placeholder"},
            headers=WRITE,
        )
        assert filled.status_code == 200 and filled.json()["slides"][2]["visual_status"] == "ready"
        # Export PPTX and PDF: page 2 (inline) and page 3 (J09-filled) must have real images; page 4 (unfilled placeholder) must be reported in X-Missing-Visual-Pages
        pptx_resp = client.get(path + "/export?format=pptx")
        pdf_resp = client.get(path + "/export?format=pdf")
        assert pptx_resp.status_code == 200 and pptx_resp.headers["X-Missing-Visual-Pages"] == "4"
        assert pdf_resp.status_code == 200 and pdf_resp.headers["X-Missing-Visual-Pages"] == "4"
        with zipfile.ZipFile(io.BytesIO(pptx_resp.content)) as zf:
            media = [n for n in zf.namelist() if n.startswith("ppt/media/")]
            assert len(media) == 2
            assert all(len(zf.read(m)) > 100 for m in media)
            assert b"<p:pic>" in zf.read("ppt/slides/slide2.xml")
            assert b"<p:pic>" in zf.read("ppt/slides/slide3.xml")
            assert b"<p:pic>" not in zf.read("ppt/slides/slide4.xml")
        reopened = Presentation(io.BytesIO(pptx_resp.content))
        assert [sum(sh.shape_type == MSO_SHAPE_TYPE.PICTURE for sh in sl.shapes) for sl in reopened.slides] == [0, 1, 1, 0]
        assert [len(page.images) for page in PdfReader(io.BytesIO(pdf_resp.content)).pages] == [0, 1, 1, 0]


def test_ppt_dual_export_pptx_and_pdf_preserve_editable_text_tables_and_notes() -> None:
    pres = PresentationResponse(
        id="p1",
        notebook_id="nb1",
        title="数据结构核心精讲",
        theme="academic_blue",
        difficulty="L2",
        slide_count=7,
        slides=[
            SlideItem(index=1, layout="cover", section_tag="期末冲刺", title="数据结构核心精讲", subtitle="哈希表与树结构速览", speaker_notes="开场引入本课两大高频考点。"),
            SlideItem(
                index=2,
                layout="concept_cards",
                section_tag="01 · 核心概念",
                title="关系模型三要素",
                cards=[
                    SlideCard(tag="01", title="数据结构", body="**二维表**表示关系，行为元组、列为属性"),
                    SlideCard(tag="02", title="关系操作", body="集合操作：`选择/投影/连接/除`"),
                    SlideCard(tag="03", title="完整性约束", body="实体完整性 + 参照完整性"),
                ],
                takeaway="主码非空唯一，外码空或参照主码",
                speaker_notes="三张卡片逐项讲解。",
            ),
            SlideItem(
                index=3,
                layout="process_steps",
                section_tag="02 · 演进步骤",
                title="规范化四步递进",
                steps=[
                    SlideStep(step_no="1NF", title="原子属性", detail="字段不可再分"),
                    SlideStep(step_no="2NF", title="消除部分依赖", detail="非主属性完全依赖主码"),
                    SlideStep(step_no="3NF", title="消除传递依赖", detail="非主属性不传递依赖主码"),
                ],
                speaker_notes="按步骤逐级排除异常。",
            ),
            SlideItem(
                index=4,
                layout="two_column",
                title="哈希表 vs 平衡二叉树",
                subtitle="时间复杂度与有序性权衡",
                left_column=SlideColumn(heading="哈希表", points=["平均查找 `O(1)`", "不保持键顺序"]),
                right_column=SlideColumn(heading="平衡树", points=["最坏查找 `O(log n)`", "支持范围查询"]),
                speaker_notes="重点强调面试和期末都爱考两者选型差异。",
            ),
            SlideItem(
                index=5,
                layout="table_compare",
                title="常见排序算法对比",
                table=SlideTable(headers=["算法", "平均复杂度", "稳定性"], rows=[["归并排序", "O(n log n)", "稳定"], ["快速排序", "O(n log n)", "不稳定"]]),
                speaker_notes="结合稳定性记忆应用场景。",
            ),
            SlideItem(
                index=6,
                layout="quiz_check",
                section_tag="随堂自测",
                title="真题快检：外码约束判定",
                quiz=SlideQuiz(
                    question="关系 R 的外码引用关系 S 的主码，以下哪项取值违反参照完整性？",
                    options=["A. 全部取 NULL", "B. 等于 S 中某元组主码", "C. 取 S 中不存在的非空值", "D. 多个元组引用同一主码"],
                    answer="C",
                    explanation="参照完整性要求外码要么为空值，要么等于被参照关系中已存在的主码值。",
                ),
                speaker_notes="先停顿三秒让学生选，再点击揭晓答案。",
            ),
            SlideItem(
                index=7,
                layout="diagram_focus",
                title="核心机制图示",
                bullets=["按查询需求选数据结构", "结合图示把握节点流向"],
                formula_latex=r"T(n) = 2T(n/2) + O(n)",
                visual_kind="svg",
                visual_code='<svg viewBox="0 0 220 80"><circle cx="50" cy="40" r="24" fill="#dbeafe" stroke="#1d4ed8"/></svg>',
                speaker_notes="最后做一句话总结。",
            ),
        ],
        created_at=utc_now(),
        updated_at=utc_now(),
    )
    pptx_bytes, pptx_name = export_presentation_pptx(pres)
    assert pptx_name.endswith(".pptx")
    import zipfile

    with zipfile.ZipFile(io.BytesIO(pptx_bytes)) as zf:
        pres_xml = zf.read("ppt/presentation.xml").decode("utf-8")
        assert 'cx="12192000"' in pres_xml and 'cy="6858000"' in pres_xml
        assert "screen4x3" not in pres_xml
        # A formula on another page must not mask a missing diagram.
        assert b"<p:pic>" in zf.read("ppt/slides/slide7.xml")
        # OOXML schema order: <p:transition> MUST appear BEFORE <p:timing>
        s6_xml = zf.read("ppt/slides/slide6.xml").decode("utf-8")
        assert "<p:transition" in s6_xml and "<p:timing" in s6_xml
        assert s6_xml.index("<p:transition") < s6_xml.index("<p:timing")

    reopened = Presentation(io.BytesIO(pptx_bytes))
    assert len(reopened.slides) == 7
    all_text = "\n".join(
        sh.text for sl in reopened.slides for sh in sl.shapes if getattr(sh, "has_text_frame", False)
    )
    assert "数据结构核心精讲" in all_text
    assert "平均查找 O(1)" in all_text
    assert "**二维表**" not in all_text and "二维表" in all_text
    # Table slide has a real native editable PowerPoint table
    table_shapes = [sh for sh in reopened.slides[4].shapes if getattr(sh, "has_table", False)]
    assert len(table_shapes) == 1
    assert table_shapes[0].table.cell(1, 0).text == "归并排序"
    # Speaker notes preserved
    assert "高频考点" in reopened.slides[0].notes_slide.notes_text_frame.text

    pdf_bytes, pdf_name = export_presentation_pdf(pres)
    assert pdf_name.endswith(".pdf")
    assert pdf_bytes.startswith(b"%PDF-")
    assert len(pdf_bytes) > 5_000


def test_tts_text_sanitization_mp3_duration_and_minimax_tag_handling() -> None:
    raw_spoken = "我们看公式 $\\frac{a}{b} \\times c$，**重点**记牢！"
    clean_spoken = sanitize_spoken_script_text(raw_spoken)
    assert "$" not in clean_spoken
    assert "**" not in clean_spoken
    assert "除以" in clean_spoken

    with_tags = "说到这里 <#0.5#> 你可能会笑 (laughs) 其实很简单！"
    kept = prepare_text_for_tts(with_tags, supports_minimax_tags=True)
    stripped = prepare_text_for_tts(with_tags, supports_minimax_tags=False)
    assert "<#0.5#>" in kept and "(laughs)" in kept
    assert "<#0.5#>" not in stripped and "<0.5" not in stripped and "(laughs)" not in stripped

    mp3 = _make_valid_mp3_bytes(40)
    dur = estimate_mp3_duration_seconds(mp3)
    assert 0.9 <= dur <= 1.2
    with_id3 = b"ID3\x03\x00\x00\x00\x00\x00\x05hello" + mp3
    assert strip_id3_frames(with_id3) == mp3


def test_minimax_domestic_and_international_t2a_v2_routing_and_hex_decode(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import asyncio
    from backend.workspace.providers.registry import ProviderRuntimeConfig

    sample_mp3 = _make_valid_mp3_bytes(10)
    seen_calls: list[tuple[str, dict[str, Any]]] = []

    class FakeResp:
        status_code = 200

        def json(self) -> dict[str, Any]:
            return {"base_resp": {"status_code": 0, "status_msg": "success"}, "data": {"audio": sample_mp3.hex()}}

    class FakeClient:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        async def __aenter__(self) -> "FakeClient":
            return self

        async def __aexit__(self, *args: Any) -> None:
            return None

        async def post(self, url: str, *, headers: dict[str, str], json: dict[str, Any]) -> FakeResp:
            seen_calls.append((url, json))
            return FakeResp()

    monkeypatch.setattr(tts_adapter.httpx, "AsyncClient", FakeClient)

    cfg_cn = ProviderRuntimeConfig(
        id="p-cn",
        preset_id="minimax",
        name="MiniMax CN",
        protocol="openai_compat",
        base_url="https://api.minimaxi.com/v1",
        api_key="cn-secret",
        enabled=True,
    )
    cfg_intl = ProviderRuntimeConfig(
        id="p-intl",
        preset_id="minimax",
        name="MiniMax Intl",
        protocol="openai_compat",
        base_url="https://api.minimax.io/v1",
        api_key="intl-secret",
        enabled=True,
    )
    out_cn = asyncio.run(
        tts_adapter._synth_minimax_native(cfg_cn, model_id="speech-2.8-hd", text="你好国内版", voice="female-shaonv", speed=1.1)
    )
    out_intl = asyncio.run(
        tts_adapter._synth_minimax_native(cfg_intl, model_id="speech-2.8-turbo", text="Hello global", voice="male-qn-qingse", speed=0.95)
    )
    assert out_cn == sample_mp3 and out_intl == sample_mp3
    assert seen_calls[0][0] == "https://api.minimaxi.com/v1/t2a_v2"
    assert seen_calls[1][0] == "https://api.minimax.io/v1/t2a_v2"
    assert seen_calls[0][1]["voice_setting"]["speed"] == 1.1
    assert seen_calls[1][1]["model"] == "speech-2.8-turbo"


def test_v2_6d_http_routes_ppt_audio_tts_cache_minimax_and_isolation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("EXAMNOTEBOOK_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("EXAMNOTEBOOK_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("EXAMNOTEBOOK_DISABLE_EMBEDDINGS", "1")

    async def fake_llm(target: ForgeRuntimeTarget, *, system_instructions: str, user_prompt: str, schema_name: str = "forge_output", **kwargs: Any) -> ForgeLLMResult:
        if schema_name == "forge_ppt_outline":
            return ForgeLLMResult(
                text=json.dumps({
                    "title": "操作系统进程精讲",
                    "subtitle": "核心调度与死锁",
                    "slides": [
                        {"index": 1, "layout": "cover", "title": "操作系统进程精讲", "goal": "封面", "visual_kind": "none"},
                        {"index": 2, "layout": "content_bullets", "title": "进程状态转换", "goal": "三态模型", "visual_kind": "mermaid"},
                        {"index": 3, "layout": "content_bullets", "title": "死锁", "goal": "分析死锁", "visual_kind": "none"},
                        {"index": 4, "layout": "summary", "title": "核心复习清单", "goal": "总结", "visual_kind": "none"},
                    ],
                }),
                generation_mode="llm",
                provider_name="Mock",
                model=target.model_id,
            )
        if schema_name in ("forge_presentation_deck", "forge_presentation_refine"):
            return ForgeLLMResult(
                text=json.dumps({
                    "title": "操作系统进程精讲",
                    "slides": [
                        {
                            "index": 1, "layout": "cover", "title": "操作系统进程精讲", "subtitle": "调度与死锁核心梳理",
                            "bullets": [], "left_heading": "", "left_points": [], "right_heading": "", "right_points": [],
                            "metrics": [], "table_headers": [], "table_rows": [], "formula_latex": "",
                            "visual_kind": "none", "visual_code": "", "speaker_notes": "欢迎来到进程管理精讲。",
                        },
                        {
                            "index": 2, "layout": "content_bullets", "title": "进程三态模型" if schema_name == "forge_presentation_deck" else "三态模型与死锁条件",
                            "subtitle": "就绪、运行与阻塞切换",
                            "bullets": ["就绪态等待 CPU 调度", "等待 I/O 时主动让出 CPU 进入阻塞态"],
                            "left_heading": "", "left_points": [], "right_heading": "", "right_points": [],
                            "metrics": [], "table_headers": [], "table_rows": [], "formula_latex": "",
                            "visual_kind": "none", "visual_code": "", "speaker_notes": "注意阻塞态不能直接变运行态。",
                        },
                        {"index": 3, "layout": "content_bullets", "title": "死锁", "bullets": ["循环等待"]},
                        {"index": 4, "layout": "summary", "title": "核心复习清单", "bullets": ["进程三态"]},
                    ],
                }),
                generation_mode="llm",
                provider_name="Mock",
                model=target.model_id,
            )
        if schema_name == "forge_audio_script":
            return ForgeLLMResult(
                text=json.dumps({
                    "title": "进程调度双人播客",
                    "hooks": ["为什么阻塞态不能直接跳运行态"],
                    "turns": [
                        {"speaker": "host", "speaker_name": "晓晓", "text": "今天咱们聊一个操作系统里特别容易搞混的坑：进程状态转换。"},
                        {"speaker": "guest", "speaker_name": "云希", "text": "等等，我一直以为硬盘读完数据，进程就能直接跑起来了，不是吗？"},
                    ],
                }),
                generation_mode="llm",
                provider_name="Mock",
                model=target.model_id,
            )
        raise AssertionError(f"Unexpected schema_name: {schema_name}")

    tts_calls: list[dict[str, Any]] = []
    sample_mp3 = _make_valid_mp3_bytes(30)

    async def fake_synth_bytes(conn: Any, **kwargs: Any) -> bytes:
        tts_calls.append(kwargs)
        return sample_mp3

    monkeypatch.setattr(llm_bridge, "call_forge_llm_with_runtime", fake_llm)
    monkeypatch.setattr(tts_adapter, "synthesize_speech_bytes", fake_synth_bytes)

    with TestClient(app, base_url="http://127.0.0.1:8146") as client:
        # Verify main app CSP allows blob: audio playback (prevents "no supported source was found")
        health_resp = client.get("/api/v1/health")
        assert "media-src 'self' blob: data:" in (health_resp.headers.get("Content-Security-Policy") or "")

        ws = app.state.workspace
        with ws.lease() as store:
            with store.transaction(write=True) as conn:
                prov_or = create_provider(
                    conn,
                    ProviderCreatePayload(
                        preset_id="openrouter",
                        name="OpenRouter 测试",
                        protocol="openai_compat",
                        base_url="https://openrouter.ai/api/v1",
                        api_key="sk-or-test-999",
                        enabled=True,
                        models=[
                            ProviderModelEntry(id="openai/gpt-5", display_name="GPT-5", slots=["chat"]),
                            ProviderModelEntry(
                                id="minimax/speech-2.8-hd",
                                display_name="MiniMax Speech 2.8 HD",
                                enabled=False,
                                output_modalities=["audio"],
                                slots=["tts"],
                            ),
                        ],
                    ),
                )
                prov_mm = create_provider(
                    conn,
                    ProviderCreatePayload(
                        preset_id="minimax",
                        name="MiniMax 国内",
                        protocol="openai_compat",
                        base_url="https://api.minimaxi.com/v1",
                        api_key="mm-cn-key",
                        enabled=True,
                        models=[
                            ProviderModelEntry(
                                id="speech-2.8-hd",
                                display_name="MiniMax Speech 2.8 HD",
                                enabled=False,
                                output_modalities=["audio"],
                                slots=["tts"],
                            ),
                        ],
                    ),
                )
                save_capability_slots(
                    conn,
                    [SlotUpdateItem(slot="chat", provider_id=prov_or.id, model_id="openai/gpt-5")],
                )

        # 1a. STRICT OPT-IN: when user has NOT enabled any audio model or bound tts slot, ONLY free Edge-TTS appears!
        tts_opts_empty = client.get("/api/v1/forge/tts/options").json()
        assert [m["key"] for m in tts_opts_empty["models"]] == ["edge_tts::default"]
        assert tts_opts_empty["default_key"] == "edge_tts::default"

        # 1b. Once user explicitly enables MiniMax CN audio model & binds OpenRouter tts slot, both appear!
        with ws.lease() as store:
            with store.transaction(write=True) as conn:
                from backend.workspace.providers.registry import ProviderUpdatePayload, update_provider

                update_provider(
                    conn,
                    prov_mm.id,
                    ProviderUpdatePayload(
                        models=[
                            ProviderModelEntry(
                                id="speech-2.8-hd",
                                display_name="MiniMax Speech 2.8 HD",
                                enabled=True,
                                output_modalities=["audio"],
                                slots=["tts"],
                            ),
                        ]
                    ),
                )
                save_capability_slots(
                    conn,
                    [
                        SlotUpdateItem(slot="chat", provider_id=prov_or.id, model_id="openai/gpt-5"),
                        SlotUpdateItem(slot="tts", provider_id=prov_or.id, model_id="minimax/speech-2.8-hd"),
                    ],
                )

        tts_opts = client.get("/api/v1/forge/tts/options").json()
        keys = [m["key"] for m in tts_opts["models"]]
        assert f"openrouter:{prov_or.id}:minimax/speech-2.8-hd" in keys
        assert f"minimax_native:{prov_mm.id}:speech-2.8-hd" in keys
        assert "edge_tts::default" in keys
        assert tts_opts["default_key"] == f"openrouter:{prov_or.id}:minimax/speech-2.8-hd"

        # 2. Cached 3-second TTS voice preview: 1st miss -> 2nd hit with 0 extra TTS calls!
        prev_payload = {"engine": "edge_tts", "model_id": "edge-neural", "voice": "zh-CN-XiaoxiaoNeural", "speed": 1.05}
        r1 = client.post("/api/v1/forge/tts/preview", json=prev_payload, headers=WRITE)
        assert r1.status_code == 200 and r1.headers.get("X-TTS-Preview-Cache") == "miss"
        r2 = client.post("/api/v1/forge/tts/preview", json=prev_payload, headers=WRITE)
        assert r2.status_code == 200 and r2.headers.get("X-TTS-Preview-Cache") == "hit"
        assert len(tts_calls) == 1

        nb1 = client.post("/api/v1/notebooks", json={"title": "操作系统"}, headers=WRITE).json()
        nb2 = client.post("/api/v1/notebooks", json={"title": "计算机网络"}, headers=WRITE).json()
        src_id = _seed_source(ws, nb1["id"], "os_notes.md", "进程具有就绪、运行、阻塞三种基本状态，I/O 完成后从阻塞转就绪。")

        # 3. PPT outline -> create -> theme switch -> refine -> dual export -> folder assign -> isolation -> delete
        ol = client.post(
            f"/api/v1/notebooks/{nb1['id']}/forge/presentations/outline",
            json={"source_ids": [src_id], "theme": "academic_blue", "slide_count": 4},
            headers=WRITE,
        )
        assert ol.status_code == 200 and len(ol.json()["slides"]) == 4

        created_ppt = client.post(
            f"/api/v1/notebooks/{nb1['id']}/forge/presentations",
            json={"source_ids": [src_id], "theme": "academic_blue", "slide_count": 4, "outline": ol.json()["slides"]},
            headers=WRITE,
        )
        assert created_ppt.status_code == 200, created_ppt.text
        ppt = created_ppt.json()
        assert ppt["slide_count"] == 4
        assert ppt["revision"] == 1

        themed = client.patch(
            f"/api/v1/notebooks/{nb1['id']}/forge/presentations/{ppt['id']}/theme",
            json={"theme": "dark_tech"},
            headers=WRITE,
        )
        assert themed.status_code == 200 and themed.json()["theme"] == "dark_tech"

        refined = client.post(
            f"/api/v1/notebooks/{nb1['id']}/forge/presentations/{ppt['id']}/refine",
            json={"instruction": "补充死锁条件", "base_revision": 1, "target_slide_index": 2},
            headers=WRITE,
        )
        assert refined.status_code == 200 and refined.json()["revision"] == 2
        assert len(refined.json()["slides"]) == 4
        assert refined.json()["slides"][1]["title"] == "三态模型与死锁条件"
        for i in (0, 2, 3):
            assert refined.json()["slides"][i] == ppt["slides"][i]

        pptx_dl = client.get(f"/api/v1/notebooks/{nb1['id']}/forge/presentations/{ppt['id']}/export?format=pptx")
        assert pptx_dl.status_code == 200 and pptx_dl.content[:2] == b"PK"
        pdf_dl = client.get(f"/api/v1/notebooks/{nb1['id']}/forge/presentations/{ppt['id']}/export?format=pdf")
        assert pdf_dl.status_code == 200 and pdf_dl.content.startswith(b"%PDF-")

        # Cross-course isolation on PPT
        assert client.get(f"/api/v1/notebooks/{nb2['id']}/forge/presentations/{ppt['id']}").status_code == 404

        # 4. Audio script preview -> create podcast -> stream MP3 -> feed & summary -> isolation -> delete cleans file
        script_resp = client.post(
            f"/api/v1/notebooks/{nb1['id']}/forge/audio-overviews/script",
            json={"source_ids": [src_id], "format_mode": "duo_podcast", "target_minutes": 2},
            headers=WRITE,
        )
        assert script_resp.status_code == 200
        turns = script_resp.json()["turns"]
        assert len(turns) == 2

        aud_resp = client.post(
            f"/api/v1/notebooks/{nb1['id']}/forge/audio-overviews",
            json={
                "source_ids": [src_id],
                "format_mode": "duo_podcast",
                "confirmed_turns": turns,
                "tts": {"engine": "edge_tts", "model_id": "edge-neural", "host_voice": "zh-CN-XiaoxiaoNeural", "guest_voice": "zh-CN-YunxiNeural", "speed": 1.0},
            },
            headers=WRITE,
        )
        assert aud_resp.status_code == 200, aud_resp.text
        aud = aud_resp.json()
        assert aud["duration_seconds"] > 1.0
        assert aud["turns"][1]["start_sec"] > 0.0

        stream_resp = client.get(aud["audio_url"])
        assert stream_resp.status_code == 200 and len(stream_resp.content) > 10_000

        # Feed & summary include both presentation and audio_overview
        feed = client.get(f"/api/v1/notebooks/{nb1['id']}/forge/feed").json()
        feed_kinds = {item["kind"] for item in feed}
        assert {"presentation", "audio_overview"} <= feed_kinds
        summary = client.get(f"/api/v1/notebooks/{nb1['id']}/forge/summary").json()
        assert summary["generated_count"] >= 2

        # Folder assignment works with Migration 32 CHECK constraint
        folder = client.post(
            f"/api/v1/notebooks/{nb1['id']}/forge/folders/artifacts",
            json={"name": "多媒体复习包"},
            headers=WRITE,
        ).json()
        f_assign = client.patch(
            f"/api/v1/notebooks/{nb1['id']}/forge/artifacts/presentation/{ppt['id']}/folders",
            json={"add": [folder["id"]], "remove": []},
            headers=WRITE,
        )
        assert f_assign.status_code == 200 and folder["id"] in f_assign.json()

        # Cross-course isolation & cleanup on delete
        assert client.get(f"/api/v1/notebooks/{nb2['id']}/forge/audio-overviews/{aud['id']}").status_code == 404
        assert client.delete(f"/api/v1/notebooks/{nb1['id']}/forge/audio-overviews/{aud['id']}", headers=WRITE).status_code == 200
        assert client.get(aud["audio_url"]).status_code == 404
        assert client.delete(
            f"/api/v1/notebooks/{nb1['id']}/forge/presentations/{ppt['id']}",
            params={"base_revision": refined.json()["revision"], "base_updated_at": refined.json()["updated_at"]},
            headers=WRITE,
        ).status_code == 200


def test_v2_6d_pptx_strict_ooxml_office_compatibility_and_anti_void_layouts() -> None:
    """Regression guard: exported .pptx must pass strict ECMA-376 / MS Office Protected-View checks."""
    from backend.workspace.forge.ppt_exporter import (
        export_presentation_markdown,
        export_presentation_pptx,
        validate_pptx_ooxml,
    )
    from backend.workspace.forge.ppt_service import (
        PresentationResponse,
        SlideCard,
        SlideColumn,
        SlideItem,
        SlideMetric,
        SlideQuiz,
        SlideStep,
        SlideTable,
    )

    pres = PresentationResponse(
        id="p-ooxml-1",
        notebook_id="nb-1",
        title="数据库与网络精讲",
        theme="academic_blue",
        output_mode="full_deck",
        difficulty="default",
        config={"purpose": "exam_sprint", "density": "balanced", "output_mode": "full_deck"},
        meta={"source_filenames": ["数据库系统概论.pdf", "计算机网络.pdf"], "conversation_titles": ["拥塞窗口讨论"]},
        slides=[
            SlideItem(
                index=1,
                layout="cover",
                section_tag="期末冲刺",
                title="数据库与网络精讲",
                subtitle="吃透核心架构与高频考点",
                speaker_notes="封面开场：今天聚焦两大高频考点。",
            ),
            SlideItem(
                index=2,
                layout="agenda",
                section_tag="路线图",
                title="三大模块全景导航",
                subtitle="按分值权重拆解",
                cards=[
                    SlideCard(tag="01", title="三级模式与规范化", body="抽象边界与依赖消解", points=["逻辑独立性", "物理独立性"], highlight="必考简答"),
                    SlideCard(tag="02", title="事务与并发控制", body="ACID 与封锁协议", points=["2PL 保证可串行化"], highlight="大题高频"),
                    SlideCard(tag="03", title="TCP 拥塞控制", body="四大阶段窗口演进", points=["慢开始指数增长"], highlight="计算必考"),
                ],
                speaker_notes="先带学生看整节课路线图。",
                source_refs=["数据库系统概论.pdf · 第1章"],
            ),
            SlideItem(
                index=3,
                layout="concept_cards",
                section_tag="01 · 底层骨架",
                title="关系模型三要素",
                cards=[
                    SlideCard(
                        tag="结构",
                        title="二维表与关系模式",
                        body="关系是一张规范化二维表",
                        points=["**元组**对应行，**属性**对应列", "属性取值不可再分（1NF）"],
                        highlight="考点：候选码 vs 主码",
                    ),
                    SlideCard(
                        tag="操作",
                        title="集合级关系代数",
                        body="面向集合的查询与更新运算",
                        points=["基本运算：并、差、笛卡尔积、选择、投影", "连接与除法可由基本运算推导"],
                        highlight="考点：自然连接去重",
                    ),
                    SlideCard(
                        tag="完整性",
                        title="实体与参照约束",
                        body="保证数据正确性与一致性",
                        points=["主码唯一且非空", "外码取空值或等于被参照主码"],
                        highlight="易错：外码允许为空",
                    ),
                ],
                takeaway="结构定表、操作查表、完整性护表。",
                speaker_notes="三要素缺一不可，重点强调外码可为空。",
                source_refs=["数据库系统概论.pdf · 第2章"],
            ),
            SlideItem(
                index=4,
                layout="concept_cards",
                section_tag="旧版兼容",
                title="紧凑横向条带自适应",
                cards=[
                    SlideCard(tag="01", title="短卡片一", body="无子要点时自动走横向条带避免空洞"),
                    SlideCard(tag="02", title="短卡片二", body="高度自适应贴合内容"),
                ],
                speaker_notes="验证旧版短卡片不会拉伸出大片空白。",
            ),
            SlideItem(
                index=5,
                layout="process_steps",
                section_tag="02 · 规范化",
                title="关系模式四步演进",
                steps=[
                    SlideStep(step_no="1NF", title="原子列", detail="消除表中嵌套表与复合属性", tag="列不可再分"),
                    SlideStep(step_no="2NF", title="去部分依赖", detail="非主属性完全函数依赖于码", tag="拆复合码"),
                    SlideStep(step_no="3NF", title="去传递依赖", detail="非主属性不传递依赖于码", tag="消间接依赖"),
                    SlideStep(step_no="BCNF", title="决定因素皆超码", detail="消除主属性对码的异常依赖", tag="最强无损"),
                ],
                speaker_notes="规范化本质是逐层拆表消除冗余。",
            ),
            SlideItem(
                index=6,
                layout="two_column",
                section_tag="对比",
                title="共享锁 vs 排他锁",
                left_column=SlideColumn(heading="S 锁（读锁）", points=["允许多个事务并发读", "阻塞其他事务加 X 锁"]),
                right_column=SlideColumn(heading="X 锁（写锁）", points=["独占读写权限", "阻塞任何 S/X 锁请求"]),
                speaker_notes="记住 S-S 兼容，其余全部互斥。",
            ),
            SlideItem(
                index=7,
                layout="table_compare",
                section_tag="对比表",
                title="隔离级别与并发异常",
                table=SlideTable(
                    headers=["隔离级别", "脏读", "不可重复读", "幻读"],
                    rows=[["读已提交", "避免", "可能", "可能"], ["可重复读", "避免", "避免", "可能"]],
                ),
                speaker_notes="隔离级别越高并发度越低。",
            ),
            SlideItem(
                index=8,
                layout="metric_cards",
                section_tag="权重",
                title="核心考点分值分布",
                metrics=[
                    SlideMetric(label="SQL 查询", value="30%", detail="嵌套与分组聚合"),
                    SlideMetric(label="事务并发", value="25%", detail="冲突可串行化"),
                ],
                bullets=["两块合计超过一半卷面分"],
                speaker_notes="复习时间要向高权重章节倾斜。",
            ),
            SlideItem(
                index=9,
                layout="quiz_check",
                section_tag="随堂自测",
                title="外码完整性快检",
                quiz=SlideQuiz(
                    question="关于参照完整性，下列说法正确的是？",
                    options=["A. 外码绝对不能为空", "B. 外码可为空或等于被参照主码", "C. 外码必须是本表主码", "D. 主码允许重复"],
                    answer="B",
                    explanation="参照完整性允许外码取空值，或等于被参照关系中某元组的主码值。",
                ),
                speaker_notes="先停 10 秒让学生选，再点击揭晓答案。",
            ),
            SlideItem(
                index=10,
                layout="summary",
                section_tag="收束",
                title="考前行动清单",
                cards=[
                    SlideCard(tag="01", title="默写规范化判定", body="手推候选码与最高范式", highlight="10 分钟"),
                    SlideCard(tag="02", title="演练拥塞窗口图", body="画清慢开始与快恢复折线", highlight="必拿分"),
                ],
                takeaway="先画结构再做题，概念边界零混淆。",
                speaker_notes="最后用口诀收束全课。",
            ),
        ],
        slide_count=10,
        revision=1,
        created_at="2026-12-09T00:00:00Z",
        updated_at="2026-12-09T00:00:00Z",
    )

    pptx_bytes, pptx_name = export_presentation_pptx(pres)
    assert pptx_name.endswith(".pptx")
    assert pptx_bytes[:2] == b"PK"
    # Must pass ALL strict OOXML checks (notesMasterIdLst, top-down timing cTn IDs, no grpId, no printerSettings, Widescreen app.xml)
    issues = validate_pptx_ooxml(pptx_bytes)
    assert issues == [], f"OOXML issues found: {issues}"

    md_bytes, md_name = export_presentation_markdown(pres)
    assert md_name.endswith(".md")
    md_text = md_bytes.decode("utf-8")
    assert "数据库系统概论.pdf" in md_text
    assert "拥塞窗口讨论" in md_text
    assert "考点：候选码 vs 主码" in md_text
    assert "资料溯源" in md_text


def test_v2_6d_outline_only_workflow_edit_export_md_and_convert(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify outline_only mode: auto page range, feed badge, MD export, manual edit, refine, and convert to full_deck."""
    from backend.workspace.forge.ppt_exporter import validate_pptx_ooxml

    monkeypatch.setenv("EXAMNOTEBOOK_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("EXAMNOTEBOOK_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("EXAMNOTEBOOK_DISABLE_EMBEDDINGS", "1")

    seen_prompts: list[str] = []

    async def fake_llm(
        target: ForgeRuntimeTarget,
        *,
        system_instructions: str,
        user_prompt: str,
        schema_name: str = "forge_output",
        **kwargs: Any,
    ) -> ForgeLLMResult:
        seen_prompts.append(f"{schema_name}::{system_instructions[:220]}::{user_prompt[:320]}")
        return ForgeLLMResult(
            text=json.dumps({
                "title": "计算机网络拥塞控制深度大纲",
                "slides": [
                    {
                        "index": 1, "layout": "cover", "section_tag": "考前冲刺",
                        "title": "TCP 拥塞控制深度拆解", "subtitle": "四大阶段与窗口计算",
                        "bullets": [], "cards": [], "steps": [],
                        "left_heading": "", "left_points": [], "right_heading": "", "right_points": [],
                        "metrics": [], "table_headers": [], "table_rows": [],
                        "quiz_question": "", "quiz_options": [], "quiz_answer": "", "quiz_explanation": "",
                        "formula_latex": "", "visual_kind": "none", "visual_code": "",
                        "visual_brief": "深蓝科技风封面，右侧放抽象波形带宽装饰",
                        "source_refs": ["net_ch5.md · TCP 拥塞控制"],
                        "takeaway": "", "speaker_notes": "本讲梳理 TCP 拥塞控制核心规律。",
                    },
                    {
                        "index": 2, "layout": "concept_cards", "section_tag": "01 · 核心阶段",
                        "title": "四大控制机制对比", "subtitle": "把握阈值切换时机",
                        "bullets": [],
                        "cards": [
                            {
                                "tag": "01", "title": "慢开始", "body": "cwnd 从 1 指数翻倍增长",
                                "points": ["每经过 1 个 RTT 翻倍", "达到 ssthresh 后切入拥塞避免"],
                                "highlight": "易错：初始为 1 MSS",
                            },
                            {
                                "tag": "02", "title": "快恢复", "body": "3 次重复 ACK 触发线性回退",
                                "points": ["ssthresh = cwnd / 2", "cwnd 不重置为 1"],
                                "highlight": "对比：超时才回 1",
                            },
                        ],
                        "steps": [], "left_heading": "", "left_points": [], "right_heading": "", "right_points": [],
                        "metrics": [], "table_headers": [], "table_rows": [],
                        "quiz_question": "", "quiz_options": [], "quiz_answer": "", "quiz_explanation": "",
                        "formula_latex": "", "visual_kind": "none", "visual_code": "",
                        "visual_brief": "两列深浅对比卡片，下方配 cwnd 曲线小图",
                        "source_refs": ["net_ch5.md · 拥塞窗口演进"],
                        "takeaway": "超时回 1，三重复减半。", "speaker_notes": "考试最爱挖坑区分超时与 3 次重复 ACK。",
                    },
                    *[{"index": i, "layout": "content_bullets", "title": f"窗口计算 {i}"}
                      for i in range(3, 7)],
                    *([{"index": 7, "title": "用户手动新增真题演练"}]
                      if schema_name == "forge_presentation_convert" else []),
                ],
            }),
            generation_mode="llm",
            provider_name="Mock",
            model=target.model_id,
        )

    monkeypatch.setattr(llm_bridge, "call_forge_llm_with_runtime", fake_llm)

    with TestClient(app, base_url="http://127.0.0.1:8146") as client:
        ws = app.state.workspace
        with ws.lease() as store:
            with store.transaction(write=True) as conn:
                prov = create_provider(
                    conn,
                    ProviderCreatePayload(
                        preset_id="openrouter",
                        name="OpenRouter Mock",
                        protocol="openai_compat",
                        base_url="https://openrouter.ai/api/v1",
                        api_key="sk-test",
                        enabled=True,
                        models=[ProviderModelEntry(id="openai/gpt-5", display_name="GPT-5", slots=["chat"])],
                    ),
                )
                save_capability_slots(
                    conn,
                    [SlotUpdateItem(slot="chat", provider_id=prov.id, model_id="openai/gpt-5")],
                )

        nb = client.post("/api/v1/notebooks", json={"title": "计算机网络"}, headers=WRITE).json()
        src_id = _seed_source(ws, nb["id"], "net_ch5.md", "TCP 拥塞控制包含慢开始、拥塞避免、快重传与快恢复四个算法。")

        # 1. Create outline_only with auto length preset (no fixed slide_count!)
        res = client.post(
            f"/api/v1/notebooks/{nb['id']}/forge/presentations",
            json={
                "source_ids": [src_id],
                "output_mode": "outline_only",
                "purpose": "exam_sprint",
                "density": "detailed",
                "length_preset": "auto",
                "theme": "academic_blue",
            },
            headers=WRITE,
        )
        assert res.status_code == 200, res.text
        item = res.json()
        assert item["output_mode"] == "outline_only"
        assert "net_ch5.md" in item["outline_markdown"]
        assert "资料溯源" in item["outline_markdown"]
        assert "演讲者口播稿" in item["outline_markdown"]
        # Pure-content outline_only MUST NOT leak visual theme/layout/aesthetic directives!
        for forbidden in ("建议视觉基调", "建议版式", "构图建议", "可视化配图与设计指令", "#1d4ed8", "深蓝科技风"):
            assert forbidden not in item["outline_markdown"], f"Unexpected visual directive {forbidden!r} in pure outline"
        assert any("6–32" in p for p in seen_prompts)

        # Feed shows distinct "PPT 大纲" badge
        feed = client.get(f"/api/v1/notebooks/{nb['id']}/forge/feed").json()
        pres_feed = next(f for f in feed if f["id"] == item["id"])
        assert pres_feed["badge"] == "PPT 大纲"

        # 2. Export .md
        md_resp = client.get(f"/api/v1/notebooks/{nb['id']}/forge/presentations/{item['id']}/export?format=md")
        assert md_resp.status_code == 200
        assert "text/markdown" in (md_resp.headers.get("content-type") or "")
        assert "TCP 拥塞控制深度拆解" in md_resp.text

        # 3. User manually edits Markdown outline and saves -> export must preserve custom_markdown verbatim!
        edited_md = item["outline_markdown"] + "\n\n## 第 07 页：用户手动新增真题演练\n- 手动补充要点\n"
        patch_resp = client.patch(
            f"/api/v1/notebooks/{nb['id']}/forge/presentations/{item['id']}/outline",
            json={"base_revision": item["revision"], "custom_markdown": edited_md},
            headers=WRITE,
        )
        assert patch_resp.status_code == 200
        patched = patch_resp.json()
        assert patched["revision"] == 2
        assert "用户手动新增真题演练" in patched["outline_markdown"]

        md_resp2 = client.get(f"/api/v1/notebooks/{nb['id']}/forge/presentations/{item['id']}/export?format=md")
        assert "用户手动新增真题演练" in md_resp2.text

        # 4. Convert reviewed outline to full_deck -> switches badge & exports valid .pptx!
        conv_resp = client.post(
            f"/api/v1/notebooks/{nb['id']}/forge/presentations/{item['id']}/convert",
            json={"base_revision": patched["revision"], "theme": "warm_editorial"},
            headers=WRITE,
        )
        assert conv_resp.status_code == 200, conv_resp.text
        converted = conv_resp.json()
        assert converted["output_mode"] == "full_deck"
        assert converted["theme"] == "warm_editorial"
        assert converted["slide_count"] == 7
        assert converted["slides"][-1]["title"] == "用户手动新增真题演练"

        feed2 = client.get(f"/api/v1/notebooks/{nb['id']}/forge/feed").json()
        pres_feed2 = next(f for f in feed2 if f["id"] == item["id"])
        assert pres_feed2["badge"] == "教学 PPT"

        pptx_resp = client.get(f"/api/v1/notebooks/{nb['id']}/forge/presentations/{item['id']}/export?format=pptx")
        assert pptx_resp.status_code == 200
        assert validate_pptx_ooxml(pptx_resp.content) == []


def test_v2_6d_long_deck_auto_batching_over_20_slides(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Requesting >20 slides (e.g. 30-page chapter deck) automatically plans a master outline and expands in batches."""
    monkeypatch.setenv("EXAMNOTEBOOK_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("EXAMNOTEBOOK_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("EXAMNOTEBOOK_DISABLE_EMBEDDINGS", "1")

    call_log: list[tuple[str, str]] = []

    async def fake_llm(
        target: ForgeRuntimeTarget,
        *,
        system_instructions: str,
        user_prompt: str,
        schema_name: str = "forge_output",
        **kwargs: Any,
    ) -> ForgeLLMResult:
        call_log.append((schema_name, user_prompt[:400]))
        if schema_name == "forge_ppt_batch_plan":
            plan_slides = [
                {
                    "index": i,
                    "layout": "cover" if i == 1 else ("summary" if i == 30 else "concept_cards"),
                    "title": f"第 {i} 页主题",
                    "goal": f"讲解第 {i} 个知识点",
                    "visual_kind": "none",
                }
                for i in range(1, 31)
            ]
            return ForgeLLMResult(
                text=json.dumps({"title": "整章 30 页完整课件", "subtitle": "分批生成测试", "slides": plan_slides}),
                generation_mode="llm",
                provider_name="Mock",
                model=target.model_id,
            )
        if schema_name == "forge_presentation_deck_batch_1":
            batch_indices = range(1, 16)
        else:
            batch_indices = range(16, 31)
        slides_payload = [
            {
                "index": i,
                "layout": "cover" if i == 1 else ("summary" if i == 30 else "concept_cards"),
                "section_tag": f"第 {(i - 1) // 10 + 1} 章",
                "title": f"第 {i} 页主题",
                "subtitle": f"第 {i} 页核心结论",
                "bullets": [f"要点 {i}-A", f"要点 {i}-B"],
                "cards": [], "steps": [],
                "left_heading": "", "left_points": [], "right_heading": "", "right_points": [],
                "metrics": [], "table_headers": [], "table_rows": [],
                "quiz_question": "", "quiz_options": [], "quiz_answer": "", "quiz_explanation": "",
                "formula_latex": "", "visual_kind": "none", "visual_code": "",
                "visual_brief": "不应出现在纯内容大纲中",
                "source_refs": [f"chapter.md · 小节 {i}"],
                "takeaway": f"记住第 {i} 页结论",
                "speaker_notes": f"第 {i} 页口播备注。",
            }
            for i in batch_indices
        ]
        return ForgeLLMResult(
            text=json.dumps({"title": "整章 30 页完整课件", "slides": slides_payload}),
            generation_mode="llm",
            provider_name="Mock",
            model=target.model_id,
        )

    monkeypatch.setattr(llm_bridge, "call_forge_llm_with_runtime", fake_llm)

    with TestClient(app, base_url="http://127.0.0.1:8146") as client:
        ws = app.state.workspace
        with ws.lease() as store:
            with store.transaction(write=True) as conn:
                prov = create_provider(
                    conn,
                    ProviderCreatePayload(
                        preset_id="openrouter",
                        name="OpenRouter Mock",
                        protocol="openai_compat",
                        base_url="https://openrouter.ai/api/v1",
                        api_key="sk-test",
                        enabled=True,
                        models=[ProviderModelEntry(id="openai/gpt-5", display_name="GPT-5", slots=["chat"])],
                    ),
                )
                save_capability_slots(
                    conn,
                    [SlotUpdateItem(slot="chat", provider_id=prov.id, model_id="openai/gpt-5")],
                )

        nb = client.post("/api/v1/notebooks", json={"title": "操作系统整章"}, headers=WRITE).json()
        src_id = _seed_source(ws, nb["id"], "chapter.md", "操作系统进程调度、内存分页、死锁避免与文件系统完整章节讲义。")

        res = client.post(
            f"/api/v1/notebooks/{nb['id']}/forge/presentations",
            json={
                "source_ids": [src_id],
                "output_mode": "outline_only",
                "purpose": "lecture",
                "density": "detailed",
                "length_preset": "custom",
                "slide_count": 30,
            },
            headers=WRITE,
        )
        assert res.status_code == 200, res.text
        item = res.json()
        assert item["slide_count"] == 30
        assert [s["index"] for s in item["slides"]] == list(range(1, 31))
        assert item["meta"]["batched"] is True
        assert item["meta"]["batch_count"] == 2
        assert [c[0] for c in call_log] == [
            "forge_ppt_batch_plan",
            "forge_presentation_deck_batch_1",
            "forge_presentation_deck_batch_2",
        ]
        # Outline-only strips visual_brief across all 30 slides
        assert all(s["visual_brief"] == "" for s in item["slides"])
        assert "不应出现在纯内容大纲中" not in item["outline_markdown"]
        assert "建议视觉基调" not in item["outline_markdown"]


def test_forge_content_containers_enforce_canvas_max_width() -> None:
    """Regression guard: reading containers bind to --sn-reading-max-width, canvas views stay fluid 100%, and split-view auto-expands."""
    import re

    repo_root = Path(__file__).resolve().parents[2]
    forge_css = (repo_root / "frontend" / "src" / "workspace" / "forge" / "forge.css").read_text(encoding="utf-8")
    workspace_css = (repo_root / "frontend" / "src" / "workspace" / "workspace.css").read_text(encoding="utf-8")
    journal_css = (repo_root / "frontend" / "src" / "workspace" / "journal" / "journal.css").read_text(encoding="utf-8")

    reading_var_selectors = [
        ".sn-forge-form-card",
        ".sn-forge-paper-meta",
        ".sn-forge-paper-sheet",
        ".sn-forge-refine-bar",
        ".sn-audio-player-card",
        ".sn-audio-transcript",
        ".sn-ppt-outline-surface",
        ".sn-collection-folders",
        ".sn-typst-pdf-preview",
        ".sn-html-create-shell",
    ]
    for selector in reading_var_selectors:
        pattern = r"^" + re.escape(selector) + r"\s*\{([^}]*)\}"
        m = re.search(pattern, forge_css, flags=re.MULTILINE)
        assert m is not None, f"Missing CSS rule for {selector}"
        block = m.group(1)
        assert "var(--sn-reading-max-width" in block, f"{selector} not bound to --sn-reading-max-width"
        assert "margin: 0 auto" in block, f"{selector} missing centered margin: 0 auto"

    fluid_canvas_selectors = [
        ".sn-ppt-stage-layout",
        ".sn-mindmap-toolbar",
        ".sn-forge-mindmap-canvas",
        ".sn-forge-kpi-row",
    ]
    for selector in fluid_canvas_selectors:
        pattern = r"^" + re.escape(selector) + r"\s*\{([^}]*)\}"
        m = re.search(pattern, forge_css, flags=re.MULTILINE)
        assert m is not None, f"Missing CSS rule for {selector}"
        assert "max-width: 100%" in m.group(1), f"{selector} should be fluid 100%"

    preferences_ts = (repo_root / "frontend" / "src" / "workspace" / "preferences.ts").read_text(encoding="utf-8")

    assert "var(--sn-chat-max-width" in journal_css
    assert '.sn-split-host[data-split-active="true"]' in workspace_css
    # Split columns intentionally inherit --sn-reading-max-width and shrink to column width;
    # the 100% fluid option is driven by ReadingWidth === "full" in preferences.ts.
    assert '"--sn-reading-max-width": "100%"' in preferences_ts


