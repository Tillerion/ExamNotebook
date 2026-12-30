"""Wave 1 systematic quality governance regression suite.

Covers:
1. Full-stack Cloud Gateway + Guard + FastAPI route parity (including strict
   `active-version` and `regenerate` routes, query param blacklist checks, and
   `verify_workspace_action` enforcement on every write route).
2. `ForgeJobManager` (`jobs.py`) thread safety, cancel-vs-complete/error race
   protection, cross-notebook isolation, and error path/token redaction.
3. All 9 Forge creation/outline request models + Concept Graph list-length
   validation (`max_length=200` preventing SQLite `SQLITE_MAX_VARIABLE_NUMBER`
   HTTP 500) and `collect_course_evidence(..., budget=...)` consistency.
4. Shared `sanitize_error_text()` coverage (Windows paths with spaces, quoted
   paths, standard & mixed-slash UNC paths, POSIX paths, secret tokens) and
   cloud-mode error redaction.
5. Linear-time ReDoS regression checks for `typst_compiler.py` and
   `html_bundler.py` hardened regexes.
6. Cold-rollback compatibility guard for `workspace_settings` (`desktop_preferences_v1`).
"""

from __future__ import annotations

import ast
import asyncio
import json
import pathlib
import re
import sqlite3
import threading
import time
from types import SimpleNamespace

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from pydantic import ValidationError

from backend.app import app
from backend.cloud import gateway as cloud_gateway
from backend.cloud import routes as cloud_routes
from backend.cloud import worker as cloud_worker
from backend.workspace.common import WorkspaceError, sanitize_error_text
from backend.workspace.concept_graph import (
    EnrichConceptNodesPayload,
    GenerateConceptGraphPayload,
)
from backend.workspace.db import WorkspaceManager
from backend.workspace.forge import batch_service, html_bundler, typst_compiler
from backend.workspace.forge.audio_service import AudioOverviewCreateRequest
from backend.workspace.forge.book_service import (
    BookCompileAllRequest,
    BookConfirmRequest,
    BookOutlineCreateRequest,
    BookOutlineUpdateRequest,
    BookReaderStatePatchRequest,
)
from backend.workspace.forge.jobs import ForgeJobManager
from backend.workspace.forge.models import (
    BookmarkCreateRequest,
    ExamPaperCreateRequest,
    FlashcardCreateRequest,
    FlashcardGenerateRequest,
    FlashcardUpdateRequest,
    ForgeJobCreateRequest,
    InteractiveHtmlCreateRequest,
    MindMapCreateRequest,
    QuizCreateRequest,
    ReportCreateRequest,
)
from backend.workspace.forge.ppt_service import PresentationCreateRequest
from backend.workspace.settings import DesktopPreferences

_BLACKLIST_QUERY_PARAMS = frozenset(
    {
        "profile",
        "tenant",
        "tenant_id",
        "user_id",
        "backend",
        "access_token",
        "refresh_token",
        "token",
        "account",
    }
)


def _walk_api_routes(routes, prefix: str = "", parent_deps: tuple = ()):
    for route in routes:
        if isinstance(route, APIRoute):
            yield prefix + route.path, route, parent_deps
        elif hasattr(route, "original_router"):
            ctx = getattr(route, "include_context", None)
            sub_prefix = prefix + (getattr(ctx, "prefix", "") if ctx else "")
            ctx_deps = tuple(getattr(ctx, "dependencies", ()) or ())
            yield from _walk_api_routes(
                route.original_router.routes, sub_prefix, parent_deps + ctx_deps
            )
        elif hasattr(route, "routes"):
            yield from _walk_api_routes(
                route.routes, prefix + getattr(route, "path", ""), parent_deps
            )


def _sample_path(path_tmpl: str) -> str:
    def _repl(match: re.Match[str]) -> str:
        name = match.group(1)
        if "skill" in name:
            return "course:sample-skill"
        if "kind" in name or "scope" in name or "artifact_type" in name:
            return "quiz"
        if "position" in name or "index" in name or "page" in name:
            return "0"
        return "11111111-1111-4111-8111-111111111111"

    return re.sub(r"\{([^}:]+)(?::[^}]+)?\}", _repl, path_tmpl)


