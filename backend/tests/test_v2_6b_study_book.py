"""V2-6b Regression tests: Interactive Study Book (精讲教材) 4-step controllable workflow."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any
import uuid

from fastapi.testclient import TestClient
import pytest

from backend.app import app
from backend.workspace.db import WorkspaceManager, utc_now
from backend.workspace.forge import book_service, llm_bridge
from backend.workspace.forge.llm_bridge import ForgeLLMResult, ForgeRuntimeTarget
from backend.workspace.providers.registry import (
    ProviderCreatePayload,
    ProviderModelEntry,
    SlotUpdateItem,
    create_provider,
    save_capability_slots,
)

WRITE = {"Origin": "http://127.0.0.1:8146", "X-ExamNotebook-Action": "workspace"}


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
                ) VALUES (?, ?, ?, 1, 1, 1, '{"kind":"text","line_start":1,"line_end":12}', ?)
                """,
                (str(uuid.uuid4()), notebook_id, sid, text),
            )
    return sid


def _configure_mock_provider(ws: WorkspaceManager) -> None:
    with ws.lease() as store:
        with store.transaction(write=True) as conn:
            provider = create_provider(
                conn,
                ProviderCreatePayload(
                    name="Mock Book Provider",
                    preset_id="openai",
                    protocol="openai_compat",
                    base_url="https://mock.local/v1",
                    api_key="sk-mock-book",
                    enabled=True,
                    models=[
                        ProviderModelEntry(
                            id="mock-book-llm",
                            display_name="Mock Book LLM",
                            enabled=True,
                        )
                    ],
                ),
            )
            save_capability_slots(
                conn,
                [
                    SlotUpdateItem(
                        slot="chat",
                        provider_id=provider.id,
                        model_id="mock-book-llm",
                    ),
                ],
            )


def _mock_chapter_payload(chapter_title: str) -> dict[str, Any]:
    return {
        "blocks": [
            {
                "block_type": "intro",
                "title": f"{chapter_title} · 导学",
                "summary_markdown": f"本节系统梳理《{chapter_title}》的核心概念与高频考点。",
                "learning_goals": ["掌握核心定义与边界条件", "能独立完成标准例题分析"],
                "prerequisite_hint": "了解基本关系模型与事务语义。",
                "source_refs": ["数据库讲义.md"],
            },
            {
                "block_type": "concept",
                "title": "ACID 性质与隔离级别",
                "markdown": "事务必须满足 **原子性、一致性、隔离性、持久性**。\n\n常见并发异常：脏读、不可重复读、幻读。",
                "key_takeaway": "记住口诀：读未提交全都有，读已提交去脏读，可重复读去不可重复读。",
                "visual_kind": "none",
                "visual_code": "",
                "source_refs": ["数据库讲义.md"],
            },
            {
                "block_type": "worked_example",
                "title": "判断两阶段封锁协议冲突调度",
                "problem_markdown": "给定调度 $S = r_1(A), w_2(A), w_1(B), r_2(B)$，判断是否冲突可串行化。",
                "hint": "画出前驱图（Precedence Graph），检查是否存在有向环。",
                "steps": [
                    {"title": "找出所有冲突操作对", "body_markdown": "对数据项 A：$r_1(A) \\to w_2(A)$，得边 $T_1 \\to T_2$。"},
                    {"title": "检查数据项 B 并判环", "body_markdown": "对数据项 B：$w_1(B) \\to r_2(B)$，仍为 $T_1 \\to T_2$，无环。"},
                ],
                "final_answer_markdown": "前驱图无环，因此调度 S 冲突可串行化，等价串行顺序为 $T_1 \\to T_2$。",
                "source_refs": ["数据库讲义.md"],
            },
            {
                "block_type": "checkpoint_quiz",
                "title": "随堂 2 题快检",
                "intro": "检测你对本节核心隔离级别的理解。",
                "questions": [
                    {
                        "id": "q-1",
                        "question_type": "single_choice",
                        "stem": "以下哪种隔离级别可以彻底避免脏读，但仍可能出现不可重复读？",
                        "options": ["A. 读未提交", "B. 读已提交", "C. 可串行化", "D. 快照隔离"],
                        "answer": "B",
                        "explanation": "读已提交（Read Committed）保证只能读到已提交版本，从而消除脏读。",
                        "knowledge_point": "事务隔离级别",
                    },
                    {
                        "id": "q-2",
                        "question_type": "true_false",
                        "stem": "判断：严格两阶段封锁（Strict 2PL）可避免级联回滚。",
                        "options": ["A. 正确", "B. 错误"],
                        "answer": "A",
                        "explanation": "Strict 2PL 持有排他锁直到事务提交或中止，其他事务不会读到未提交写。",
                        "knowledge_point": "两阶段封锁协议",
                    },
                ],
                "source_refs": ["数据库讲义.md"],
            },
            {
                "block_type": "flashcards",
                "title": "本节重点记忆卡",
                "intro": "翻转背诵本节高频术语。",
                "cards": [
                    {
                        "id": "fc-1",
                        "card_type": "qa",
                        "front": "什么是脏读（Dirty Read）？",
                        "back": "事务 T1 读取了事务 T2 尚未提交的修改，若 T2 回滚则 T1 读到无效数据。",
                        "hint": "并发异常",
                    }
                ],
                "source_refs": ["数据库讲义.md"],
            },
        ]
    }