def _has_action_dep(dependant, parent_deps: tuple) -> bool:
    for dep in parent_deps:
        call = getattr(dep, "dependency", None)
        if call is not None and getattr(call, "__name__", "") == "verify_workspace_action":
            return True
    stack = [dependant]
    while stack:
        cur = stack.pop()
        call = getattr(cur, "call", None)
        if call is not None and getattr(call, "__name__", "") == "verify_workspace_action":
            return True
        stack.extend(getattr(cur, "dependencies", []))
    return False


# ---------------------------------------------------------------------------
# 1. Cloud Gateway, Routes, and Worker Guard Contract Parity
# ---------------------------------------------------------------------------


def test_all_api_routes_gateway_guard_and_csrf_invariants():
    api_routes = [
        (full_path, route, pdeps)
        for full_path, route, pdeps in _walk_api_routes(app.routes)
        if full_path.startswith("/api/v1/")
    ]
    assert len(api_routes) >= 200

    for full_path, route, pdeps in api_routes:
        methods = sorted(m for m in route.methods if m not in ("HEAD", "OPTIONS"))
        sp = _sample_path(full_path)

        # No query parameter may collide with Gateway's anti-spoofing blacklist.
        for qp in route.dependant.query_params:
            qname = (qp.alias or qp.name).lower()
            assert qname not in _BLACKLIST_QUERY_PARAMS, (
                f"Query param {qname!r} on {full_path} collides with gateway blacklist"
            )

        for method in methods:
            # Every mutating endpoint must enforce verify_workspace_action.
            if method in ("POST", "PUT", "PATCH", "DELETE"):
                assert _has_action_dep(route.dependant, pdeps), (
                    f"Mutating route {method} {full_path} missing verify_workspace_action"
                )

            # Every strict-permitted route in routes.py must also pass worker.ALLOWED.
            if cloud_routes.permitted(method, sp, False):
                assert cloud_worker.ALLOWED.fullmatch(sp), (
                    f"Strict route {method} {full_path} (sample={sp}) permitted by "
                    "routes.py but blocked by worker.ALLOWED"
                )

            # Every personal-permitted route must pass gateway PATH / PERSONAL_SKILL_PATH.
            if cloud_routes.permitted(method, sp, True):
                raw = sp.encode("ascii")
                gw_ok = bool(cloud_gateway.PATH.fullmatch(raw)) or (
                    method in ("PATCH", "DELETE")
                    and bool(cloud_gateway.PERSONAL_SKILL_PATH.fullmatch(raw))
                )
                assert gw_ok, (
                    f"Personal route {method} {full_path} (sample={sp}) blocked by gateway PATH"
                )


@pytest.mark.skipif(
    sqlite3.sqlite_version_info < (3, 51, 3), reason="use cloud-compatible Python"
)
def test_strict_gateway_and_guard_allow_regenerate_and_active_version(tmp_path):
    """End-to-end strict Gateway + Guard test proving regenerate & active-version reach the app."""
    from backend.tests.test_cloud import API, NB, Cluster

    cluster = Cluster(tmp_path / "strict_regen")
    try:
        cluster.admin("init")
        for name in ("alice", "bob"):
            cluster.admin("create", name, cluster.pw[name])
        cluster.start()
        alice = cluster.clients["alice"]
        cluster.login("alice")
        fake_conv = "22222222-2222-4222-8222-222222222222"
        fake_msg = "33333333-3333-4333-8333-333333333333"

        # Before Wave 1 fix, Guard returned 403 cloud_forbidden for both routes.
        # Now they pass Gateway + Guard and reach FastAPI (404 not_found for unknown conv/msg).
        res_ver = alice.patch(
            f"{NB}/{cluster.nid}/conversations/{fake_conv}/messages/{fake_msg}/active-version",
            json={"version_index": 0},
        )
        assert res_ver.status_code == 404, res_ver.text

        res_regen = alice.post(
            f"{NB}/{cluster.nid}/conversations/{fake_conv}/messages/{fake_msg}/regenerate",
            json={
                "run_id": "44444444-4444-4444-8444-444444444444",
                "mode": "mixed",
                "provider": "offline",
            },
        )
        assert res_regen.status_code == 404, res_regen.text

        # Strict mode still blocks personal-only routes & blacklisted query params.
        assert alice.get(f"{API}/settings/desktop-preferences").status_code == 403
        assert alice.get(f"{API}/notebooks?profile=strict").status_code == 403
    finally:
        cluster.stop()
        for client in cluster.clients.values():
            client.close()


# ---------------------------------------------------------------------------
# 2. ForgeJobManager Concurrency, Cancel Race, Isolation & Error Redaction
# ---------------------------------------------------------------------------


def _seed_two_notebooks(tmp_path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("EXAMNOTEBOOK_TEST_MODE", "1")
    monkeypatch.setenv("EXAMNOTEBOOK_DATA_DIR", str(tmp_path / "ws"))
    monkeypatch.setenv("EXAMNOTEBOOK_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    mgr = WorkspaceManager()
    with mgr.lease() as store, store.transaction(write=True) as conn:
        for nb_id, title in (("nb-alpha", "Alpha Course"), ("nb-beta", "Beta Course")):
            conn.execute(
                "INSERT INTO notebooks (id, title, description, archived, created_at, updated_at) "
                "VALUES (?, ?, '', 0, '2026-12-26T00:00:00Z', '2026-12-26T00:00:00Z')",
                (nb_id, title),
            )
    return mgr


def test_forge_job_manager_cross_notebook_isolation_and_cancel_race(
    tmp_path, monkeypatch: pytest.MonkeyPatch
):
    from backend.workspace.forge import jobs as forge_jobs

    mgr = _seed_two_notebooks(tmp_path, monkeypatch)
    started_evt = asyncio.Event()
    release_evt = asyncio.Event()

    async def fake_create_report(store, notebook_id, parsed_req, *, on_stage=None):
        started_evt.set()
        try:
            await release_evt.wait()
        except asyncio.CancelledError:
            # Simulate a service that catches CancelledError and returns or raises WorkspaceError
            # after cancel_job has already marked the record cancelled.
            return SimpleNamespace(id="rep-late", kind="report", title="Late Report")
        return SimpleNamespace(id="rep-1", kind="report", title="Report 1")

    monkeypatch.setattr(forge_jobs, "create_report", fake_create_report)
    monkeypatch.setattr(
        forge_jobs,
        "resolve_forge_provider_runtime",
        lambda conn, **kw: SimpleNamespace(
            kind="hub",
            cfg=SimpleNamespace(id="prov-1", recipient_revision="synthetic"),
            model_id="demo-model",
            display_label="Demo Model",
            reasoning_effort=None,
        ),
    )

    async def _run():
        jm = ForgeJobManager()
        req = ForgeJobCreateRequest(kind="report", payload={"allow_free_generation": True})
        job = jm.start_job(mgr, "nb-alpha", req)
        await asyncio.wait_for(started_evt.wait(), timeout=2.0)

        # Cross-notebook get/cancel/dismiss/retry must fail without affecting nb-alpha's active task.
        with pytest.raises(WorkspaceError) as exc_get:
            jm.get_job("nb-beta", job.id)
        assert exc_get.value.status == 404

        with pytest.raises(WorkspaceError) as exc_cancel:
            jm.cancel_job("nb-beta", job.id)
        assert exc_cancel.value.status == 404
        assert jm.get_job("nb-alpha", job.id).state != "cancelled"

        assert jm.dismiss_job("nb-beta", job.id) is False
        assert jm.get_job("nb-alpha", job.id).state != "cancelled"

        with pytest.raises(WorkspaceError) as exc_retry:
            jm.retry_job(mgr, "nb-beta", job.id)
        assert exc_retry.value.status == 404

        # Cancel from owning notebook; even though fake_create_report swallows CancelledError
        # and returns a result, state MUST remain "cancelled" (never overwritten to "completed").
        cancelled = jm.cancel_job("nb-alpha", job.id)
        assert cancelled.state == "cancelled"
        await asyncio.sleep(0.05)
        after = jm.get_job("nb-alpha", job.id)
        assert after.state == "cancelled"
        await jm.aclose()

    try:
        asyncio.run(_run())
    finally:
        mgr.close()


def test_forge_job_manager_error_redaction_and_thread_safe_listing(
    tmp_path, monkeypatch: pytest.MonkeyPatch
):
    from backend.workspace.forge import jobs as forge_jobs

    mgr = _seed_two_notebooks(tmp_path, monkeypatch)

    async def failing_create_report(store, notebook_id, parsed_req, *, on_stage=None):
        raise WorkspaceError(
            502,
            "provider_error",
            r"读取失败 'C:\Users\demo\My Folder\secret notes.pdf' "
            r"与 /\fileserver\share\hidden.txt token=sk-secret1234567890",
        )

    monkeypatch.setattr(forge_jobs, "create_report", failing_create_report)
    monkeypatch.setattr(
        forge_jobs,
        "resolve_forge_provider_runtime",
        lambda conn, **kw: SimpleNamespace(
            kind="hub",
            cfg=SimpleNamespace(id="prov-1", recipient_revision="synthetic"),
            model_id="demo-model",
            display_label="Demo Model",
            reasoning_effort=None,
        ),
    )

    async def _run():
        jm = ForgeJobManager()
        errors: list[Exception] = []
        stop = threading.Event()

        def reader_thread():
            while not stop.is_set():
                try:
                    jm.list_jobs("nb-alpha")
                except Exception as exc:  # pragma: no cover
                    errors.append(exc)
                    break

        t = threading.Thread(target=reader_thread, daemon=True)
        t.start()
        try:
            last_job = None
            for _ in range(12):
                last_job = jm.start_job(
                    mgr,
                    "nb-alpha",
                    ForgeJobCreateRequest(kind="report", payload={"allow_free_generation": True}),
                )
            await asyncio.sleep(0.15)
            assert last_job is not None
            failed = jm.get_job("nb-alpha", last_job.id)
            assert failed.state == "failed"
            assert failed.error_message is not None
            assert r"C:\Users" not in failed.error_message
            assert "fileserver" not in failed.error_message
            assert "sk-secret1234567890" not in failed.error_message
            assert "[路径已隐藏]" in failed.error_message
            assert "[已脱敏]" in failed.error_message
        finally:
            stop.set()
            t.join(timeout=2.0)
            await jm.aclose()
        assert not errors, f"Concurrent list_jobs raised: {errors}"

    try:
        asyncio.run(_run())
    finally:
        mgr.close()


# ---------------------------------------------------------------------------
# 3. All 9 Forge Services + Concept Graph List Bounds & Budget Consistency
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "model_cls,field_name,limit,extra",
    [
        (ExamPaperCreateRequest, "source_ids", 200, {}),
        (ExamPaperCreateRequest, "conversation_ids", 200, {}),
        (QuizCreateRequest, "source_ids", 200, {}),
        (QuizCreateRequest, "conversation_ids", 200, {}),
        (QuizCreateRequest, "mistake_ids", 200, {}),
        (FlashcardGenerateRequest, "source_ids", 200, {}),
        (FlashcardGenerateRequest, "conversation_ids", 200, {}),
        (ReportCreateRequest, "source_ids", 200, {}),
        (ReportCreateRequest, "conversation_ids", 200, {}),
        (MindMapCreateRequest, "source_ids", 200, {}),
        (MindMapCreateRequest, "conversation_ids", 200, {}),
        (InteractiveHtmlCreateRequest, "source_ids", 200, {}),
        (InteractiveHtmlCreateRequest, "conversation_ids", 200, {}),
        (PresentationCreateRequest, "source_ids", 200, {}),
        (PresentationCreateRequest, "conversation_ids", 200, {}),
        (AudioOverviewCreateRequest, "source_ids", 200, {}),
        (AudioOverviewCreateRequest, "conversation_ids", 200, {}),
        (BookOutlineCreateRequest, "source_ids", 200, {}),
        (BookOutlineCreateRequest, "conversation_ids", 200, {}),
        (BookOutlineUpdateRequest, "source_ids", 200, {"chapters": [{"title": "Ch 1"}]}),
        (BookConfirmRequest, "chapter_ids", 60, {}),
        (BookCompileAllRequest, "chapter_ids", 60, {}),
        (BookReaderStatePatchRequest, "completed_chapters", 200, {}),
        (FlashcardCreateRequest, "tags", 50, {"front": "Q", "back": "A"}),
        (FlashcardUpdateRequest, "tags", 50, {}),
        (BookmarkCreateRequest, "tags", 50, {"title": "T", "excerpt": "E"}),
        (GenerateConceptGraphPayload, "source_ids", 200, {}),
        (EnrichConceptNodesPayload, "source_ids", 200, {"titles": ["Topic A"]}),
    ],
)
def test_forge_and_concept_graph_reject_oversized_id_lists(model_cls, field_name, limit, extra):
    oversized = [f"id-{i}" for i in range(limit + 1)]
    payload = {**extra, field_name: oversized}
    with pytest.raises(ValidationError):
        model_cls.model_validate(payload)
    # Boundary at exact limit must remain valid
    at_limit = [f"id-{i}" for i in range(limit)]
    assert model_cls.model_validate({**extra, field_name: at_limit}) is not None


def _audit_evidence_calls(tree, filename):
    def name(expr):
        return expr.id if isinstance(expr, ast.Name) else getattr(expr, "attr", "")

    direct = shared = 0
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        fn = name(node.func)
        where = f"{filename}:{node.lineno} calls {fn}"
        if fn == "collect_course_evidence":
            budget = next((kw.value for kw in node.keywords if kw.arg == "budget"), None)
            assert budget is not None and not isinstance(budget, ast.Constant), f"{where} without budget="
            direct += 1
        elif fn == "collect_selection":
            # Only count callers wired to the actual target and evidence resolvers.
            assert [name(arg) for arg in node.args[3:5]] == [
                "resolve_forge_provider_runtime", "collect_course_evidence"
            ], f"{where} without the expected budget pipeline"
            shared += 1
    return direct, shared


def test_all_forge_collect_course_evidence_calls_pass_budget():
    forge_dir = pathlib.Path(__file__).resolve().parents[1] / "workspace" / "forge"
    direct = shared = 0
    for py_file in sorted(forge_dir.glob("*.py")):
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        explicit, delegated = _audit_evidence_calls(tree, py_file.name)
        direct += explicit
        shared += delegated
    assert direct + shared >= 21
    assert shared >= 8


@pytest.mark.parametrize("call", [
    "collect_course_evidence(db, nb)",
    "grounding.collect_course_evidence(db, nb, budget=None)",
    "collect_selection(db, nb, req, resolve_forge_provider_runtime, unrelated)",
])
def test_evidence_audit_rejects_unbudgeted_calls(call):
    with pytest.raises(AssertionError, match="without"):
        _audit_evidence_calls(ast.parse(call), "synthetic.py")


@pytest.mark.parametrize("request_type", [
    PresentationCreateRequest, InteractiveHtmlCreateRequest, AudioOverviewCreateRequest,
    QuizCreateRequest, ReportCreateRequest, FlashcardGenerateRequest, MindMapCreateRequest, ExamPaperCreateRequest,
])
def test_shared_selection_forwards_resolved_budget(monkeypatch, request_type):
    from contextlib import nullcontext
    from backend.workspace.forge import selection

    req = request_type(grounding_strategy="llm_outline", budget_tier="extended")
    target, expected, scope = object(), object(), SimpleNamespace(warnings=[])
    calls = []

    def resolve_budget(model, *args, **kwargs):
        assert model is target
        assert kwargs["tool_kind"] == req.tool_kind and kwargs["budget_tier"] == req.budget_tier
        return expected

    def collect(conn, notebook_id, *, budget, routed_scope=None, **kwargs):
        assert budget is expected
        calls.append(routed_scope)
        return SimpleNamespace(chapter_gaps=[], parse_warnings=[])

    async def route(budget):
        assert budget is expected
        return scope

    monkeypatch.setattr(selection, "resolve_target_grounding_budget", resolve_budget)
    _, budget, bundle, inputs = selection.collect_selection(
        None, "nb", req, lambda *a, **kw: target, collect,
    )
    assert budget is expected
    store = SimpleNamespace(transaction=lambda **kw: nullcontext())
    routing = SimpleNamespace(resolve=route, check=lambda conn: None)
    asyncio.run(selection.finish_selection(store, "nb", routing, bundle, inputs, collect))
    assert calls == [None, scope]


# ---------------------------------------------------------------------------
# 4. Shared Error Sanitization (Windows/UNC/Mixed-UNC/POSIX/Secrets)
# ---------------------------------------------------------------------------


def test_sanitize_error_text_redacts_paths_and_secrets_in_linear_time():
    raw = (
        r"Open failed: 'C:\Users\alice\My Notes\final exam.pdf' "
        r"and D:\Program Files\App\bin\tool.exe "
        r"and \\corp-nas\dept share\doc.docx "
        r"and /\evil-host\share\key.pem "
        r"and \/other-host/share/data.db "
        r"and '/home/alice/my workspace/secret.txt' "
        r"with Bearer eyJhbGciOiJIUzI1NiJ9.payload.sig and sk-live1234567890"
    )
    cleaned = sanitize_error_text(raw, collapse_whitespace=True)
    for leaked in (
        "alice",
        "My Notes",
        "Program Files",
        "corp-nas",
        "evil-host",
        "other-host",
        "eyJhbGciOiJIUzI1NiJ9",
        "sk-live1234567890",
    ):
        assert leaked not in cleaned, f"Leaked {leaked!r} in {cleaned!r}"
    assert "[路径已隐藏]" in cleaned
    assert "[已脱敏]" in cleaned
    assert batch_service.sanitize_batch_text(raw) == sanitize_error_text(
        raw, max_len=300, collapse_whitespace=True
    )

    # AUD-P2-02: Unquoted Windows/UNC paths followed by same-line slash tokens
    # (e.g. a/b, HTTP/1.1) must preserve intervening Chinese error details while
    # still redacting quoted/unquoted paths with spaces and mixed slashes.
    assert (
        sanitize_error_text(r"读取 C:\data\foo.pdf 失败，请检查 a/b 状态")
        == "读取 [路径已隐藏] 失败，请检查 a/b 状态"
    )
    assert (
        sanitize_error_text(r"加载 C:\Users\demo\file.pdf 时发生 HTTP/1.1 500 错误")
        == "加载 [路径已隐藏] 时发生 HTTP/1.1 500 错误"
    )
    assert (
        sanitize_error_text(r'读取 "C:\Program Files\App\foo bar.pdf" 失败')
        == '读取 "[路径已隐藏]" 失败'
    )
    assert (
        sanitize_error_text(r"打开 C:\My Folder\sub dir\doc.docx 失败，参考 a/b")
        == "打开 [路径已隐藏] 失败，参考 a/b"
    )
    assert (
        sanitize_error_text(r"读取 \\corp-nas\dept share\doc.docx 失败，请检查 a/b 状态")
        == "读取 [路径已隐藏] 失败，请检查 a/b 状态"
    )
    assert (
        sanitize_error_text(r"读取 C:/data/foo.pdf 失败，请检查 a/b 状态")
        == "读取 [路径已隐藏] 失败，请检查 a/b 状态"
    )

    # Linear-time bound on adversarial long path-like inputs (< 5 ms each).
    for adv in (
        "C:\\" + "a\\" * 10000 + "\n",
        "C:\\" + "a " * 5000 + "!",
        "C:\\" + "a\\b " * 2500 + "!",
        "\\\\" + "a " * 5000 + "!",
    ):
        t0 = time.perf_counter()
        sanitize_error_text(adv)
        assert (time.perf_counter() - t0) * 1000.0 < 5.0


# ---------------------------------------------------------------------------
# 5. Typst Compiler & HTML Bundler ReDoS Regression Tests
# ---------------------------------------------------------------------------


def test_typst_and_html_bundler_hardened_regexes_linear_and_accurate():
    # Functional accuracy checks
    assert typst_compiler.strip_inline_citation_noise("牛顿第二定律 （依据：物理讲义.pdf 第 3 页）。") == "牛顿第二定律。"
    assert typst_compiler._split_section_heading("一、选择题（本大题共 5 小题，每小题 4 分，共 20 分）") == (
        "一、选择题",
        "本大题共 5 小题，每小题 4 分，共 20 分",
    )
    assert typst_compiler._split_section_heading("二、填空题：共 4 小题，每小题 5 分。") == (
        "二、填空题",
        "共 4 小题，每小题 5 分",
    )
    assert typst_compiler._split_section_heading("三、判断题   10 题，每题 1 分，共 10 分") == (
        "三、判断题",
        "10 题，每题 1 分，共 10 分",
    )
    # AUD-P1-01: trailing answer blank stripping semantics & strict O(N) performance
    assert typst_compiler._strip_trailing_answer_blanks("请计算结果   答：____") == "请计算结果"
    assert (
        typst_compiler._strip_trailing_answer_blanks("请计算结果 答：____ 参考答：（  ）")
        == "请计算结果"
    )
    assert (
        typst_compiler._strip_trailing_answer_blanks("请计算结果答：____答：----参考答：( )")
        == "请计算结果"
    )
    assert (
        typst_compiler._strip_trailing_answer_blanks("答：____ 正文内容保留")
        == "答：____ 正文内容保留"
    )
    assert (
        typst_compiler._clean_question_stem("1. 求导数   答：____   参考答：（ ）", strip_repeat_score=False)
        == "1. 求导数"
    )
    for adv_blank in (
        "答：____ " * 5000 + "!",
        "答：____" * 5000 + "!",
        "答：____ " * 5000,
        "答：____" * 5000,
    ):
        t_blank = time.perf_counter()
        typst_compiler._strip_trailing_answer_blanks(adv_blank)
        typst_compiler._TRAILING_ANSWER_BLANK_RE.search(adv_blank)
        blank_ms = (time.perf_counter() - t_blank) * 1000.0
        assert blank_ms < 50.0, f"Trailing blank stripping took {blank_ms:.1f} ms (expected < 50 ms)"

    m_score = typst_compiler._TRAILING_SCORE_DOTS_RE.search("由能量守恒得 v = 2 m/s ……（4 分）")
    assert m_score is not None and m_score.group(1) == "4 分"
    assert typst_compiler._infer_standard_subject_footer("高等数学 · 期末模拟试卷（教师解析版）") == "高等数学试题"
    assert r"\lt" in html_bundler.heal_source_html("$$a < b > c$$")
    assert r"\gt" in html_bundler.heal_source_html("$$a < b > c$$")

    # Adversarial 20,000-char ReDoS checks (all must complete in < 50ms)
    n = 20_000
    spaces = " " * n + "!"
    parens = "（" + " " * n + "）"
    no_brace = "a" * n + "!"

    t0 = time.perf_counter()
    typst_compiler.strip_inline_citation_noise(spaces)
    typst_compiler._TRAILING_ANSWER_BLANK_RE.search(spaces)
    typst_compiler._TRAILING_ANSWER_BLANK_RE.search(parens)
    typst_compiler._TRAILING_SCORE_DOTS_RE.search(spaces)
    typst_compiler._TRAILING_SCORE_DOTS_RE.search(parens)
    typst_compiler._split_section_heading(spaces)
    typst_compiler._split_section_heading(parens)
    typst_compiler._infer_standard_subject_footer(spaces)
    html_bundler.heal_source_html(f"$${spaces}$$")
    # SVG CSS extractor with no braces
    import xml.etree.ElementTree as ET

    svg_root = ET.fromstring(f"<svg><style>{no_brace}</style></svg>")
    typst_compiler._extract_safe_svg_css_rules(svg_root)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    assert elapsed_ms < 80.0, f"Hardened regex suite took {elapsed_ms:.1f} ms (expected < 80 ms)"


# ---------------------------------------------------------------------------
# 6. Cold-Rollback Compatibility Guard for workspace_settings
# ---------------------------------------------------------------------------


def test_desktop_preferences_mirror_remains_v105_extra_forbid_compatible(
    tmp_path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("EXAMNOTEBOOK_TEST_MODE", "1")
    monkeypatch.setenv("EXAMNOTEBOOK_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("EXAMNOTEBOOK_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))

    with TestClient(app, base_url="http://127.0.0.1") as client:
        r0 = client.get("/api/v1/settings/desktop-preferences?device_profile=mobile")
        assert r0.status_code == 200
        scope = r0.json()["scope"]

        payload = {
            "scope": scope,
            "revision": 1,
            "preferences": {
                "themeMode": "dark",
                "accentColor": "green",
                "customAccentHex": "#2643e6",
                "readingWidth": "standard",
                "readingPaper": "white",
                "readingZhFont": "wenyuan-serif",
                "readingLatinFont": "serif-classic",
                "uiZhFont": "wenyuan-sans",
                "uiLatinFont": "google-sans",
                "readingSize": 15.5,
                "readingSpacing": 1.7,
                "pdfFlowSize": 17.5,
                "instantGrade": True,
                "uiScale": 1.0,
                "leftWidth": 271,
                "rightWidth": 317,
                "leftCollapsed": False,
                "rightCollapsed": False,
                "courseArt": True,
                "forgeNewTab": True,
            },
        }
        r_save = client.put(
            "/api/v1/settings/desktop-preferences?device_profile=mobile",
            json=payload,
            headers={
                "origin": "http://127.0.0.1",
                "x-examnotebook-action": "workspace",
            },
        )
        assert r_save.status_code == 200, r_save.text

        # Inspect persisted desktop_preferences_v1 directly: must NOT contain pdfFlowSize
        # and must validate cleanly against strict extra="forbid" DesktopPreferences.
        with app.state.workspace.lease() as store, store.transaction(write=False) as conn:
            row = conn.execute(
                "SELECT value_json FROM workspace_settings WHERE key = 'desktop_preferences_v1'"
            ).fetchone()
            assert row is not None
            stored = json.loads(row[0])
            prefs = stored["preferences"]
            assert "pdfFlowSize" not in prefs
            DesktopPreferences.model_validate(prefs)