def test_v2_6b_study_book_full_lifecycle_manual_mistake_looseleaf_and_isolation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("EXAMNOTEBOOK_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("EXAMNOTEBOOK_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("EXAMNOTEBOOK_DISABLE_EMBEDDINGS", "1")

    compile_calls: list[str] = []

    async def fake_llm(
        target: ForgeRuntimeTarget,
        *,
        system_instructions: str,
        user_prompt: str,
        schema_name: str = "forge_output",
        **kwargs: Any,
    ) -> ForgeLLMResult:
        if schema_name == "forge_book_outline":
            return ForgeLLMResult(
                text=json.dumps(
                    {
                        "title": "数据库事务与索引精讲教材",
                        "subtitle": "从并发控制到 B+ 树索引",
                        "chapters": [
                            {
                                "title": "事务 ACID 与并发异常",
                                "goal": "理解四种隔离级别与三大并发异常",
                                "estimated_minutes": 14,
                                "key_concepts": ["ACID", "脏读", "隔离级别"],
                            },
                            {
                                "title": "两阶段封锁与死锁处理",
                                "goal": "掌握 2PL 与等待图检测死锁",
                                "estimated_minutes": 16,
                                "key_concepts": ["2PL", "Strict 2PL", "前驱图"],
                            },
                            {
                                "title": "B+ 树索引与查询优化",
                                "goal": "对比聚簇与非聚簇索引的回表成本",
                                "estimated_minutes": 18,
                                "key_concepts": ["B+树", "回表", "覆盖索引"],
                            },
                        ],
                    },
                    ensure_ascii=False,
                ),
                generation_mode="llm",
                provider_name="Mock Book Provider",
                model=target.model_id,
            )
        if schema_name == "forge_book_chapter_compile":
            compile_calls.append(user_prompt[:120])
            return ForgeLLMResult(
                text=json.dumps(_mock_chapter_payload("精讲章节"), ensure_ascii=False),
                generation_mode="llm",
                provider_name="Mock Book Provider",
                model=target.model_id,
            )
        if schema_name == "forge_book_block_rewrite":
            return ForgeLLMResult(
                text=json.dumps(
                    {
                        "title": "ACID 性质（通俗改写版）",
                        "markdown": "可以把事务理解成银行转账：要么扣款和到账一起成功，要么一起撤销。",
                        "key_takeaway": "转账不丢钱，全靠 ACID 兜底。",
                        "visual_kind": "none",
                        "visual_code": "",
                    },
                    ensure_ascii=False,
                ),
                generation_mode="llm",
                provider_name="Mock Book Provider",
                model=target.model_id,
            )
        raise AssertionError(f"Unexpected schema_name: {schema_name}")

    monkeypatch.setattr(llm_bridge, "call_forge_llm_with_runtime", fake_llm)

    with TestClient(app, base_url="http://127.0.0.1:8146") as client:
        nb1 = client.post(
            "/api/v1/notebooks",
            json={"title": "数据库系统原理", "description": "事务与索引"},
            headers=WRITE,
        ).json()
        nb2 = client.post(
            "/api/v1/notebooks",
            json={"title": "计算机网络", "description": "隔离验证课"},
            headers=WRITE,
        ).json()
        nb1_id = nb1["id"]
        nb2_id = nb2["id"]

        ws = WorkspaceManager()
        _configure_mock_provider(ws)
        sid = _seed_source(
            ws,
            nb1_id,
            "数据库讲义.md",
            "# 数据库事务\n事务具有原子性、一致性、隔离性、持久性。\n两阶段封锁分为加锁与解锁两阶段。\nB+树叶子节点构成有序链表。",
        )

        # 1. Step 1: Create outline (book stays outline_draft, zero chapters compiled yet)
        r_out = client.post(
            f"/api/v1/notebooks/{nb1_id}/forge/books/outline",
            json={
                "source_ids": [sid],
                "title": "数据库事务精讲",
                "depth_preset": "standard",
                "extra_prompt": "偏重期末简答和计算题",
            },
            headers=WRITE,
        )
        assert r_out.status_code == 200, r_out.text
        book = r_out.json()
        book_id = book["id"]
        assert book["status"] == "outline_draft"
        assert len(book["chapters"]) == 3
        assert all(c["status"] == "pending" for c in book["chapters"])
        assert len(compile_calls) == 0

        # 2. Step 2: Outline Review Gate — rename, mark ch2 focus, skip ch3, add ch4
        ch1_id = book["chapters"][0]["id"]
        ch2_id = book["chapters"][1]["id"]
        ch3_id = book["chapters"][2]["id"]
        r_patch = client.patch(
            f"/api/v1/notebooks/{nb1_id}/forge/books/{book_id}/outline",
            json={
                "title": "数据库事务与并发控制精讲",
                "chapters": [
                    {
                        "id": ch1_id,
                        "title": "第1章：ACID 与并发异常（已审）",
                        "goal": "吃透四种隔离级别",
                        "priority_flag": "normal",
                        "skipped": False,
                        "estimated_minutes": 15,
                        "key_concepts": ["ACID", "脏读"],
                    },
                    {
                        "id": ch2_id,
                        "title": "第2章：2PL 与冲突可串行化",
                        "goal": "重点深讲前驱图判环",
                        "priority_flag": "focus",
                        "skipped": False,
                        "estimated_minutes": 20,
                        "key_concepts": ["2PL", "前驱图"],
                    },
                    {
                        "id": ch3_id,
                        "title": "第3章：B+ 树索引",
                        "goal": "暂时跳过",
                        "priority_flag": "normal",
                        "skipped": True,
                        "estimated_minutes": 12,
                        "key_concepts": ["B+树"],
                    },
                    {
                        "title": "第4章：MVCC 快照读与当前读",
                        "goal": "用户新增补充章节",
                        "priority_flag": "normal",
                        "skipped": False,
                        "estimated_minutes": 15,
                        "key_concepts": ["MVCC", "ReadView"],
                    },
                ],
            },
            headers=WRITE,
        )
        assert r_patch.status_code == 200, r_patch.text
        patched = r_patch.json()
        assert patched["title"] == "数据库事务与并发控制精讲"
        assert len(patched["chapters"]) == 4
        assert patched["chapters"][1]["priority_flag"] == "focus"
        assert patched["chapters"][2]["status"] == "skipped"

        # 3. Step 3: Confirm outline -> compiles ONLY Chapter 1!
        r_conf = client.post(
            f"/api/v1/notebooks/{nb1_id}/forge/books/{book_id}/confirm",
            json={},
            headers=WRITE,
        )
        assert r_conf.status_code == 200, r_conf.text
        confirmed = r_conf.json()
        assert confirmed["status"] == "active"
        assert len(compile_calls) == 1
        assert confirmed["chapters"][0]["status"] == "ready"
        assert len(confirmed["chapters"][0]["blocks"]) == 5
        assert confirmed["chapters"][1]["status"] == "pending"
        assert confirmed["chapters"][2]["status"] == "skipped"
        assert confirmed["chapters"][3]["status"] == "pending"

        ch1_blocks = confirmed["chapters"][0]["blocks"]
        concept_block = next(b for b in ch1_blocks if b["block_type"] == "concept")
        quiz_block = next(b for b in ch1_blocks if b["block_type"] == "checkpoint_quiz")
        fc_block = next(b for b in ch1_blocks if b["block_type"] == "flashcards")

        # 4. Decoupled reader state + CRITICAL manual-only Mistake Book contract
        r_state = client.patch(
            f"/api/v1/notebooks/{nb1_id}/forge/books/{book_id}/reader-state",
            json={
                "last_chapter_id": ch1_id,
                "quiz_answers": {
                    f"{quiz_block['id']}:q-1": {"selected": "A", "correct": False},
                },
                "block_notes": {
                    concept_block["id"]: [
                        {"id": "n1", "text": "隔离级别必考大题！", "created_at": utc_now()}
                    ]
                },
                "revealed_steps": {"ex": 1},
            },
            headers=WRITE,
        )
        assert r_state.status_code == 200, r_state.text

        # MUST NOT auto-add wrong quiz answer to forge_mistakes!
        r_mistakes_before = client.get(f"/api/v1/notebooks/{nb1_id}/forge/mistakes")
        assert r_mistakes_before.status_code == 200
        assert len(r_mistakes_before.json()) == 0

        # Explicit manual "加入错题本" button inserts exactly 1 mistake, idempotently
        r_save_m1 = client.post(
            f"/api/v1/notebooks/{nb1_id}/forge/books/{book_id}/blocks/{quiz_block['id']}/save-mistake",
            json={"question_id": "q-1"},
            headers=WRITE,
        )
        assert r_save_m1.status_code == 200, r_save_m1.text
        assert r_save_m1.json()["saved"] is True
        assert r_save_m1.json()["added"] is True
        r_save_m2 = client.post(
            f"/api/v1/notebooks/{nb1_id}/forge/books/{book_id}/blocks/{quiz_block['id']}/save-mistake",
            json={"question_id": "q-1"},
            headers=WRITE,
        )
        assert r_save_m2.status_code == 200
        assert r_save_m2.json()["added"] is False
        r_mistakes_after = client.get(f"/api/v1/notebooks/{nb1_id}/forge/mistakes")
        assert len(r_mistakes_after.json()) == 1

        # A letter key for a true/false exercise must remain gradeable in the mistake book.
        saved_tf = client.post(
            f"/api/v1/notebooks/{nb1_id}/forge/books/{book_id}/blocks/{quiz_block['id']}/save-mistake",
            json={"question_id": "q-2"}, headers=WRITE,
        )
        assert saved_tf.status_code == 200
        tf = next(m for m in client.get(f"/api/v1/notebooks/{nb1_id}/forge/mistakes").json()
                  if m["question_type"] == "true_false")
        assert tf["answer"] is True

        # Re-open the letter-keyed snapshot used by earlier versions, without migrating it.
        legacy = hashlib.sha256(f"true_false::{tf['stem']}".encode()).hexdigest()[:32]
        with ws.lease() as store, store.transaction(write=True) as conn:
            conn.execute("UPDATE forge_mistakes SET question_fingerprint=?, options_json=?, answer_json=? WHERE id=?",
                         (legacy, json.dumps(["A. 正确", "B. 错误"]), json.dumps("A"), tf["id"]))
        again = client.post(
            f"/api/v1/notebooks/{nb1_id}/forge/books/{book_id}/blocks/{quiz_block['id']}/save-mistake",
            json={"question_id": "q-2"}, headers=WRITE,
        )
        assert again.json()["added"] is False
        saved = client.get(f"/api/v1/notebooks/{nb1_id}/forge/mistakes").json()
        assert len(saved) == 2 and next(m for m in saved if m["id"] == tf["id"])["answer"] is True
        retry = client.post(f"/api/v1/notebooks/{nb1_id}/forge/quizzes",
                            json={"mode": "mistake_retry", "mistake_ids": [tf["id"]]}, headers=WRITE).json()
        grade = client.post(f"/api/v1/notebooks/{nb1_id}/forge/quizzes/{retry['id']}/answer",
                            json={"question_index": 0, "user_answer": True}, headers=WRITE)
        assert grade.json()["is_correct"] is True

        # A regenerated book may reuse a stem with a changed option order and key.
        with ws.lease() as store, store.transaction(write=True) as conn:
            updated = quiz_block["content"]
            item = updated["questions"][0]
            item.update(options=["A. 读已提交", "B. 读未提交", "C. 可串行化", "D. 快照隔离"], answer="A")
            conn.execute("UPDATE forge_book_blocks SET content_json = ? WHERE id = ?",
                         (json.dumps(updated), quiz_block["id"]))
        revised = client.post(
            f"/api/v1/notebooks/{nb1_id}/forge/books/{book_id}/blocks/{quiz_block['id']}/save-mistake",
            json={"question_id": "q-1"}, headers=WRITE,
        )
        assert revised.json()["added"] is True
        assert sorted(m["answer"] for m in client.get(f"/api/v1/notebooks/{nb1_id}/forge/mistakes").json()
                      if m["question_type"] == "single_choice") == ["A", "B"]

        # Explicit manual "加入闪卡盒" inserts 1 FSRS card, idempotently
        r_fc1 = client.post(
            f"/api/v1/notebooks/{nb1_id}/forge/books/{book_id}/blocks/{fc_block['id']}/save-flashcard",
            json={"card_id": "fc-1"},
            headers=WRITE,
        )
        assert r_fc1.status_code == 200, r_fc1.text
        assert r_fc1.json()["added"] is True
        r_fc2 = client.post(
            f"/api/v1/notebooks/{nb1_id}/forge/books/{book_id}/blocks/{fc_block['id']}/save-flashcard",
            json={"card_id": "fc-1"},
            headers=WRITE,
        )
        assert r_fc2.status_code == 200
        assert r_fc2.json()["added"] is False

        # 5. Block-level AI rewrite + manual edit keep decoupled block_notes intact!
        r_rw = client.post(
            f"/api/v1/notebooks/{nb1_id}/forge/books/{book_id}/chapters/{ch1_id}/blocks/{concept_block['id']}/rewrite",
            json={"preset": "simplify"},
            headers=WRITE,
        )
        assert r_rw.status_code == 200, r_rw.text
        rw_blk = next(b for b in r_rw.json()["chapters"][0]["blocks"] if b["id"] == concept_block["id"])
        assert "通俗改写" in rw_blk["title"]
        assert rw_blk["revision"] == 2

        r_ed = client.patch(
            f"/api/v1/notebooks/{nb1_id}/forge/books/{book_id}/chapters/{ch1_id}/blocks/{concept_block['id']}",
            json={
                "title": "ACID 性质（手改定稿）",
                "base_revision": rw_blk["revision"],
                "content": {"markdown": "手动补充：MySQL InnoDB 默认可重复读。", "key_takeaway": "手改要点"},
            },
            headers=WRITE,
        )
        assert r_ed.status_code == 200, r_ed.text
        ed_blk = next(b for b in r_ed.json()["chapters"][0]["blocks"] if b["id"] == concept_block["id"])
        assert ed_blk["revision"] == 3

        detail_after_edit = client.get(f"/api/v1/notebooks/{nb1_id}/forge/books/{book_id}").json()
        assert detail_after_edit["reader_state"]["block_notes"][concept_block["id"]][0]["text"] == "隔离级别必考大题！"

        # 6. Loose-leaf attach & preservation across chapter recompile
        r_ll = client.post(
            f"/api/v1/notebooks/{nb1_id}/forge/books/{book_id}/chapters/{ch1_id}/looseleaf",
            json={
                "asset_kind": "report",
                "asset_id": "demo-report-1",
                "asset_title": "事务并发对比速查表",
                "note": "考前对照这张表背",
            },
            headers=WRITE,
        )
        assert r_ll.status_code == 200, r_ll.text
        ll_blk = next(b for b in r_ll.json()["chapters"][0]["blocks"] if b["block_type"] == "looseleaf_ref")
        ll_block_id = ll_blk["id"]

        # Recompile chapter 1 -> looseleaf block must still be preserved!
        r_re = client.post(
            f"/api/v1/notebooks/{nb1_id}/forge/books/{book_id}/chapters/{ch1_id}/compile",
            json={},
            headers=WRITE,
        )
        assert r_re.status_code == 200, r_re.text
        ch1_after_re = r_re.json()["chapters"][0]
        assert any(b["id"] == ll_block_id and b["block_type"] == "looseleaf_ref" for b in ch1_after_re["blocks"])

        # Compile chapter 2 on-demand
        r_c2 = client.post(
            f"/api/v1/notebooks/{nb1_id}/forge/books/{book_id}/chapters/{ch2_id}/compile",
            json={},
            headers=WRITE,
        )
        assert r_c2.status_code == 200, r_c2.text
        assert r_c2.json()["chapters"][1]["status"] == "ready"
        assert len(r_c2.json()["chapters"][1]["blocks"]) == 5

        # 7. Export Markdown & PDF (full book and single chapter)
        r_md = client.get(f"/api/v1/notebooks/{nb1_id}/forge/books/{book_id}/export?format=md")
        assert r_md.status_code == 200
        assert "数据库事务与并发控制精讲" in r_md.text
        assert "ACID 性质与隔离级别" in r_md.text

        r_md_ch = client.get(
            f"/api/v1/notebooks/{nb1_id}/forge/books/{book_id}/export?format=md&chapter_id={ch1_id}"
        )
        assert r_md_ch.status_code == 200
        # Legacy looseleaf_ref blocks are intentionally omitted from editorial export
        assert "事务并发对比速查表" not in r_md_ch.text
        assert "ACID 性质（手改定稿）" in r_md_ch.text

        r_pdf = client.get(f"/api/v1/notebooks/{nb1_id}/forge/books/{book_id}/export?format=pdf")
        assert r_pdf.status_code == 200
        assert r_pdf.content.startswith(b"%PDF-")
        assert len(r_pdf.content) > 4_000
        assert r_pdf.headers["X-Book-Style"] == "standard"
        endpoint = f"/api/v1/notebooks/{nb1_id}/forge/books/{book_id}/export"
        for invalid in ({"style": "print"}, {"accent": '#123456");#read("file")'}, {"paper": "url(example)"}, {"accent": "#FFF"}):
            assert client.get(endpoint, params={"format": "pdf", **invalid}).status_code == 422
        assert client.get(endpoint, params={"format": "pdf", "chapter_id": "foreign"}).status_code == 404
        themed = client.get(endpoint, params={
            "format": "pdf", "chapter_id": ch1_id, "style": "theme", "preview": "true",
            "accent": "#5e2491", "paper": "#fffbf2",
        })
        assert themed.status_code == 200 and themed.content.startswith(b"%PDF-")
        assert themed.headers["content-type"] == "application/vnd.examnotebook.canvas-stream"
        assert themed.headers["x-book-style"] == "theme"
        assert "content-disposition" not in themed.headers
        assert "no-store" in themed.headers["cache-control"]

        # 8. Publish to course sources, rename, feed, library, cross-course isolation, delete
        r_pub = client.post(
            f"/api/v1/notebooks/{nb1_id}/forge/sources",
            json={"kind": "study_book", "asset_id": book_id, "revision": 1},
            headers=WRITE,
        )
        assert r_pub.status_code == 201, r_pub.text
        assert r_pub.json()["forge_provenance"]["kind"] == "study_book"

        r_ren = client.patch(
            f"/api/v1/notebooks/{nb1_id}/forge/artifacts/study_book/{book_id}/title",
            json={"title": "数据库精讲最终版"},
            headers=WRITE,
        )
        assert r_ren.status_code == 200, r_ren.text
        assert r_ren.json()["title"] == "数据库精讲最终版"

        feed = client.get(f"/api/v1/notebooks/{nb1_id}/forge/feed").json()
        assert any(item["kind"] == "study_book" and item["id"] == book_id for item in feed)

        # Cross-notebook isolation -> 404
        assert client.get(f"/api/v1/notebooks/{nb2_id}/forge/books/{book_id}").status_code == 404
        assert client.delete(f"/api/v1/notebooks/{nb2_id}/forge/books/{book_id}", headers=WRITE).status_code == 404

        # Delete looseleaf block, then delete whole book
        assert (
            client.delete(
                f"/api/v1/notebooks/{nb1_id}/forge/books/{book_id}/chapters/{ch1_id}/blocks/{ll_block_id}",
                headers=WRITE,
            ).status_code
            == 200
        )
        assert (
            client.delete(
                f"/api/v1/notebooks/{nb1_id}/forge/books/{book_id}",
                headers=WRITE,
            ).status_code
            == 200
        )
        assert client.get(f"/api/v1/notebooks/{nb1_id}/forge/books/{book_id}").status_code == 404


@pytest.mark.parametrize("unavailable", ["provider", "deleted", "model", "missing_model", "ambiguous"])
def test_book_unavailable_target_requires_explicit_reselection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, unavailable: str,
) -> None:
    monkeypatch.setenv("EXAMNOTEBOOK_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("EXAMNOTEBOOK_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("EXAMNOTEBOOK_DISABLE_EMBEDDINGS", "1")
    calls = []

    async def record(target: ForgeRuntimeTarget, *, user_prompt: str, **kwargs: Any) -> ForgeLLMResult:
        calls.append((target.cfg.id, target.model_id, "fixture-private" in user_prompt))
        return ForgeLLMResult(
            text='{"items":[{"index":1,"goal":"fixture goal"}]}', generation_mode="llm",
            provider_name=target.cfg.name, model=target.model_id,
        )

    monkeypatch.setattr(llm_bridge, "call_forge_llm_with_runtime", record)
    with TestClient(app, base_url="http://127.0.0.1:8146") as client:
        nb_id = client.post("/api/v1/notebooks", json={"title": "fixture"}, headers=WRITE).json()["id"]
        ws = WorkspaceManager()
        _configure_mock_provider(ws)
        book_id = str(uuid.uuid4())
        sid = _seed_source(ws, nb_id, "fixture.md", "Indexed evidence for target selection")
        with ws.lease() as store, store.transaction(write=True) as conn:
            default = llm_bridge.resolve_forge_provider_runtime(conn)
            saved = create_provider(conn, ProviderCreatePayload(
                name="Previous provider", preset_id="openai", protocol="openai_compat",
                base_url="https://previous.test/v1", api_key="fixture", enabled=unavailable != "provider",
                models=[ProviderModelEntry(id="mock-book-llm", display_name="Same model", enabled=unavailable != "model"),
                        ProviderModelEntry(id="other", display_name="Other", enabled=True)],
            ))
            config = {"provider_kind": "hub", "provider_id": saved.id, "model": "mock-book-llm"}
            if unavailable == "deleted":
                config["provider_id"] = str(uuid.uuid4())
            elif unavailable == "missing_model":
                config["model"] = "removed"
            elif unavailable == "ambiguous":
                config = {"model": "mock-book-llm"}
            conn.execute(
                "INSERT INTO forge_books (id,notebook_id,title,config_json,source_ids_json,created_at,updated_at) "
                "VALUES (?,?,?,?,?,?,?)",
                (book_id, nb_id, "fixture", json.dumps(config), json.dumps([sid]), utc_now(), utc_now()),
            )
            # This fixture isolates model reselection with an already approved source.
            conn.execute("UPDATE forge_books SET meta_json=? WHERE id=?",
                         (json.dumps({"source_versions": {sid: 1}}), book_id))
        path = f"/api/v1/notebooks/{nb_id}/forge/books/{book_id}/outline/suggest-chapters"
        payload = {"chapters": [{"index": 1, "title": "fixture-private"}]}
        blocked = client.post(path, json=payload, headers=WRITE)
        assert not calls, (calls, default.cfg.id)
        assert blocked.status_code in (422, 503), blocked.text
        assert "模型" in blocked.text
        selected = {"provider_kind": "hub", "provider_id": default.cfg.id, "model": default.model_id,
                    "recipient_revision": default.cfg.recipient_revision}
        allowed = client.post(path, json={**payload, **selected}, headers=WRITE)
        assert allowed.status_code == 200, allowed.text
        assert calls == [(default.cfg.id, "mock-book-llm", True)]
        with ws.lease() as store, store.transaction(write=True) as conn:
            conn.execute("UPDATE forge_books SET config_json = '{}' WHERE id = ?", (book_id,))
        assert client.post(path, json=payload, headers=WRITE).status_code == 200
        assert calls == [(default.cfg.id, "mock-book-llm", True)] * 2


def test_deleted_source_pauses_next_chapter_and_protects_reopened_draft(tmp_path, monkeypatch):
    monkeypatch.setenv("EXAMNOTEBOOK_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("EXAMNOTEBOOK_CONFIG_DIR", str(tmp_path / "config"))
    prompts = []

    async def generate(target, *, schema_name, user_prompt, **kwargs):
        prompts.append(user_prompt)
        if schema_name == "forge_book_outline":
            payload = {"title": "隔离教材", "chapters": [{"title": "第一章"}, {"title": "第二章"}]}
        else:
            # Simulate removing the selected original while the first response is in flight.
            with ws.lease() as store, store.transaction(write=True) as conn:
                conn.execute("DELETE FROM sources WHERE id = ?", (sid,))
            _seed_source(ws, nb_id, "数据库讲义.md", "REPLACEMENT")
            payload = _mock_chapter_payload("第一章")
        return ForgeLLMResult(text=json.dumps(payload), generation_mode="llm",
                              provider_name="Synthetic", model=target.model_id)

    monkeypatch.setattr(llm_bridge, "call_forge_llm_with_runtime", generate)
    with TestClient(app, base_url="http://127.0.0.1:8146") as client:
        ws = app.state.workspace
        assert Path(ws.settings()["path"]).resolve().is_relative_to(tmp_path.resolve())
        nb_id = client.post("/api/v1/notebooks", json={"title": "课程"}, headers=WRITE).json()["id"]
        _configure_mock_provider(ws)
        sid = _seed_source(ws, nb_id, "数据库讲义.md", "ORIGINAL")
        base = f"/api/v1/notebooks/{nb_id}/forge/books"
        outline = client.post(f"{base}/outline", json={"source_ids": [sid]}, headers=WRITE)
        assert outline.status_code == 200, outline.text
        path = f"{base}/{outline.json()['id']}"
        result = client.post(f"{path}/compile-all", json={}, headers=WRITE)
        assert result.status_code == 400, result.text
        assert "0/1" in result.text
        saved = client.get(path).json()
        assert saved["status"] == "paused_error" and saved["chapters"][1]["status"] == "pending"
        first = saved["chapters"][0]
        assert first["status"] == "ready" and first["blocks"]

    with TestClient(app, base_url="http://127.0.0.1:8146") as client:
        assert Path(app.state.workspace.settings()["path"]).resolve().is_relative_to(tmp_path.resolve())
        chapter = f"{path}/chapters/{first['id']}"
        assert client.post(f"{chapter}/compile", json={}, headers=WRITE).status_code == 200
        assert client.post(f"{chapter}/compile", json={"force": True}, headers=WRITE).status_code == 400
        rewrite = f"{chapter}/blocks/{first['blocks'][1]['id']}/rewrite"
        assert client.post(rewrite, json={}, headers=WRITE).status_code == 400
        assert client.get(path).json()["chapters"][0]["blocks"] == first["blocks"]
        assert len(prompts) == 2 and all("ORIGINAL" in prompt for prompt in prompts)
@pytest.mark.parametrize("case", ["stale", "legacy", "widget", "title"])
def test_manuscript_manual_patch_conflicts_and_widgets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str,
) -> None:
    monkeypatch.setenv("EXAMNOTEBOOK_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("EXAMNOTEBOOK_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("EXAMNOTEBOOK_DISABLE_EMBEDDINGS", "1")

    async def fake_llm(target, *, schema_name, **kwargs):
        if schema_name == "forge_book_outline":
            payload = {"title": "事务", "chapters": [
                {"title": t, "goal": "掌握事务", "estimated_minutes": 10} for t in ("事务", "并发", "恢复")
            ]}
        else:
            assert schema_name == "forge_book_chapter_compile"
            payload = _mock_chapter_payload("并发")
            payload["blocks"][1]["widget_placeholders"] = [
                {"widget_id": "demo", "title": "并发实验", "goal": "观察事务顺序"}
            ]
        return ForgeLLMResult(text=json.dumps(payload), generation_mode="llm", provider_name="Mock", model=target.model_id)

    async def fake_widget(*args, **kwargs):
        return "<div>并发实验</div>", "mock"

    monkeypatch.setattr(llm_bridge, "call_forge_llm_with_runtime", fake_llm)
    monkeypatch.setattr(book_service, "_generate_sanitized_widget_html", fake_widget)
    with TestClient(app, base_url="http://127.0.0.1:8146") as client:
        ws = app.state.workspace
        assert Path(ws.settings()["path"]).resolve().is_relative_to(tmp_path.resolve())
        nb = client.post("/api/v1/notebooks", json={"title": "事务"}, headers=WRITE).json()["id"]
        _configure_mock_provider(ws)
        sid = _seed_source(ws, nb, "事务.md", "# 事务\n合成并发实验。")
        books = f"/api/v1/notebooks/{nb}/forge/books"
        bid = client.post(f"{books}/outline", json={"source_ids": [sid]}, headers=WRITE).json()["id"]
        chapter = client.post(f"{books}/{bid}/confirm", json={}, headers=WRITE).json()["chapters"][0]
        block = chapter["blocks"][1]
        path = f"{books}/{bid}/chapters/{chapter['id']}/blocks/{block['id']}"

        def edit(base, text):
            return {"title": base["title"], "content": {"markdown": text}, "base_revision": base["revision"],
                    "base_title": base["title"], "base_markdown": base["content"]["markdown"]}

        # A legacy page can still make the initial edit. It cannot replay an old
        # full block over a newer revision without identifying its starting point.
        first = {"content": {"markdown": "手稿一"}} if case != "title" else {"title": "新标题", "content": {}}
        saved = client.patch(path, json=first, headers=WRITE)
        assert saved.status_code == 200
        latest = saved.json()["chapters"][0]["blocks"][1]
        if case == "widget":
            ready = client.post(f"{path}/widgets/demo/generate", json={}, headers=WRITE)
            assert ready.status_code == 200, ready.text
            widget = ready.json()["chapters"][0]["blocks"][1]["content"]["widgets"][0]
            assert widget["status"] == "ready" and widget["html"]
            patch = edit(latest, "手稿二")
            patch["content"]["widgets"] = latest["content"]["widgets"]
            updated = client.patch(path, json=patch, headers=WRITE)
            assert updated.status_code == 200, updated.text
            latest = updated.json()["chapters"][0]["blocks"][1]
            assert latest["content"]["widgets"] == [widget]
            assert latest["content"]["markdown"] == "手稿二"
        else:
            stale = {"content": block["content"]} if case == "legacy" else edit(block, "旧窗口输入")
            rejected = client.patch(path, json=stale, headers=WRITE)
            assert rejected.status_code == 409
            assert client.get(f"{books}/{bid}").json()["chapters"][0]["blocks"][1] == latest
        with ws.lease() as store, store.transaction(write=False) as conn:
            meta = json.loads(conn.execute("SELECT meta_json FROM forge_books WHERE id = ?", (bid,)).fetchone()[0])
        snap = meta["chapter_style_variants"][chapter["id"]]["follow_personalization"]["blocks"][1]
        assert snap["content"] == latest["content"] and snap["revision"] == latest["revision"]
        again = client.patch(path, json=edit(latest, "连续保存"), headers=WRITE)
        assert again.status_code == 200
        assert again.json()["chapters"][0]["blocks"][1]["revision"] == latest["revision"] + 1


@pytest.mark.parametrize("action", [
    "compile", "rewrite", "job", "batch", "other_style", "cancel", "failure", "failure_after_save",
])
def test_manuscript_saved_around_generation(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, action: str) -> None:
    import asyncio
    import time

    monkeypatch.setenv("EXAMNOTEBOOK_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("EXAMNOTEBOOK_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("EXAMNOTEBOOK_DISABLE_EMBEDDINGS", "1")
    calls = []

    def save_manuscript():
        for revision, text in enumerate(("手稿一", "手稿二"), start=block["revision"]):
            with ws.lease() as store, store.transaction(write=True) as conn:
                book_service.update_book_block_manual(
                    conn, nb, bid, cid, block["id"],
                    book_service.BookBlockManualUpdateRequest(
                        title=text, content={"markdown": text}, base_revision=revision,
                    ),
                )

    async def fake_llm(target, *, schema_name, **kwargs):
        if schema_name == "forge_book_outline":
            payload = {"title": "事务", "chapters": [
                {"title": title, "goal": "理解事务", "estimated_minutes": 10}
                for title in ("事务", "并发", "恢复")
            ]}
        else:
            calls.append(schema_name)
            payload = _mock_chapter_payload("新稿")
            if schema_name == "forge_book_block_rewrite":
                payload = payload["blocks"][1]
            if len(calls) == 2:
                if action != "failure_after_save":
                    save_manuscript()
                if action == "cancel":
                    raise asyncio.CancelledError
                if action in ("failure", "failure_after_save"):
                    raise book_service.WorkspaceError(502, "test_upstream_error", "模拟重编失败")
        return ForgeLLMResult(text=json.dumps(payload), generation_mode="llm", provider_name="Mock", model=target.model_id)

    monkeypatch.setattr(llm_bridge, "call_forge_llm_with_runtime", fake_llm)
    with TestClient(app, base_url="http://127.0.0.1:8146") as client:
        ws = app.state.workspace
        assert Path(ws.settings()["path"]).resolve().is_relative_to(tmp_path.resolve())
        nb = client.post("/api/v1/notebooks", json={"title": "事务"}, headers=WRITE).json()["id"]
        _configure_mock_provider(ws)
        sid = _seed_source(ws, nb, "数据库讲义.md", "# 事务\n合成教材。")
        base = f"/api/v1/notebooks/{nb}/forge"
        bid = client.post(f"{base}/books/outline", json={"source_ids": [sid]}, headers=WRITE).json()["id"]
        path = f"{base}/books/{bid}"
        first = client.post(f"{path}/confirm", json={}, headers=WRITE).json()["chapters"][0]
        cid, block = first["id"], first["blocks"][1]
        chapter_path = f"{path}/chapters/{cid}"
        if action == "failure_after_save":
            save_manuscript()
        if action in ("job", "batch", "cancel"):
            job = (
                {"kind": "study_book_compile_all", "payload": {"book_id": bid, "chapter_ids": [cid], "force_compiled": True}}
                if action == "batch" else
                {"kind": "study_book_compile_chapter", "payload": {"book_id": bid, "chapter_id": cid, "force": True}}
            )
            jid = client.post(f"{base}/jobs", json=job, headers=WRITE).json()["id"]
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                row = client.get(f"{base}/jobs").json()[0]
                if row["state"] in ("failed", "cancelled", "completed"):
                    break
                time.sleep(0.02)
            assert row["state"] == ("cancelled" if action == "cancel" else "failed"), row
            if action != "cancel":
                assert "已保留" in row["error_message"]
            retry = client.post(f"{base}/jobs/{jid}/retry", headers=WRITE)
            assert retry.status_code == 409, retry.text
        elif action == "rewrite":
            res = client.post(f"{chapter_path}/blocks/{block['id']}/rewrite", json={}, headers=WRITE)
            assert res.status_code == 409, res.text
        else:
            req = {"force": True}
            if action == "other_style":
                req["writing_style"] = "beginner_vivid"
            res = client.post(f"{chapter_path}/compile", json=req, headers=WRITE)
            expected = {"other_style": 200, "failure": 502, "failure_after_save": 502}
            assert res.status_code == expected.get(action, 409), res.text

        assert len(calls) == 2
        after = client.get(path).json()["chapters"][0]
        assert after["status"] == "ready"
        with ws.lease() as store, store.transaction(write=False) as conn:
            meta = json.loads(conn.execute("SELECT meta_json FROM forge_books WHERE id = ?", (bid,)).fetchone()[0])
        saved = meta["chapter_style_variants"][cid]["follow_personalization"]["blocks"][1]
        assert (saved["id"], saved["revision"], saved["content"]["markdown"]) == (block["id"], 3, "手稿二")
        if action != "other_style":
            assert after["revision"] == first["revision"]
            assert after["blocks"][1]["id"] == block["id"]
            assert after["blocks"][1]["content"]["markdown"] == "手稿二"

    if action in ("failure", "failure_after_save"):
        with TestClient(app, base_url="http://127.0.0.1:8146") as reopened:
            assert Path(app.state.workspace.settings()["path"]).resolve().is_relative_to(tmp_path.resolve())
            result = reopened.post(f"{path}/compile-all", json={}, headers=WRITE)
            assert result.status_code == 200, result.text
            chapters = result.json()["chapters"]
            assert [ch["status"] for ch in chapters] == ["ready"] * 3
            assert chapters[0]["blocks"] == after["blocks"]
            assert len(calls) == 4  # Only the two pending chapters were compiled after reopening.


def test_book_job_reports_partial_failure_and_retries_only_failed_chapters(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import time

    monkeypatch.setenv("EXAMNOTEBOOK_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("EXAMNOTEBOOK_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("EXAMNOTEBOOK_DISABLE_EMBEDDINGS", "1")
    chapters = ["关系模型", "规范化", "事务与恢复"]
    calls = []

    async def fake_llm(target, *, schema_name, user_prompt, **_kwargs):
        if schema_name == "forge_book_outline":
            payload = {
                "title": "隔离教材",
                "chapters": [
                    {"title": name, "goal": f"掌握{name}", "estimated_minutes": 10}
                    for name in chapters
                ],
            }
        else:
            assert schema_name == "forge_book_chapter_compile"
            calls.append((target.model_id, user_prompt))
            if len(calls) == 1:
                raise RuntimeError("Synthetic chapter failure")
            payload = _mock_chapter_payload(f"合成返回第 {len(calls)} 次")
        return ForgeLLMResult(
            text=json.dumps(payload, ensure_ascii=False),
            generation_mode="llm",
            provider_name="Synthetic",
            model=target.model_id,
        )

    monkeypatch.setattr(llm_bridge, "call_forge_llm_with_runtime", fake_llm)
    with TestClient(app, base_url="http://127.0.0.1:8146") as client:
        nb_id = client.post("/api/v1/notebooks", json={"title": "隔离课程"}, headers=WRITE).json()["id"]
        ws = app.state.workspace
        _configure_mock_provider(ws)
        sid = _seed_source(ws, nb_id, "数据库讲义.md", "# 数据库讲义\n合成材料用于验证编排失败。")
        base = f"/api/v1/notebooks/{nb_id}/forge"
        outline = client.post(f"{base}/books/outline", json={"source_ids": [sid]}, headers=WRITE)
        assert outline.status_code == 200, outline.text
        book = outline.json()
        book_path = f"{base}/books/{book['id']}"

        def finished(job_id):
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                result = client.get(f"{base}/jobs")
                row = next(j for j in result.json() if j["id"] == job_id)
                if row["state"] in ("completed", "failed", "cancelled"):
                    return row
                time.sleep(0.02)
            pytest.fail(f"作业未到达终态: {row}")

        started = client.post(
            f"{base}/jobs",
            json={
                "kind": "study_book_compile_all",
                "payload": {
                    "book_id": book["id"],
                    "chapter_ids": [c["id"] for c in book["chapters"][:2]],
                    "confirm_outline": True,
                    "force_compiled": True,
                },
            },
            headers=WRITE,
        )
        assert started.status_code == 200, started.text
        first = finished(started.json()["id"])
        assert first["state"] == "failed", first
        assert first["result_id"] == book["id"]
        assert first["result_count"] == 1
        assert "1 章编排失败" in first["error_message"]

        partial = client.get(book_path).json()
        assert [c["status"] for c in partial["chapters"]] == ["failed", "ready", "pending"]
        kept = partial["chapters"][1]["blocks"]
        assert kept
        retry = client.post(f"{base}/jobs/{first['id']}/retry", headers=WRITE)
        assert retry.status_code == 200, retry.text
        assert finished(retry.json()["id"])["state"] == "completed"
        recovered = client.get(book_path).json()
        assert [c["status"] for c in recovered["chapters"]] == ["ready", "ready", "pending"]
        assert recovered["chapters"][1]["blocks"] == kept
        assert len(calls) == 3
        assert all(model == "mock-book-llm" for model, _ in calls)


def test_v2_6b_compile_all_circuit_breaker_pauses_after_two_consecutive_failures(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("EXAMNOTEBOOK_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("EXAMNOTEBOOK_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("EXAMNOTEBOOK_DISABLE_EMBEDDINGS", "1")

    call_idx = 0

    async def flaky_llm(
        target: ForgeRuntimeTarget,
        *,
        system_instructions: str,
        user_prompt: str,
        schema_name: str = "forge_output",
        **kwargs: Any,
    ) -> ForgeLLMResult:
        nonlocal call_idx
        if schema_name == "forge_book_outline":
            return ForgeLLMResult(
                text=json.dumps(
                    {
                        "title": "熔断测试教材",
                        "subtitle": "验证连续失败 2 次自动暂停",
                        "chapters": [
                            {"title": "第1章 正常章节", "goal": "成功", "estimated_minutes": 10, "key_concepts": ["A"]},
                            {"title": "第2章 失败章节A", "goal": "触发第1次失败", "estimated_minutes": 10, "key_concepts": ["B"]},
                            {"title": "第3章 失败章节B", "goal": "触发第2次失败并熔断", "estimated_minutes": 10, "key_concepts": ["C"]},
                            {"title": "第4章 不应被调用", "goal": "保持 pending", "estimated_minutes": 10, "key_concepts": ["D"]},
                        ],
                    },
                    ensure_ascii=False,
                ),
                generation_mode="llm",
                provider_name="Mock",
                model=target.model_id,
            )
        if schema_name == "forge_book_chapter_compile":
            call_idx += 1
            if call_idx == 1:
                return ForgeLLMResult(
                    text=json.dumps(_mock_chapter_payload("第1章"), ensure_ascii=False),
                    generation_mode="llm",
                    provider_name="Mock",
                    model=target.model_id,
                )
            raise RuntimeError("Simulated upstream timeout")
        raise AssertionError(schema_name)

    monkeypatch.setattr(llm_bridge, "call_forge_llm_with_runtime", flaky_llm)

    with TestClient(app, base_url="http://127.0.0.1:8146") as client:
        nb_id = client.post(
            "/api/v1/notebooks",
            json={"title": "熔断测试课程", "description": ""},
            headers=WRITE,
        ).json()["id"]
        ws = WorkspaceManager()
        _configure_mock_provider(ws)
        sid = _seed_source(ws, nb_id, "notes.md", "# 测试材料\n用于测试按章编排与熔断。")

        book = client.post(
            f"/api/v1/notebooks/{nb_id}/forge/books/outline",
            json={"source_ids": [sid], "depth_preset": "exam_sprint"},
            headers=WRITE,
        ).json()
        book_id = book["id"]

        # Confirm compiles chapter 1 (call_idx = 1)
        conf = client.post(
            f"/api/v1/notebooks/{nb_id}/forge/books/{book_id}/confirm",
            json={},
            headers=WRITE,
        ).json()
        assert conf["chapters"][0]["status"] == "ready"

        # Now run compile_all_remaining_chapters -> fails ch2, fails ch3 -> circuit breaker pauses before ch4!
        import asyncio
        with ws.lease() as store:
            res = asyncio.run(
                book_service.compile_all_remaining_chapters(
                    store, nb_id, book_id, book_service.BookCompileAllRequest()
                )
            )
        assert res.status == "paused_error"
        assert res.chapters[0].status == "ready"
        assert res.chapters[1].status == "failed"
        assert res.chapters[2].status == "failed"
        assert res.chapters[3].status == "pending"  # Never attempted after breaker tripped!
        assert call_idx == 3


def test_v2_6b_json_schemas_satisfy_strict_structured_output_rules() -> None:
    """Every object node must set additionalProperties=False and require all properties for OpenRouter/OpenAI/Gemini."""

    def _assert_strict(node: Any, path: str = "$") -> None:
        if not isinstance(node, dict):
            return
        if node.get("type") == "object":
            props = node.get("properties") or {}
            req = node.get("required") or []
            assert node.get("additionalProperties") is False, f"{path} missing additionalProperties=False"
            assert set(req) == set(props.keys()), f"{path} required mismatch: {set(props.keys()) - set(req)}"
            for k, v in props.items():
                _assert_strict(v, f"{path}.{k}")
        if node.get("type") == "array" and "items" in node:
            _assert_strict(node["items"], f"{path}[]")

    for name, schema in (
        ("outline", book_service._OUTLINE_JSON_SCHEMA),
        ("chapter_blocks", book_service._CHAPTER_BLOCKS_JSON_SCHEMA),
        ("block_rewrite", book_service._SINGLE_BLOCK_REWRITE_SCHEMA),
    ):
        _assert_strict(schema, name)


def test_v2_6b_writing_styles_config_patch_companion_qa_and_export_sanitization(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify writing style personalization, zero-cost config patch, non-leaving companion Q&A persistence, and export sanitization."""
    monkeypatch.setenv("EXAMNOTEBOOK_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("EXAMNOTEBOOK_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("EXAMNOTEBOOK_DISABLE_EMBEDDINGS", "1")

    seen_prompts: list[tuple[str, str]] = []

    async def fake_llm(
        target: ForgeRuntimeTarget,
        *,
        system_instructions: str,
        user_prompt: str,
        schema_name: str = "forge_output",
        **kwargs: Any,
    ) -> ForgeLLMResult:
        seen_prompts.append((schema_name, system_instructions))
        if schema_name == "forge_book_outline":
            return ForgeLLMResult(
                text=json.dumps(
                    {
                        "title": "数据库精讲新书",
                        "subtitle": "纸质书体验测试",
                        "chapters": [
                            {"title": "ACID 与隔离级别", "goal": "吃透并发异常", "priority_flag": "focus", "estimated_minutes": 10, "key_concepts": ["ACID", "脏读"]},
                            {"title": "B+ 树索引", "goal": "理解回表与覆盖索引", "priority_flag": "normal", "estimated_minutes": 12, "key_concepts": ["B+树"]},
                        ],
                    },
                    ensure_ascii=False,
                ),
                generation_mode="llm",
                provider_name="Mock",
                model=target.model_id,
            )
        if schema_name == "forge_book_chapter_compile":
            payload = _mock_chapter_payload("ACID 与隔离级别")
            payload["blocks"][1]["markdown"] = (
                "核心结论：==脏读是读到未提交草稿==，代码中 `a == b` 和公式 $x == y$ 不应被误转。\n\n"
                "```python\nassert x == 1\n```\n\n"
                "```widget\n<div>interactive widget demo</div>\n```"
            )
            return ForgeLLMResult(
                text=json.dumps(payload, ensure_ascii=False),
                generation_mode="llm",
                provider_name="Mock",
                model=target.model_id,
            )
        # Companion Q&A (no schema_name override -> default forge_output)
        return ForgeLLMResult(
            text="脏读就像偷看了别人还没点保存的工资草稿，对方一回滚你的决策就全错啦。",
            generation_mode="llm",
            provider_name="Mock",
            model=target.model_id,
        )

    monkeypatch.setattr(llm_bridge, "call_forge_llm_with_runtime", fake_llm)

    with TestClient(app, base_url="http://127.0.0.1:8146") as client:
        nb_id = client.post(
            "/api/v1/notebooks",
            json={"title": "数据库精讲课", "description": ""},
            headers=WRITE,
        ).json()["id"]
        ws = WorkspaceManager()
        _configure_mock_provider(ws)
        sid = _seed_source(ws, nb_id, "tx.md", "# 事务\n脏读、不可重复读与幻读。")

        # 1. Create outline with beginner_vivid writing style + custom_style_note
        r_out = client.post(
            f"/api/v1/notebooks/{nb_id}/forge/books/outline",
            json={
                "source_ids": [sid],
                "depth_preset": "standard",
                "writing_style": "beginner_vivid",
                "custom_style_note": "每个术语都要配一句生活口诀",
            },
            headers=WRITE,
        )
        assert r_out.status_code == 200, r_out.text
        book = r_out.json()
        book_id = book["id"]
        ch1_id = book["chapters"][0]["id"]
        assert book["config"]["writing_style"] == "beginner_vivid"
        assert book["config"]["custom_style_note"] == "每个术语都要配一句生活口诀"
        assert book["meta"]["editorial_version"] == 2

        # 2. Confirm compiles Ch1 -> system prompt includes 费曼通俗 + custom_style_note
        r_conf = client.post(
            f"/api/v1/notebooks/{nb_id}/forge/books/{book_id}/confirm",
            json={},
            headers=WRITE,
        )
        assert r_conf.status_code == 200, r_conf.text
        conf_book = r_conf.json()
        assert conf_book["meta"]["chapter_styles"][ch1_id] == "beginner_vivid"
        assert "chapter_style_variants" not in conf_book["meta"]
        avail_ch1 = [v["style"] for v in conf_book["meta"]["chapter_available_styles"][ch1_id]]
        assert avail_ch1 == ["beginner_vivid"]
        compile_sys = [s for name, s in seen_prompts if name == "forge_book_chapter_compile"][-1]
        assert "费曼通俗" in compile_sys
        assert "每个术语都要配一句生活口诀" in compile_sys

        # Record original beginner_vivid concept block ID and apply a manual edit
        vivid_concept_blk = next(
            b for b in conf_book["chapters"][0]["blocks"] if b["block_type"] == "concept"
        )
        vivid_blk_id = vivid_concept_blk["id"]
        r_edit = client.patch(
            f"/api/v1/notebooks/{nb_id}/forge/books/{book_id}/chapters/{ch1_id}/blocks/{vivid_blk_id}",
            json={"title": "费曼通俗版 · 事务隔离", "content": vivid_concept_blk["content"]},
            headers=WRITE,
        )
        assert r_edit.status_code == 200, r_edit.text

        # 3. Compile Ch1 in a SECOND style (exam_master) -> preserves beginner_vivid snapshot!
        r_exam = client.post(
            f"/api/v1/notebooks/{nb_id}/forge/books/{book_id}/chapters/{ch1_id}/compile",
            json={"force": True, "writing_style": "exam_master"},
            headers=WRITE,
        )
        assert r_exam.status_code == 200, r_exam.text
        exam_book = r_exam.json()
        assert exam_book["meta"]["chapter_styles"][ch1_id] == "exam_master"
        assert "chapter_style_variants" not in exam_book["meta"]
        avail_after_exam = {v["style"] for v in exam_book["meta"]["chapter_available_styles"][ch1_id]}
        assert avail_after_exam == {"beginner_vivid", "exam_master"}
        exam_compile_sys = [s for name, s in seen_prompts if name == "forge_book_chapter_compile"][-1]
        assert "做题大师" in exam_compile_sys
        exam_concept_blk = next(
            b for b in exam_book["chapters"][0]["blocks"] if b["block_type"] == "concept"
        )
        assert exam_concept_blk["id"] != vivid_blk_id

        # 3b. Instant zero-LLM switch back to beginner_vivid restores exact block ID & manual edit!
        llm_count_before_switch = len(seen_prompts)
        r_sw1 = client.post(
            f"/api/v1/notebooks/{nb_id}/forge/books/{book_id}/chapters/{ch1_id}/style-version",
            json={"writing_style": "beginner_vivid"},
            headers=WRITE,
        )
        assert r_sw1.status_code == 200, r_sw1.text
        assert len(seen_prompts) == llm_count_before_switch
        sw1_book = r_sw1.json()
        assert sw1_book["meta"]["chapter_styles"][ch1_id] == "beginner_vivid"
        restored_vivid = next(
            b for b in sw1_book["chapters"][0]["blocks"] if b["block_type"] == "concept"
        )
        assert restored_vivid["id"] == vivid_blk_id
        assert restored_vivid["title"] == "费曼通俗版 · 事务隔离"

        # 3c. Trying to switch to an ungenerated style returns 404 (forces explicit AI generation)
        r_sw_missing = client.post(
            f"/api/v1/notebooks/{nb_id}/forge/books/{book_id}/chapters/{ch1_id}/style-version",
            json={"writing_style": "evolution_story"},
            headers=WRITE,
        )
        assert r_sw_missing.status_code == 404
        assert r_sw_missing.json()["detail"]["code"] == "forge_style_variant_not_found"

        # 3d. PATCH /config updates future-chapter default style & custom note without calling LLM
        before_llm_count = len(seen_prompts)
        r_cfg = client.patch(
            f"/api/v1/notebooks/{nb_id}/forge/books/{book_id}/config",
            json={"writing_style": "dense_handout", "custom_style_note": "突出易混对比表"},
            headers=WRITE,
        )
        assert r_cfg.status_code == 200, r_cfg.text
        assert r_cfg.json()["config"]["writing_style"] == "dense_handout"
        assert r_cfg.json()["config"]["custom_style_note"] == "突出易混对比表"
        assert len(seen_prompts) == before_llm_count

        # 4. Companion Q&A -> silently creates non-primary conversation & persists messages
        r_ask1 = client.post(
            f"/api/v1/notebooks/{nb_id}/forge/books/{book_id}/chapters/{ch1_id}/ask",
            json={
                "selected_text": "脏读是读到未提交草稿",
                "question": "举个生活例子解释脏读",
                "section_title": "ACID 性质与隔离级别",
            },
            headers=WRITE,
        )
        assert r_ask1.status_code == 200, r_ask1.text
        ask1 = r_ask1.json()
        conv_id = ask1["companion_conversation_id"]
        assert conv_id
        assert "伴读" in ask1["companion_conversation_title"]
        assert "工资草稿" in ask1["answer_markdown"]

        # Second turn reuses the EXACT same companion conversation!
        r_ask2 = client.post(
            f"/api/v1/notebooks/{nb_id}/forge/books/{book_id}/chapters/{ch1_id}/ask",
            json={
                "selected_text": "脏读是读到未提交草稿",
                "question": "那怎么避免呢？",
                "round_history": [
                    {"role": "user", "text": "举个生活例子解释脏读"},
                    {"role": "assistant", "text": ask1["answer_markdown"]},
                ],
            },
            headers=WRITE,
        )
        assert r_ask2.status_code == 200, r_ask2.text
        assert r_ask2.json()["companion_conversation_id"] == conv_id

        # Verify persisted messages in conversations API (4 messages = 2 rounds, is_primary = False)
        convs = client.get(f"/api/v1/notebooks/{nb_id}/conversations").json()
        comp_conv = next(c for c in convs if c["id"] == conv_id)
        assert not comp_conv.get("is_primary")
        msgs_resp = client.get(f"/api/v1/notebooks/{nb_id}/conversations/{conv_id}/messages").json()
        msgs = msgs_resp["messages"] if isinstance(msgs_resp, dict) and "messages" in msgs_resp else msgs_resp
        assert len(msgs) == 4

        # 5. Export sanitization: ==highlight== -> **highlight**, code/math == preserved, widget fence replaced
        r_md = client.get(f"/api/v1/notebooks/{nb_id}/forge/books/{book_id}/export?format=md")
        assert r_md.status_code == 200
        assert "**脏读是读到未提交草稿**" in r_md.text
        assert "`a == b`" in r_md.text
        assert "$x == y$" in r_md.text
        assert "assert x == 1" in r_md.text
        assert "<div>interactive widget demo</div>" not in r_md.text
        assert "交互演示组件" in r_md.text

        # 6. Chapter doubt marking & clearing via reader-state (never leaks into quiz_answers) + companion_ask_counts
        r_doubt = client.patch(
            f"/api/v1/notebooks/{nb_id}/forge/books/{book_id}/reader-state",
            json={"chapter_doubts": {ch1_id: "BCNF 无损分解还没完全吃透"}},
            headers=WRITE,
        )
        assert r_doubt.status_code == 200, r_doubt.text
        rs_doubt = r_doubt.json()
        assert rs_doubt["chapter_doubts"][ch1_id] == "BCNF 无损分解还没完全吃透"
        assert "__chapter_doubts__" not in rs_doubt["quiz_answers"]

        r_detail = client.get(f"/api/v1/notebooks/{nb_id}/forge/books/{book_id}")
        assert r_detail.status_code == 200
        assert r_detail.json()["meta"]["companion_ask_counts"][ch1_id] == 2

        r_clear = client.patch(
            f"/api/v1/notebooks/{nb_id}/forge/books/{book_id}/reader-state",
            json={"chapter_doubts": {ch1_id: None}},
            headers=WRITE,
        )
        assert r_clear.status_code == 200
        assert ch1_id not in r_clear.json()["chapter_doubts"]

        # 7. Unbounded depth prompt + >6 autonomous flashcards preserved by normalizer
        assert "1600–2500" not in compile_sys
        assert "自主决定" in compile_sys
        from backend.workspace.forge.book_service import _normalize_raw_block

        many_cards_norm = _normalize_raw_block(
            {
                "block_type": "flashcards",
                "title": "自主数量记忆卡",
                "cards": [
                    {"card_type": "qa", "front": f"问题 {i}", "back": f"答案 {i}", "hint": ""}
                    for i in range(1, 11)
                ],
            }
        )
        assert many_cards_norm is not None
        assert len(many_cards_norm[2]["cards"]) == 10

        # 8. Chapter cap raised to 20 (supports 17-chapter textbooks; rejects 21)
        from backend.workspace.forge.book_service import BookOutlineCreateRequest, BookOutlineUpdateRequest

        assert BookOutlineCreateRequest(chapter_count_hint=17).chapter_count_hint == 17
        assert BookOutlineCreateRequest(chapter_count_hint=20).chapter_count_hint == 20
        r_bad_cap = client.post(
            f"/api/v1/notebooks/{nb_id}/forge/books/outline",
            json={"source_ids": [sid], "chapter_count_hint": 21},
            headers=WRITE,
        )
        assert r_bad_cap.status_code == 422
        assert len(
            BookOutlineUpdateRequest(
                chapters=[{"title": f"第 {i} 章"} for i in range(1, 21)]
            ).chapters
        ) == 20


def test_v2_6b3_jobs_model_effort_inheritance_selective_chapters_ai_goals_and_cancel_recovery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify:
    1) study_book_outline / study_book_compile_all / study_book_compile_chapter all run through ForgeJobManager
       with valid book_id (fixing 404 '未找到对应的交互式精讲教材') and inherit book's exact model + reasoning_effort.
    2) Selective chapter compilation (e.g. Ch.1-2 out of 4) leaves placeholder Ch.3-4 pending.
    3) AI suggest-chapters fills empty goals & key_concepts; PATCH /outline updates linked source_ids.
    4) delete_book_block syncs active style snapshot so deleted sections do not resurrect on style switch.
    5) Cancelling chapter compilation restores chapter status cleanly instead of leaving it stuck in 'compiling'.
    """
    import asyncio
    import time

    monkeypatch.setenv("EXAMNOTEBOOK_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("EXAMNOTEBOOK_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("EXAMNOTEBOOK_DISABLE_EMBEDDINGS", "1")

    recorded_calls: list[dict[str, Any]] = []

    async def fake_llm(
        target: ForgeRuntimeTarget,
        *,
        system_instructions: str,
        user_prompt: str,
        schema_name: str = "forge_output",
        **kwargs: Any,
    ) -> ForgeLLMResult:
        recorded_calls.append(
            {
                "schema": schema_name,
                "provider_id": target.cfg.id if target.cfg else None,
                "model_id": target.model_id,
                "reasoning_effort": target.reasoning_effort,
            }
        )
        if schema_name == "forge_book_outline":
            return ForgeLLMResult(
                text=json.dumps(
                    {
                        "title": "数据库九章备考精讲",
                        "subtitle": "含预留空章测试",
                        "chapters": [
                            {"title": "关系模型基础", "goal": "掌握关系代数", "priority_flag": "normal", "estimated_minutes": 10, "key_concepts": ["关系代数"]},
                            {"title": "规范化理论", "goal": "掌握 BCNF 分解", "priority_flag": "focus", "estimated_minutes": 14, "key_concepts": ["BCNF"]},
                            {"title": "事务与并发控制", "goal": "理解 2PL 与 MVCC", "priority_flag": "focus", "estimated_minutes": 15, "key_concepts": ["MVCC"]},
                        ],
                    },
                    ensure_ascii=False,
                ),
                generation_mode="llm",
                provider_name=target.cfg.name if target.cfg else "Mock",
                model=target.model_id,
            )
        if schema_name == "forge_book_chapter_goal_suggest":
            return ForgeLLMResult(
                text=json.dumps(
                    {
                        "items": [
                            {
                                "index": 4,
                                "goal": "系统掌握 ARIES 日志恢复三阶段（分析、重做、撤销）与检查点机制。",
                                "key_concepts": ["ARIES", "WAL", "检查点"],
                                "estimated_minutes": 16,
                            }
                        ]
                    },
                    ensure_ascii=False,
                ),
                generation_mode="llm",
                provider_name=target.cfg.name if target.cfg else "Mock",
                model=target.model_id,
            )
        if schema_name == "forge_book_chapter_compile":
            return ForgeLLMResult(
                text=json.dumps(_mock_chapter_payload("章节正文"), ensure_ascii=False),
                generation_mode="llm",
                provider_name=target.cfg.name if target.cfg else "Mock",
                model=target.model_id,
            )
        raise AssertionError(f"Unexpected schema {schema_name}")

    monkeypatch.setattr(llm_bridge, "call_forge_llm_with_runtime", fake_llm)

    with TestClient(app, base_url="http://127.0.0.1:8146") as client:
        nb_id = client.post(
            "/api/v1/notebooks",
            json={"title": "数据库九章实测课", "description": ""},
            headers=WRITE,
        ).json()["id"]
        ws = WorkspaceManager()

        # Configure TWO providers: default Provider A (fast-default) and custom Provider B (custom-pro + high effort)
        with ws.lease() as store:
            with store.transaction(write=True) as conn:
                prov_a = create_provider(
                    conn,
                    ProviderCreatePayload(
                        name="Default Provider A",
                        preset_id="openai",
                        protocol="openai_compat",
                        base_url="https://mock-a.local/v1",
                        api_key="sk-mock-a",
                        enabled=True,
                        models=[ProviderModelEntry(id="default-fast-a", display_name="Default Fast A", enabled=True)],
                    ),
                )
                prov_b = create_provider(
                    conn,
                    ProviderCreatePayload(
                        name="Custom Provider B",
                        preset_id="openai",
                        protocol="openai_compat",
                        base_url="https://mock-b.local/v1",
                        api_key="sk-mock-b",
                        enabled=True,
                        models=[
                            ProviderModelEntry(
                                id="custom-pro-b",
                                display_name="Custom Pro B",
                                enabled=True,
                                supports_reasoning=True,
                                reasoning_efforts=["low", "medium", "high"],
                            )
                        ],
                    ),
                )
                save_capability_slots(
                    conn,
                    [SlotUpdateItem(slot="chat", provider_id=prov_a.id, model_id="default-fast-a")],
                )

        sid1 = _seed_source(ws, nb_id, "ch1_to_3.md", "# 前三章讲义\n关系代数、BCNF、MVCC。")
        sid2 = _seed_source(ws, nb_id, "ch4_recovery.md", "# 故障恢复讲义\nARIES 日志分析、重做、撤销。")

        def _wait_job(job_id: str) -> dict[str, Any]:
            for _ in range(80):
                jobs = client.get(f"/api/v1/notebooks/{nb_id}/forge/jobs").json()
                j = next((item for item in jobs if item["id"] == job_id), None)
                if j and j["state"] in ("completed", "failed", "cancelled"):
                    return j
                time.sleep(0.03)
            raise AssertionError(f"Job {job_id} timed out")

        # 1. Start study_book_outline job with Custom Provider B + high reasoning effort
        r_j1 = client.post(
            f"/api/v1/notebooks/{nb_id}/forge/jobs",
            json={
                "kind": "study_book_outline",
                "title": "精讲教材目录 · 数据库九章",
                "payload": {
                    "source_ids": [sid1],
                    "depth_preset": "standard",
                    "provider_kind": "hub",
                    "provider_id": prov_b.id,
                    "recipient_revision": prov_b.recipient_revision,
                    "model": "custom-pro-b",
                    "reasoning_effort": "high",
                },
            },
            headers=WRITE,
        )
        assert r_j1.status_code == 200, r_j1.text
        j1 = _wait_job(r_j1.json()["id"])
        assert j1["state"] == "completed", j1
        assert j1["result_kind"] == "study_book"
        assert "Custom Pro B" in j1["model_label"] or "custom-pro-b" in j1["model_label"]
        assert "(high)" in j1["model_label"]
        book_id = j1["result_id"]
        assert book_id

        book = client.get(f"/api/v1/notebooks/{nb_id}/forge/books/{book_id}").json()
        assert book["config"]["provider_id"] == prov_b.id
        assert book["config"]["model"] == "custom-pro-b"
        assert book["config"]["reasoning_effort"] == "high"

        # 2. AI suggest-chapters fills empty goal for placeholder Chapter 4!
        r_sug = client.post(
            f"/api/v1/notebooks/{nb_id}/forge/books/{book_id}/outline/suggest-chapters",
            json={
                "book_title": book["title"],
                "outline_titles": [c["title"] for c in book["chapters"]] + ["数据库故障恢复（待补资料）"],
                "chapters": [{"index": 4, "title": "数据库故障恢复", "hint": ""}],
            },
            headers=WRITE,
        )
        assert r_sug.status_code == 200, r_sug.text
        sug_item = r_sug.json()["items"][0]
        assert "ARIES" in sug_item["goal"]
        assert "WAL" in sug_item["key_concepts"]
        # Suggest call inherited Provider B + high effort automatically!
        assert recorded_calls[-1]["provider_id"] == prov_b.id
        assert recorded_calls[-1]["model_id"] == "custom-pro-b"

        # 3. PATCH /outline appends placeholder Chapter 4 AND links newly uploaded sid2!
        updated_chapters = [
            {
                "id": c["id"],
                "title": c["title"],
                "goal": c["goal"],
                "priority_flag": c["priority_flag"],
                "skipped": False,
                "estimated_minutes": c["estimated_minutes"],
                "key_concepts": c["key_concepts"],
            }
            for c in book["chapters"]
        ] + [
            {
                "title": "数据库故障恢复",
                "goal": sug_item["goal"],
                "priority_flag": "normal",
                "skipped": False,
                "estimated_minutes": sug_item["estimated_minutes"],
                "key_concepts": sug_item["key_concepts"],
            }
        ]
        r_patch = client.patch(
            f"/api/v1/notebooks/{nb_id}/forge/books/{book_id}/outline",
            json={"source_ids": [sid1, sid2], "chapters": updated_chapters},
            headers=WRITE,
        )
        assert r_patch.status_code == 200, r_patch.text
        patched = r_patch.json()
        assert len(patched["chapters"]) == 4
        assert patched["source_ids"] == [sid1, sid2]
        assert "ch4_recovery.md" in patched["meta"]["source_filenames"]

        ch1_id, ch2_id, ch3_id, ch4_id = [c["id"] for c in patched["chapters"]]

        # 4. Selective batch compile via ForgeJobManager: ONLY Ch.1 & Ch.2 (NO model passed -> MUST inherit Provider B + high!)
        r_j2 = client.post(
            f"/api/v1/notebooks/{nb_id}/forge/jobs",
            json={
                "kind": "study_book_compile_all",
                "title": "批量编排 2 章",
                "payload": {
                    "book_id": book_id,
                    "chapter_ids": [ch1_id, ch2_id],
                    "confirm_outline": True,
                },
            },
            headers=WRITE,
        )
        assert r_j2.status_code == 200, r_j2.text
        assert "(high)" in r_j2.json()["model_label"]
        assert "default-fast-a" not in r_j2.json()["model_label"]
        j2 = _wait_job(r_j2.json()["id"])
        assert j2["state"] == "completed", j2
        assert j2["result_count"] == 2

        after_batch = client.get(f"/api/v1/notebooks/{nb_id}/forge/books/{book_id}").json()
        assert after_batch["status"] == "active"
        assert [c["status"] for c in after_batch["chapters"]] == ["ready", "ready", "pending", "pending"]
        # Both chapters used Provider B + custom-pro-b + high (NOT default Provider A!)
        compile_calls = [c for c in recorded_calls if c["schema"] == "forge_book_chapter_compile"]
        assert len(compile_calls) == 2
        assert all(c["provider_id"] == prov_b.id and c["model_id"] == "custom-pro-b" and c["reasoning_effort"] == "high" for c in compile_calls)

        # 5. Single-chapter ForgeJob (study_book_compile_chapter) compiles Ch.3 inheriting Provider B + high
        r_j3 = client.post(
            f"/api/v1/notebooks/{nb_id}/forge/jobs",
            json={
                "kind": "study_book_compile_chapter",
                "title": "编排第 3 章",
                "payload": {
                    "book_id": book_id,
                    "chapter_id": ch3_id,
                    "force": True,
                },
            },
            headers=WRITE,
        )
        assert r_j3.status_code == 200, r_j3.text
        j3 = _wait_job(r_j3.json()["id"])
        assert j3["state"] == "completed", j3
        assert j3["result_count"] == 3

        # 5b. Invalid chapter_id on study_book_compile_chapter fails fast at start_job with 404
        r_bad_ch = client.post(
            f"/api/v1/notebooks/{nb_id}/forge/jobs",
            json={
                "kind": "study_book_compile_chapter",
                "title": "无效章节",
                "payload": {"book_id": book_id, "chapter_id": "non-existent-ch"},
            },
            headers=WRITE,
        )
        assert r_bad_ch.status_code == 404
        assert r_bad_ch.json()["detail"]["code"] == "forge_chapter_not_found"

        # 6. delete_book_block syncs style snapshot -> deleted block stays deleted after switching styles & back!
        ch1_blocks = after_batch["chapters"][0]["blocks"]
        concept_blk_id = next(b["id"] for b in ch1_blocks if b["block_type"] == "concept")
        r_del_blk = client.delete(
            f"/api/v1/notebooks/{nb_id}/forge/books/{book_id}/chapters/{ch1_id}/blocks/{concept_blk_id}",
            headers=WRITE,
        )
        assert r_del_blk.status_code == 200
        # Compile second style (exam_master) then switch back -> deleted concept block must NOT resurrect!
        r_style2 = client.post(
            f"/api/v1/notebooks/{nb_id}/forge/books/{book_id}/chapters/{ch1_id}/compile",
            json={"force": True, "writing_style": "exam_master"},
            headers=WRITE,
        )
        assert r_style2.status_code == 200
        orig_style = after_batch["meta"]["chapter_styles"][ch1_id]
        r_back = client.post(
            f"/api/v1/notebooks/{nb_id}/forge/books/{book_id}/chapters/{ch1_id}/style-version",
            json={"writing_style": orig_style},
            headers=WRITE,
        )
        assert r_back.status_code == 200
        restored_ids = {b["id"] for b in r_back.json()["chapters"][0]["blocks"]}
        assert concept_blk_id not in restored_ids

        # 7. CancelledError during chapter compilation restores status to 'pending' (never stuck in 'compiling'!)
        async def cancelling_llm(*args: Any, **kwargs: Any) -> ForgeLLMResult:
            raise asyncio.CancelledError()

        monkeypatch.setattr(llm_bridge, "call_forge_llm_with_runtime", cancelling_llm)
        with ws.lease() as store:
            with pytest.raises(asyncio.CancelledError):
                asyncio.run(book_service.compile_book_chapter(store, nb_id, book_id, ch4_id))

        after_cancel = client.get(f"/api/v1/notebooks/{nb_id}/forge/books/{book_id}").json()
        ch4_after = next(c for c in after_cancel["chapters"] if c["id"] == ch4_id)
        assert ch4_after["status"] == "pending"
        assert after_cancel["status"] == "active"

        # 7b. When study_book_compile_all trips circuit breaker (paused_error), ForgeJob MUST end as 'failed' (not green 'completed')!
        async def always_failing_llm(*args: Any, **kwargs: Any) -> ForgeLLMResult:
            raise RuntimeError("Upstream 503 overload")

        monkeypatch.setattr(llm_bridge, "call_forge_llm_with_runtime", always_failing_llm)
        # Add one more pending chapter so >= 2 chapters fail and trip MAX_CONSECUTIVE_COMPILE_FAILURES=2
        cur_b = client.get(f"/api/v1/notebooks/{nb_id}/forge/books/{book_id}").json()
        r_add5 = client.patch(
            f"/api/v1/notebooks/{nb_id}/forge/books/{book_id}/outline",
            json={
                "chapters": [
                    {
                        "id": c["id"],
                        "title": c["title"],
                        "goal": c["goal"],
                        "priority_flag": c["priority_flag"],
                        "skipped": False,
                        "estimated_minutes": c["estimated_minutes"],
                        "key_concepts": c["key_concepts"],
                    }
                    for c in cur_b["chapters"]
                ]
                + [{"title": "分布式事务", "goal": "掌握 2PC", "priority_flag": "normal", "skipped": False, "estimated_minutes": 12, "key_concepts": ["2PC"]}]
            },
            headers=WRITE,
        )
        assert r_add5.status_code == 200
        r_j_breaker = client.post(
            f"/api/v1/notebooks/{nb_id}/forge/jobs",
            json={"kind": "study_book_compile_all", "title": "熔断校验", "payload": {"book_id": book_id}},
            headers=WRITE,
        )
        assert r_j_breaker.status_code == 200
        j_breaker = _wait_job(r_j_breaker.json()["id"])
        assert j_breaker["state"] == "failed", j_breaker
        assert "熔断" in (j_breaker.get("error_message") or "")

        # 7c. Recompiling a previously failed chapter clears chapter error_message, book pause_reason/paused_error,
        # and supersedes the old failed ForgeJob so dismissing the new completed job cannot resurrect the old failure!
        monkeypatch.setattr(llm_bridge, "call_forge_llm_with_runtime", fake_llm)
        r_j_recover = client.post(
            f"/api/v1/notebooks/{nb_id}/forge/jobs",
            json={
                "kind": "study_book_compile_chapter",
                "title": "重编第 4 章",
                "payload": {"book_id": book_id, "chapter_id": ch4_id, "force": True},
            },
            headers=WRITE,
        )
        assert r_j_recover.status_code == 200, r_j_recover.text
        j_recover = _wait_job(r_j_recover.json()["id"])
        assert j_recover["state"] == "completed", j_recover

        jobs_after_recover = client.get(f"/api/v1/notebooks/{nb_id}/forge/jobs").json()
        assert all(j["id"] != j_breaker["id"] for j in jobs_after_recover)

        book_after_recover = client.get(f"/api/v1/notebooks/{nb_id}/forge/books/{book_id}").json()
        ch4_recovered = next(c for c in book_after_recover["chapters"] if c["id"] == ch4_id)
        assert ch4_recovered["status"] == "ready"
        assert ch4_recovered["error_message"] == ""
        assert book_after_recover["status"] == "active"
        assert not book_after_recover["meta"].get("pause_reason")
        assert book_after_recover["meta"].get("consecutive_failures", 0) == 0

        # 8. Strict JSON schema check includes new chapter_goal_suggest schema
        def _check_strict(node: Any) -> None:
            if isinstance(node, dict) and node.get("type") == "object":
                assert node.get("additionalProperties") is False
                assert set(node.get("required") or []) == set((node.get("properties") or {}).keys())
                for v in (node.get("properties") or {}).values():
                    _check_strict(v)
            elif isinstance(node, dict) and node.get("type") == "array" and "items" in node:
                _check_strict(node["items"])

        _check_strict(book_service._CHAPTER_GOAL_SUGGEST_SCHEMA)





def test_handout_untrusted_content_is_literal_and_linked_svg_degrades(monkeypatch):
    from io import BytesIO

    from pypdf import PdfReader

    from backend.workspace.forge import report_pdf

    def unexpected_raster(*args, **kwargs):
        raise AssertionError("Linked graphics must not be forwarded to Chromium")

    monkeypatch.setattr(report_pdf, "rasterize_visual_blocks", unexpected_raster)
    malicious = '#read("report.typ")'
    markdown = (
        f"## 数据\n\n{malicious}\n\n"
        '~~~svg\n<svg viewBox="0 0 100 100"><image href="file:///blocked" /></svg>\n~~~'
    )
    data, degraded = report_pdf.compile_report_pdf(
        malicious, markdown, handout=report_pdf.HandoutStyle("mono"),
    )
    assert degraded
    text = "".join(page.extract_text() for page in PdfReader(BytesIO(data)).pages)
    assert "report.typ" in "".join(text.split()) and "#set document" not in text
    dark = report_pdf.HandoutStyle("theme", "#111111", "#111111")
    assert dark.palette()[2] == "#f5f5f5"
    assert report_pdf.HandoutStyle("standard", "#111111", "#111111").palette() == report_pdf.HandoutStyle().palette()


def test_chapter_retrieval_uses_same_instruction_as_prompt(tmp_path, monkeypatch):
    monkeypatch.setenv("EXAMNOTEBOOK_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("EXAMNOTEBOOK_CONFIG_DIR", str(tmp_path / "config"))
    queries, prompts = [], []
    collect = book_service.collect_course_evidence

    def observe(*args, **kwargs):
        queries.append(kwargs["query_hint"])
        return collect(*args, **kwargs)

    async def generate(target, *, schema_name, user_prompt, **kwargs):
        if schema_name == "forge_book_outline":
            payload = {"title": "操作实训", "chapters": [
                {"title": "上线手续", "goal": "识别签字人", "key_concepts": ["审批"]},
                {"title": "异常处置", "goal": "恢复服务", "key_concepts": ["回滚"]},
            ]}
        else:
            prompts.append(user_prompt)
            payload = _mock_chapter_payload("操作实训")
        return ForgeLLMResult(text=json.dumps(payload), generation_mode="llm",
                              provider_name="Synthetic", model=target.model_id)

    monkeypatch.setattr(llm_bridge, "call_forge_llm_with_runtime", generate)
    with TestClient(app, base_url="http://127.0.0.1:8146") as client:
        ws = app.state.workspace
        assert Path(ws.settings()["path"]).resolve().is_relative_to(tmp_path.resolve())
        nb = client.post("/api/v1/notebooks", json={"title": "课程"}, headers=WRITE).json()["id"]
        _configure_mock_provider(ws)
        sid = _seed_source(ws, nb, "讲义.md", "南北两区迁移流程")
        base = f"/api/v1/notebooks/{nb}/forge/books"
        outline = client.post(f"{base}/outline", json={"source_ids": [sid], "extra_prompt": "以南区为准"}, headers=WRITE)
        assert outline.status_code == 200, outline.text
        book = outline.json()
        monkeypatch.setattr(book_service, "collect_course_evidence", observe)
        for chapter, instruction in zip(book["chapters"], ["  ", "以北区为准"], strict=True):
            result = client.post(
                f"{base}/{book['id']}/chapters/{chapter['id']}/compile",
                json={"extra_instruction": instruction}, headers=WRITE,
            )
            assert result.status_code == 200, result.text
    assert queries == ["上线手续 识别签字人 审批 以南区为准", "异常处置 恢复服务 回滚 以北区为准"]
    assert "用户补充要求：以南区为准" in prompts[0]
    assert "用户补充要求：以北区为准" in prompts[1] and "以南区为准" not in prompts[1]


def test_book_selection_survives_preview_and_chapter_override(tmp_path, monkeypatch):
    monkeypatch.setenv("EXAMNOTEBOOK_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("EXAMNOTEBOOK_CONFIG_DIR", str(tmp_path / "config"))
    prompts = []

    async def generate(target, *, schema_name, user_prompt, **kwargs):
        prompts.append(user_prompt)
        payload = ({"title": "课程", "chapters": [{"title": "电路"}, {"title": "力学"}]}
                   if schema_name == "forge_book_outline" else _mock_chapter_payload("电路"))
        return ForgeLLMResult(text=json.dumps(payload), generation_mode="llm",
                              provider_name="Synthetic", model=target.model_id)

    monkeypatch.setattr(llm_bridge, "call_forge_llm_with_runtime", generate)
    with TestClient(app, base_url="http://127.0.0.1:8146") as client:
        ws = app.state.workspace
        assert Path(ws.settings()["path"]).resolve().is_relative_to(tmp_path.resolve())
        nb = client.post("/api/v1/notebooks", json={"title": "课程"}, headers=WRITE).json()["id"]
        _configure_mock_provider(ws)
        ids = [_seed_source(ws, nb, f"课件{i}.md", f"资料编号{i}。" + "复习。" * 400) for i in range(18)]
        base = f"/api/v1/notebooks/{nb}/forge/books"
        from backend.workspace.forge.grounding import GroundingBudget
        monkeypatch.setattr(book_service, "resolve_target_grounding_budget",
                            lambda *a: GroundingBudget(5, 3600, 8192, "32k"))
        book = client.post(f"{base}/outline", json={"source_ids": ids}, headers=WRITE).json()
        assert book["source_ids"] == ids
        assert len(book["meta"]["outline_source_ids"]) < 18
        monkeypatch.setattr(book_service, "resolve_target_grounding_budget",
                            lambda *a: GroundingBudget(108, 54000, 128000, "128k"))
        url = f"{base}/{book['id']}/chapters/{book['chapters'][0]['id']}/compile"
        assert client.post(url, json={"source_ids": ["other"]}, headers=WRITE).status_code == 400
        result = client.post(url, json={"source_ids": ids[:1]}, headers=WRITE)
        assert result.status_code == 200, result.text
        assert result.json()["source_ids"] == ids
        evidence = result.json()["meta"]["chapter_evidence"][book["chapters"][0]["id"]]
        assert evidence["sources"][0]["version"] == 1 and evidence["gaps"]
        assert "资料编号0。" in prompts[-1] and "资料编号1。" not in prompts[-1]
        with ws.lease() as store, store.transaction(write=True) as conn:
            conn.execute("UPDATE sources SET version=2 WHERE id=?", (ids[0],))
            conn.execute("UPDATE source_chunks SET source_version=2 WHERE source_id=?", (ids[0],))
        assert client.post(url, json={"force": True}, headers=WRITE).status_code == 409
        assert len(prompts) == 2
        update = {"source_ids": ids, "chapters": book["chapters"]}
        patch_url = f"{base}/{book['id']}/outline"
        assert client.patch(patch_url, json=update, headers=WRITE).status_code == 409
        update["source_versions"] = {sid: 1 for sid in ids}
        update["source_versions"][ids[0]] = 2
        confirmed = client.patch(patch_url, json=update, headers=WRITE)
        assert confirmed.status_code == 200, confirmed.text
        old = confirmed.json()["meta"]["chapter_evidence"][book["chapters"][0]["id"]]
        assert old["sources"][0]["version"] == 1
        fresh = client.post(url, json={"force": True, "source_ids": ids[:1]}, headers=WRITE)
        assert fresh.status_code == 200, fresh.text
        assert fresh.json()["meta"]["chapter_evidence"][book["chapters"][0]["id"]]["sources"][0]["version"] == 2


def test_chapter_keeps_example_together_and_avoids_unrelated_slides():
    from backend.workspace.forge.grounding import _chapter_files, _chapter_rows

    texts = ["例3 计算定价。", "已知本金为五百元。", "解：终值公式为 F=P(1+i)。", "所以结果是六百元。",
             "例4 计算摊销。", "解：终值公式为 F=P(1+i)。"]
    rows = [{"id": str(i), "text": t, "ordinal": i+1, "locator_json": json.dumps({"kind": "pdf", "page": i+1})}
            for i, t in enumerate(texts)]
    entries = [{"id": "a", "all_rows": rows, "filename": "教材"},
               {"id": "b", "all_rows": [rows[4]], "filename": "摊销"}]
    assert _chapter_files(entries, "终值", "终值公式", {}, {}, False, "") == entries[:1]
    gaps = []
    def select(limit):
        return _chapter_rows(rows, [rows[2], rows[5]], "终值", "终值公式", limit, 1500, "教材", gaps,
                             concepts=[], outline=[])
    assert select(4) == rows[:4]
    assert not gaps
    assert not select(1)
    assert gaps


def test_legacy_book_requires_explicit_confirmation_and_missing_topic_has_no_fake_refs(tmp_path, monkeypatch):
    monkeypatch.setenv("EXAMNOTEBOOK_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("EXAMNOTEBOOK_CONFIG_DIR", str(tmp_path / "config"))
    requests = []

    async def generate(target, *, schema_name, user_prompt, **kwargs):
        requests.append(user_prompt)
        if schema_name == "forge_book_outline":
            payload = {"title": "天文", "chapters": [{"title": "光谱分析"}, {"title": "宇宙射线材料研究", "key_concepts": ["磁层粒子"]}]}
        else:
            payload = _mock_chapter_payload("天文")
            for block in payload["blocks"]:
                block["source_refs"] = ["S999", "虚构手册.pdf 第 999 页", "S1"]
        return ForgeLLMResult(text=json.dumps(payload), generation_mode="llm",
                              provider_name="Synthetic", model=target.model_id)

    monkeypatch.setattr(llm_bridge, "call_forge_llm_with_runtime", generate)
    with TestClient(app, base_url="http://127.0.0.1:8146") as client:
        ws = app.state.workspace
        assert Path(ws.settings()["path"]).resolve().is_relative_to(tmp_path.resolve())
        nb = client.post("/api/v1/notebooks", json={"title": "天文"}, headers=WRITE).json()["id"]
        sid = _seed_source(ws, nb, "讲义.md", "光谱分析的核心材料。")
        _configure_mock_provider(ws)
        base = f"/api/v1/notebooks/{nb}/forge/books"
        stale = client.post(f"{base}/outline", json={"source_ids": [sid], "source_versions": {sid: 2}}, headers=WRITE)
        assert stale.status_code == 409 and not requests
        book = client.post(f"{base}/outline", json={"source_ids": [sid]}, headers=WRITE).json()
        path = f"{base}/{book['id']}"
        first, second = [f"{path}/chapters/{ch['id']}/compile" for ch in book["chapters"]]
        with ws.lease() as store, store.transaction(write=True) as conn:
            conn.execute("UPDATE forge_books SET meta_json='{}' WHERE id=?", (book["id"],))
    with TestClient(app, base_url="http://127.0.0.1:8146") as client:
        assert Path(app.state.workspace.settings()["path"]).resolve().is_relative_to(tmp_path.resolve())
        for _ in range(2):
            assert client.post(first, json={"force": True}, headers=WRITE).status_code == 409
        assert len(requests) == 1
        update = {"source_ids": [sid], "chapters": book["chapters"]}
        assert client.patch(path + "/outline", json=update, headers=WRITE).status_code == 409
        update["source_versions"] = {sid: 1}
        assert client.patch(path + "/outline", json=update, headers=WRITE).status_code == 200
        ready = client.post(first, json={}, headers=WRITE).json()
        refs = ready["chapters"][0]["blocks"][0]["source_refs"]
        assert len(refs) == 1 and "讲义.md" in refs[0] and "999" not in refs[0]
        empty = client.post(second, json={}, headers=WRITE).json()
        assert "核心材料" not in requests[-1]
        assert "【资料缺口】" in requests[-1] and "磁层粒子" in requests[-1]
        assert "已移除无法对应" not in requests[-1]
        assert not any(b["source_refs"] for b in empty["chapters"][1]["blocks"])
        evidence = empty["meta"]["chapter_evidence"][book["chapters"][1]["id"]]
        assert not evidence["sources"] and evidence["gaps"]


def _chapter_fixture(texts, topic, concepts, *, required=False, limit=32, gaps=None):
    from backend.workspace.forge.grounding import _chapter_rows
    rows = [{"id": str(i), "text": t, "ordinal": i + 1, "locator_json": "{}"} for i, t in enumerate(texts)]
    kwargs = {"required": True} if required else {}
    return [r["ordinal"] for r in _chapter_rows(
        rows, rows, topic, " ".join([topic, *concepts]), limit, 18000, "讲义", gaps if gaps is not None else [],
        concepts=concepts, outline=[], **kwargs,
    )]


def test_markdown_example_avoids_contents_and_stops_at_next_topic():
    texts = ["目 录\n能量守恒 ............... 12", "[单元一]\n### 例题 7.3 能量守恒",
             "（承上页）第二步，代入初速", "表 7-3（续）各时刻速度", "## 例题 7.4 动量"]
    assert _chapter_fixture(texts, "能量守恒", [], limit=3) == [2, 3, 4]


def test_generic_concept_yields_to_specific_conditions_but_single_topic_survives():
    texts = [f"storage 基础知识 {i}" for i in range(12)] + ["storage checksum", "storage recovery"]
    assert _chapter_fixture(texts, "校验和恢复", ["storage", "checksum", "recovery"]) == [13, 14]
    assert len(_chapter_fixture(texts, "storage", ["storage"])) == len(texts)


def test_required_chapter_material_uses_space_and_marks_overflow():
    texts = [f"操作注意事项 {i}" for i in range(12)]
    assert _chapter_fixture(texts, "光学", [], required=True) == list(range(1, 13))
    gaps = []
    assert len(_chapter_fixture(texts, "光学", [], required=True, limit=5, gaps=gaps)) == 5
    assert gaps

def test_chapter_semantic_leader_needs_support_and_never_expands_required_sources():
    from backend.workspace.forge.grounding import _chapter_files

    def select(scores, required=False, body="坏账核销时冲减准备。"):
        entries = [{"id": "a", "filename": "讲义", "total_chars": 80,
                    "all_rows": [{"id": "x", "text": body}, {"id": "y", "text": "欠款登记"}]},
                   {"id": "b", "filename": "练习", "total_chars": 10,
                    "all_rows": [{"id": "z", "text": "发票号码"}]}]
        return _chapter_files(entries, "欠款无法追回", "欠款无法追回", {}, scores, required, "")

    scores = {"x": .75, "y": .69, "z": .4}
    assert select(scores)[0]["semantic_leader"] == "x"
    assert not select({})
    assert not select({"x": .4, "y": .3})
    assert not select({"x": .76, "z": .70, "y": .4})
    assert not select({"x": .75, "y": .75})
    assert not select(scores, body="目录 …… 22")
    required = select(scores, required=True)
    assert [e["id"] for e in required] == ["b", "a"]
    assert all("semantic_leader" not in e for e in required)


def test_chapter_semantic_supplement_is_last_and_limited_to_one_passage():
    from backend.workspace.forge.grounding import _chapter_files

    entries = [{"id": "a", "filename": "课件", "all_rows": [{"id": "x", "text": "销售折扣计算"}]},
               {"id": "b", "filename": "大纲", "all_rows": [{"id": "y", "text": "销售与折扣的考点"},
                                                            {"id": "z", "text": "其他要求"}]}]
    found = _chapter_files(entries, "销售折扣计算", "销售折扣计算", {}, {"x": .65, "y": .78}, False, "")
    assert [e["id"] for e in found] == ["a", "b"]
    assert "semantic_leader" not in found[0]
    assert found[1]["semantic_leader"] == "y"


def test_chapter_explicit_acronym_beats_substring_without_guessing_aliases():
    from backend.workspace.forge.grounding import _chapter_files, _chapter_rows

    texts = ["XABCLOUD 归档。", "注册费用率与价格。", "ABC：填表后提交。"]
    rows = [{"id": str(i), "text": t, "ordinal": i + 1, "locator_json": "{}"} for i, t in enumerate(texts)]
    entry = {"id": "a", "filename": "教材", "all_rows": rows[:1]}
    assert not _chapter_files([entry], "ABC", "ABC", {}, {}, False, "")
    assert _chapter_rows(rows, rows, "注册费用", "注册费用 ABC 操作", 3, 500,
                         "教材", [], concepts=[], outline=[]) == rows[2:]
    assert _chapter_rows(rows, rows, "注册费用", "注册费用", 3, 500,
                         "教材", [], concepts=[], outline=[]) == rows[1:2]


def test_chapter_directory_offset_requires_consistent_anchors_and_preserves_example():
    from backend.workspace.forge.grounding import _chapter_rows

    texts = ["目录\n开端说明 …… 1\n结清规则 …… 3\n附注索引 …… 7", "开端说明。", "无关记录。",
             "例8 余额为五。", "解：减去二。", "所以剩三。", "其他章节。", "附注索引。"]
    rows = [{"id": str(i), "text": t, "ordinal": i + 1,
             "locator_json": json.dumps({"kind": "parsed", "page": i + 1})} for i, t in enumerate(texts)]

    def locate():
        return _chapter_rows(rows, rows[:1], "结清规则", "结清规则", 5, 1000, "教材", [], concepts=[], outline=[])

    assert locate() == rows[3:6]
    rows[0]["text"] += "\n结清规则 …… 6"
    assert not locate()
    rows[0]["text"] = texts[0].replace("索引 …… 7", "索引 …… 6")
    assert not locate()


def test_chapter_directory_only_uses_corroborated_page_or_outline():
    from backend.workspace.forge.grounding import _chapter_rows

    rows = [{"id": str(i), "text": text, "ordinal": i + 1,
             "locator_json": json.dumps({"kind": "pdf", "page": i + 1})}
            for i, text in enumerate(["目录 成本分配 …… 3", "相邻材料。", "折算依据。", "其他材料。"])]

    def locate(outline, semantic):
        return _chapter_rows(rows, rows, "成本分配", "成本分配", 5, 1000, "教材", [],
                             concepts=[], outline=outline, semantic=semantic)

    assert not locate([], {})
    assert not locate([], {"1": .8, "2": .4})
    assert locate([], {"0": .9, "2": .8}) == [rows[2]]
    assert locate([{"title": "成本分配", "chunk_start": 2, "chunk_end": 3}], {}) == rows[1:3]


def test_chapter_directory_is_not_required_body_and_instruction_is_not_an_alias():
    from backend.workspace.forge.grounding import _chapter_rows

    assert _chapter_fixture(["目录 折算 …… 9", "说明正文。"], "折算", [], required=True) == [2]
    rows = [{"id": str(i), "text": text, "ordinal": i + 1, "locator_json": "{}"}
            for i, text in enumerate(["折算规则需要核实。", "PDF 格式说明。"])]
    assert _chapter_rows(rows, rows, "折算规则", "折算规则 请按 PDF 输出", 8, 500, "讲义", [],
                         concepts=[], outline=[], instruction="请按 PDF 输出") == rows[:1]


def test_chapter_acronym_context_and_paired_answer():
    texts = ["RMS 设备管理", "均方根（RMS）用于评定振动幅值。"]
    assert _chapter_fixture(texts, "振动测量（RMS）", ["均方根", "RMS"]) == [2]
    exam = ["第 8 题 RMS 振动测量", "第 8 题 参考答案与解析。读数为二。", "第 9 题 参考答案。"]
    assert _chapter_fixture(exam, "振动测量（RMS）", ["均方根", "RMS"]) == [1, 2]


def test_chapter_conflicting_directory_preserves_body_not_arbitrary_neighbors():
    toc = "目录\n桥面受力 …… 7\n桥面受力 …… 12"
    assert _chapter_fixture([toc, "无关附录。", "根据挠度推算载荷极限。"], "桥面受力",
                            ["挠度与载荷"]) == [3]
    assert not _chapter_fixture([toc, "无关附录。"], "桥面受力", ["挠度与载荷"])


def test_chapter_derivation_stops_at_next_section():
    from backend.workspace.forge.grounding import _chapter_rows

    texts = ["热量守恒。", "推导：代入温差。", "推导方法的历史。"]
    rows = [{"id": str(i), "text": t, "ordinal": i + 1, "locator_json": "{}"} for i, t in enumerate(texts)]
    assert _chapter_rows(rows, rows[:1], "热量守恒", "热量守恒", 5, 800, "教材", [],
                         concepts=[], outline=[{"title": "推导方法", "chunk_start": 3}]) == rows[:2]


def test_chapter_outline_keeps_complementary_slides():
    from backend.workspace.forge.grounding import _chapter_rows

    texts = ["ABC 课件封面", "ABC 校准步骤与操作。", "Offset 参数修正。", "小结：ABC"]
    rows = [{"id": str(i), "text": t, "ordinal": i + 1, "locator_json": "{}"} for i, t in enumerate(texts)]
    assert _chapter_rows(rows, rows, "测量方法", "测量方法 ABC 校准步骤 Offset 参数修正", 6, 900,
                         "课件", [], concepts=["ABC 校准步骤", "Offset 参数修正"],
                         outline=[{"title": "ABC 校准步骤", "chunk_start": 2, "chunk_end": 3}]) == rows[1:3]


def test_chapter_weak_fallback_does_not_expand_neighboring_exam():
    from backend.workspace.forge.grounding import _chapter_rows

    texts = ["第 2 题 设备采购", "第 2 题详析：购入新机器。"]
    rows = [{"id": str(i), "text": t, "ordinal": i + 1, "locator_json": "{}"} for i, t in enumerate(texts)]
    assert _chapter_rows(rows, rows[:1], "设备折旧", "设备折旧", 5, 800, "教材", [],
                         concepts=[], outline=[]) == rows[:1]


def test_chapter_preview_personal_route_only():
    from backend.cloud.routes import permitted

    path = "/api/v1/notebooks/nb-1/forge/books/book-2/chapters/ch-3/preview"
    assert permitted("POST", path, personal=True)
    assert not permitted("POST", path, personal=False)
    for method in ("GET", "HEAD", "PATCH", "PUT", "DELETE"):
        assert not permitted(method, path, personal=True)
    for suffix in ("/", "/confirm", "/rerank", "-extended"):
        assert not permitted("POST", path + suffix, personal=True)


def test_chapter_preview_read_only_confirmed_once(tmp_path, monkeypatch):
    from backend.workspace.forge import chapter_preview
    from backend.workspace.providers import crypto

    monkeypatch.delenv("EXAMNOTEBOOK_SECRET_KEY", raising=False)
    monkeypatch.setenv("EXAMNOTEBOOK_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("EXAMNOTEBOOK_CONFIG_DIR", str(tmp_path / "config"))
    port = "EXAMNOTEBOOK_PREVIEW_RERANK_PORT"
    model = "EXAMNOTEBOOK_PREVIEW_RERANK_MODEL"
    monkeypatch.delenv(port, raising=False)
    monkeypatch.delenv(model, raising=False)
    calls, prompts = [], []

    async def generate(target, *, user_prompt, schema_name, **kwargs):
        prompts.append(user_prompt)
        result = ({"title": "课程", "chapters": [{"title": "电路"}, {"title": "力学"}]}
                  if schema_name == "forge_book_outline" else _mock_chapter_payload("电路"))
        return ForgeLLMResult(text=json.dumps(result), generation_mode="llm",
                              provider_name="Synthetic", model=target.model_id)

    async def rank(recipient, title, documents):
        calls.append((recipient, title, documents))
        return [1, 0]

    monkeypatch.setattr(llm_bridge, "call_forge_llm_with_runtime", generate)
    monkeypatch.setattr(chapter_preview, "_rank", rank)
    with TestClient(app, base_url=WRITE["Origin"], client=("127.0.0.1", 54321)) as client:
        ws = app.state.workspace
        nb = client.post("/api/v1/notebooks", json={"title": "课程"}, headers=WRITE).json()["id"]
        _configure_mock_provider(ws)
        ids = [_seed_source(ws, nb, f"文件{i}.md", f"电路资料{i}" + "电阻。" * 90) for i in range(4)]
        base = f"/api/v1/notebooks/{nb}/forge/books"
        book = client.post(base + "/outline", json={"source_ids": ids[:3]}, headers=WRITE).json()
        bid, cid = book["id"], book["chapters"][0]["id"]
        path = f"{base}/{bid}/chapters/{cid}"
        selection = {"source_ids": ids[:2]}

        def preview(ticket=None, confirmed=False, scope=selection):
            return client.post(path + "/preview", headers=WRITE,
                               json={"selection": scope, "ticket": ticket, "confirmed": confirmed})

        initial = client.get(f"{base}/{bid}").json()
        assert client.post(path + "/preview", json={"selection": selection}).status_code == 403
        assert preview(scope={"source_ids": ids[3:]}).status_code == 400
        baseline = preview().json()
        assert len(baseline["sources"]) == 2 and "ticket" not in baseline
        assert set(baseline["versions"]) == set(ids[:2])
        assert "文件2" not in json.dumps(baseline, ensure_ascii=False)
        monkeypatch.setenv(port, "29462")
        assert "ticket" not in preview().json()
        monkeypatch.setenv(model, "local")
        # Personal gateways forward from loopback even when a local ranker is configured.
        with monkeypatch.context() as cloud:
            cloud.setattr(crypto, "_personal_key", crypto._load_or_create_master_key())
            cloud.setenv("EXAMNOTEBOOK_CLOUD", "1")
            cloud.setenv("EXAM_CLOUD_PROFILE", "personal")
            pending = dict(chapter_preview._pending)
            assert preview().json() == baseline
            for flags in ({"expanded": True}, {"confirmed": True}, {"ticket": "x" * 32}):
                denied = client.post(path + "/preview", headers=WRITE, json={"selection": selection, **flags})
                assert denied.status_code == 403
            cloud.setenv("EXAM_CLOUD_PROFILE", "strict")
            assert preview().status_code == 403
            assert chapter_preview._pending == pending and not calls
            assert client.get(f"{base}/{bid}").json() == initial
        token = preview().json()["ticket"]
        assert preview(token).status_code == 200
        assert preview(token, True).status_code == 409
        for key, value in [(port, "29001"), (model, "other")]:
            token = preview().json()["ticket"]
            with monkeypatch.context() as patch:
                patch.setenv(key, value)
                assert preview(token, True).status_code == 409
        assert preview(preview().json()["ticket"], True, {"source_ids": ids[1:3]}).status_code == 409
        token = preview().json()["ticket"]
        with ws.lease() as store, store.transaction(write=True) as conn:
            conn.execute("UPDATE source_chunks SET text='电路更新' WHERE source_id=?", (ids[0],))
        assert preview(token, True).status_code == 409
        baseline = preview().json()
        assert not calls
        token = preview().json()["ticket"]
        assert preview(token, True).json()["order"] == [1, 0]
        assert preview(token, True).status_code == 409
        assert len(calls) == 1 and calls[0][1:] == ("电路", [s["excerpt"] for s in baseline["sources"]])
        assert len(prompts) == 1 and client.get(f"{base}/{bid}").json() == initial
        result = client.post(path + "/compile", headers=WRITE, json=selection).json()
        assert result["meta"]["chapter_evidence"][cid]["sources"] == baseline["sources"]
        assert all(s["excerpt"] in prompts[-1] for s in baseline["sources"])
        auto = preview(scope={}).json()
        compiled = client.post(path + "/compile", headers=WRITE, json={"force": True}).json()
        actual = compiled["meta"]["chapter_evidence"][cid]
        assert actual["sources"] == auto["sources"]
        # Output reference validation can append warnings only after generation.
        assert all(gap in prompts[-1] and gap in actual["gaps"] for gap in auto["gaps"])
        assert all(s["excerpt"] in prompts[-1] for s in auto["sources"])
        assert len(calls) == 1

        async def timeout(*args):
            raise TimeoutError

        with monkeypatch.context() as patch:
            patch.setattr(chapter_preview, "_rank", timeout)
            failed = preview(preview().json()["ticket"], True).json()
            assert failed["warning"] and "order" not in failed and failed["sources"] == baseline["sources"]
        token = preview().json()["ticket"]
        with ws.lease() as store, store.transaction(write=True) as conn:
            conn.execute("UPDATE sources SET version=2 WHERE id=?", (ids[0],))
            conn.execute("UPDATE source_chunks SET source_version=2 WHERE source_id=?", (ids[0],))
        assert preview(token, True).status_code == 409
        assert preview().status_code == 409 and len(calls) == 1


def test_chapter_preview_embedding_cache_miss_is_offline_and_does_not_block_generation(tmp_path, monkeypatch):
    import sys
    from types import SimpleNamespace
    from backend.workspace.knowledge import embeddings

    calls = []

    def missing(**options):
        calls.append(options)
        raise FileNotFoundError

    monkeypatch.setitem(sys.modules, "fastembed", SimpleNamespace(TextEmbedding=missing))
    monkeypatch.setenv(embeddings.MODEL_CACHE_DIR_ENV, str(tmp_path))
    monkeypatch.delenv("HF_HUB_OFFLINE", raising=False)
    monkeypatch.delenv(embeddings.DISABLE_EMBEDDINGS_ENV, raising=False)
    (tmp_path / "partial").touch()
    name = "synthetic-preview"
    assert embeddings.embed_query("电路", model_name=name, cache_only=True) is None
    assert len(calls) == 1 and calls[0]["local_files_only"] is True
    assert name not in embeddings._UNAVAILABLE_FINGERPRINTS and name not in embeddings._FAILED_MODELS


def test_chapter_expanded_preview_scope_binding_and_page_tradeoff(tmp_path, monkeypatch):
    from backend.workspace.forge import chapter_preview
    from backend.workspace.forge.grounding import GroundingBudget

    monkeypatch.setenv("EXAMNOTEBOOK_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("EXAMNOTEBOOK_CONFIG_DIR", str(tmp_path / "config"))
    port = "EXAMNOTEBOOK_PREVIEW_RERANK_PORT"
    monkeypatch.delenv(port, raising=False)
    monkeypatch.setenv("EXAMNOTEBOOK_PREVIEW_RERANK_MODEL", "mock")
    calls = []

    async def generate(target, **kwargs):
        return ForgeLLMResult(text=json.dumps({"title": "物理", "chapters": [
            {"title": "光线折射", "goal": "介质界面"}, {"title": "光线反射"}]}),
            generation_mode="llm", provider_name="Synthetic", model=target.model_id)

    async def rank(recipient, title, documents):
        calls.append((title, documents))
        return list(reversed(range(len(documents))))

    monkeypatch.setattr(llm_bridge, "call_forge_llm_with_runtime", generate)
    monkeypatch.setattr(chapter_preview, "_rank", rank)
    with TestClient(app, base_url=WRITE["Origin"], client=("127.0.0.1", 54321)) as client:
        ws = app.state.workspace
        nb = client.post("/api/v1/notebooks", json={"title": "物理"}, headers=WRITE).json()["id"]
        _configure_mock_provider(ws)
        sid = _seed_source(ws, nb, "光学.pdf", "光线折射定义")
        other = _seed_source(ws, nb, "未选.pdf", "光线折射未选")
        with ws.lease() as store, store.transaction(write=True) as conn:
            conn.execute("UPDATE source_chunks SET locator_json=? WHERE source_id=?",
                         (json.dumps({"kind": "pdf", "page": 1}), sid))
            for n, content in enumerate(["光线折射定律", "介质界面折射", "介质界面折射"], 2):
                conn.execute("INSERT INTO source_chunks(id, notebook_id, source_id, source_version, index_version, "
                             "ordinal, locator_json, text) VALUES(?,?,?,1,1,?,?,?)",
                             (str(uuid.uuid4()), nb, sid, n, json.dumps({"kind": "pdf", "page": n}), content))
        base = f"/api/v1/notebooks/{nb}/forge/books"
        book = client.post(base + "/outline", json={"source_ids": [sid]}, headers=WRITE).json()
        path = base + "/" + book["id"] + "/chapters/"
        monkeypatch.setattr(book_service, "resolve_target_grounding_budget",
                            lambda *a: GroundingBudget(2, 3600, None, "test"))

        def preview(ticket=None, expanded=True, confirmed=False, chapter=0, selection=None):
            url = path + book["chapters"][chapter]["id"] + "/preview"
            return client.post(url, headers=WRITE, json=dict(selection=selection or {}, expanded=expanded,
                                                              ticket=ticket, confirmed=confirmed))

        assert "extra" not in preview().json()
        monkeypatch.setenv(port, "29472")
        assert preview(selection={"source_ids": [other]}).status_code == 400
        ordinary = preview(expanded=False).json()
        assert preview(ordinary["ticket"], confirmed=True).status_code == 409
        pool = preview().json()
        assert len(pool["extra"]) == 1 and len(pool["sources"]) == 2
        assert all(s["id"] == sid and len(s["excerpt"]) < s["length"] for s in pool["sources"] + pool["extra"])
        assert preview(pool["ticket"], expanded=False, confirmed=True).status_code == 409
        assert preview(preview().json()["ticket"], chapter=1, confirmed=True).status_code == 409
        token = preview().json()["ticket"]
        assert preview(token).json()["cancelled"]
        assert preview(token, confirmed=True).status_code == 409
        token = preview().json()["ticket"]
        with monkeypatch.context() as patch:
            patch.setenv(port, "29473")
            assert preview(token, confirmed=True).status_code == 409
        token = preview().json()["ticket"]
        with monkeypatch.context() as patch:
            patch.setattr(book_service, "resolve_target_grounding_budget",
                          lambda *a: GroundingBudget(2, 3601, None, "test"))
            assert preview(token, confirmed=True).status_code == 409
        assert not calls
        token = preview().json()["ticket"]
        comparison = preview(token, confirmed=True).json()["comparison"]
        assert comparison == {"selected": [2, 1], "gained": [2], "lost": [0]}
        assert preview(token, confirmed=True).status_code == 409
        assert calls == [("光线折射", [s["excerpt"] for s in pool["sources"] + pool["extra"]])]
        mandatory = {"source_ids": [sid]}
        fixed = preview(selection=mandatory).json()
        assert all(s["fixed"] for s in fixed["sources"])
        result = preview(fixed["ticket"], confirmed=True, selection=mandatory).json()
        assert result["comparison"] == {"selected": [0, 1], "gained": [], "lost": []}
        token = preview().json()["ticket"]
        with ws.lease() as store, store.transaction(write=True) as conn:
            conn.execute("UPDATE sources SET version=2 WHERE id=?", (sid,))
            conn.execute("UPDATE source_chunks SET source_version=2 WHERE source_id=?", (sid,))
        assert preview(token, confirmed=True).status_code == 409 and len(calls) == 2


def test_chapter_preview_round_robin_group_lock_and_full_cost():
    from backend.workspace.forge.grounding import CourseEvidenceBundle, GroundingBudget
    from backend.workspace.forge.preview_candidates import CandidateTrace

    trace = CandidateTrace(True)
    chunks = []
    snapshot = {"sources": [], "versions": {"a": 1, "b": 2}}
    for sid in ("a", "b"):
        texts = ["例题" + sid, "续：" + sid, "可替换" + sid, "长" * 600 + sid, "另题" + sid,
                 "证明：不可拆" + sid] + [f"材料{sid}{i}" for i in range(50)]
        rows = [dict(id=f"{sid}{n}", text=text, locator_json=json.dumps({"kind": "pdf", "page": n + 1}))
                for n, text in enumerate(texts)]
        trace.ranked(sid, sid, rows, rows, 3, 500, 1000)
        for row in rows[:3]:
            key, chunk = trace._item(sid, sid, row)
            trace.selected.append(key)
            chunks.append(chunk)
            snapshot["sources"].append({"id": sid})
    bundle = CourseEvidenceBundle("nb", "课", "default", 10, ["a", "b"], ["a", "b"], [],
                                  chunks, [], False, "")
    trace.bind(bundle, GroundingBudget(6, 1200, None, "test"), {}, "", "")
    assert trace.prepare(snapshot, False) is None
    assert len(trace.pool) == 80 and trace.fixed == [0, 1, 3, 4]
    assert [c.source_id for _, c in trace.pool[6:]] == ["a", "b"] * 37
    assert not any(c.text.startswith(("另题", "证明")) for _, c in trace.pool)
    # Even though the first extra documents have short previews, their full
    # passages exceed the file allowance. Preserve both pairs and take the next two.
    result = trace.compare(list(range(6, 80)) + list(range(6)))
    assert result["selected"] == [0, 1, 3, 4, 8, 9]
    trace.selected = ["repeat"] * 81
    assert "80" in trace.prepare({}, False)
