"""Isolated live-model verification script for V2-4 Phase D Task 9 & Phase E latency/pedagogy checks.

Reads configured Provider Hub credentials READ-ONLY in memory from the local ExamNotebook
workspace (default: enabled deepseek-flash only), spins up a completely isolated temporary
workspace directory, runs all 10 multi-source retrieval scenarios + Pedagogy Kernel + hot-start
first-token latency benchmarks, prints structured metrics (NEVER printing API keys), and cleans
up the temporary directory automatically.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import statistics
import sys
import tempfile
import time
import uuid
from dataclasses import dataclass, field
from contextlib import closing
import sqlite3
from pathlib import Path
from typing import Any

# Ensure repo root is importable when invoked as `python scripts/verify_v2_4_live_retrieval.py`
REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


WRITE_HEADERS = {"Origin": "http://127.0.0.1", "X-ExamNotebook-Action": "workspace"}


@dataclass(frozen=True)
class LiveCred:
    preset_id: str
    name: str
    base_url: str
    api_key: str = field(repr=False)
    model_id: str
    model: dict[str, Any]


def _load_daily_credentials_readonly(requested: dict[str, str] | None = None) -> dict[str, LiveCred]:
    """Match enabled models exactly. Never initialize or migrate the daily database."""
    from backend.workspace.db import _default_config_root
    from backend.workspace.providers.registry import get_provider_runtime

    if requested is None:
        requested = {"deepseek": "deepseek-flash"}
    root = _default_config_root()
    location = root / "workspace-location.json"
    data = Path(os.environ.get("EXAMNOTEBOOK_DATA_DIR", "").strip() or root / "workspace")
    if location.exists():
        data = Path(json.loads(location.read_text(encoding="utf-8"))["path"])
    db = data / "workspace.sqlite3"
    if not db.is_absolute() or not db.is_file():
        return {}

    creds: dict[str, LiveCred] = {}
    with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        for preset, model_id in requested.items():
            rows = conn.execute(
                "SELECT id FROM provider_configs WHERE enabled=1 AND preset_id=?",
                (preset,),
            ).fetchall()
            if len(rows) != 1:
                return {}
            rt = get_provider_runtime(conn, rows[0]["id"])
            model = rt.find_model(model_id)
            if not rt.api_key or not model or not model.enabled or "chat" not in model.slots:
                return {}
            creds[preset] = LiveCred(preset, rt.name, rt.base_url, rt.api_key, model.id, model.model_dump())
    return creds


def _build_textbook_markdown() -> str:
    """Build a >65KB structured 12-chapter textbook with >90 sections matching《数据库系统概论》."""
    blocks: list[str] = ["# 数据库系统概论（第6版）完整教材\n"]
    special: dict[int, list[tuple[str, str]]] = {
        1: [
            ("1.1 数据库系统概述", "数据、数据库、数据库管理系统 DBMS 与数据库系统的基本定义与特点。"),
            ("1.5 数据库系统的组成", "数据库系统由硬件平台及数据库、软件（DBMS、操作系统、应用开发工具）、人员（DBA、系统分析员、应用程序员、最终用户）组成。"),
        ],
        2: [
            ("2.1 关系数据结构及形式化定义", "域、笛卡尔积、关系、候选码、主码、外码的形式化定义。"),
            ("2.4 关系代数", "传统的集合运算（并、交、差、笛卡尔积）与专门的关系运算（选择、投影、连接、除）。"),
            ("2.5 关系演算", "以数理逻辑谓词演算为基础，包括元组关系演算语言 ALPHA 与域关系演算语言 QBE。"),
        ],
        3: [
            ("3.1 SQL 概述", "SQL 集数据定义 DDL、数据查询、数据操纵 DML 和数据控制 DCL 于一体。"),
            ("3.4 数据查询", "SELECT 语句、连接查询、嵌套查询、集合查询与 GROUP BY/HAVING 聚集统计。"),
        ],
        4: [
            ("4.2 数据库安全性控制", "自主存取控制 DAC（GRANT/REVOKE 含 WITH GRANT OPTION）与强制存取控制 MAC。"),
        ],
        5: [
            ("5.1 实体完整性", "PRIMARY KEY 主码属性不能为空值且必须唯一。"),
            ("5.5 断言", "CREATE ASSERTION 用于声明更具一般性的跨多表或聚集完整性约束。"),
            ("5.6 触发器", "CREATE TRIGGER 定义事件-条件-动作（ECA）规则，支持 BEFORE/AFTER 行级或语句级触发。"),
            ("5.7 完整性约束命名子句与违约处理", "CONSTRAINT 子句命名约束以及 NO ACTION、CASCADE、SET NULL 违约处理策略。"),
        ],
        6: [
            ("6.2.5 BCNF", "关系模式 R∈BCNF 当且仅当每一个非平凡函数依赖 X->Y 的决定因素 X 都包含码。"),
            ("6.2.7 多值依赖", "设 R(U) 是关系模式，X,Y,Z 划分 U，多值依赖 X->->Y 满足对称性、传递性与互补性。"),
            ("6.2.8 4NF", "第四范式（4NF）要求关系模式中不允许存在非平凡且非函数依赖的多值依赖。"),
            ("6.5.4 模式分解的算法", "把关系模式分解为既具有无损连接性又保持函数依赖的 3NF 模式集的合成算法。"),
        ],
        7: [
            ("7.3.3 E-R图向关系模型的转换", "实体型直接转换为关系模式；1:1、1:n、m:n 联系按基数分别合并或独立建表。"),
            ("7.3.4 数据模型的优化", "确定数据依赖、消除冗余联系、进行水平分解或垂直分解以提升查询效率。"),
        ],
        8: [
            ("8.1 嵌入式SQL", "游标 CURSOR 机制解决集合操作与主语言单记录处理的阻抗失配。"),
        ],
        9: [
            ("9.2.3 代数优化启发式规则", "选择运算尽可能先做、把投影运算和选择运算同时进行以减少中间结果规模。"),
        ],
        10: [
            ("10.4.2 基于日志的恢复策略", "先写日志 WAL 原则，利用 UNDO 撤销未提交事务与 REDO 重做已提交事务。"),
        ],
        11: [
            ("11.3.2 两段锁协议 2PL", "扩展阶段只申请锁不释放锁，收缩阶段只释放锁不申请锁，是调度冲突可串行化的充分条件。"),
            ("11.6.3 封锁粒度与意向锁", "IS、IX、SIX 意向锁避免多粒度加锁时自顶向下逐层扫描，提高并发检测效率。"),
        ],
        12: [
            ("12.2.4 分布式两阶段提交 2PC", "阶段一协调者发起准备投票，阶段二根据全员投票结果统一提交或中止。"),
        ],
    }

    for ch in range(1, 13):
        blocks.append(f"\n# 第{ch}章 数据库系统核心章节{ch}\n本章系统阐述第{ch}章的核心原理与工程实践。\n")
        for title, body in special.get(ch, []):
            prefix = "###" if title.count(".") >= 2 else "##"
            blocks.append(
                f"\n{prefix} {title}\n{body}\n"
                + ("本节围绕关系数据库理论体系展开形式化证明、例题演示与边界条件说明。" * 18)
                + "\n"
            )
        for extra in range(1, 6):
            blocks.append(
                f"\n## {ch}.{extra + 10} 扩展专题{ch}_{extra}\n"
                f"第{ch}章扩展专题{extra}讨论工程案例、索引存储结构与性能权衡。\n"
                + ("关系数据库系统实验与习题讲解细节补充。" * 18)
                + "\n"
            )
    return "\n".join(blocks)


def _wait_ready(client: Any, nb_id: str, source_ids: list[str]) -> None:
    for sid in source_ids:
        for _ in range(120):
            rows = client.get(f"/api/v1/notebooks/{nb_id}/sources").json()
            cur = next((s for s in rows if s["id"] == sid), None)
            if cur and cur["index_status"] == "ready":
                break
            time.sleep(0.05)
        else:
            raise RuntimeError(f"Source {sid} did not become ready")


def _parse_sse_completed(sse_text: str) -> tuple[dict[str, Any] | None, str | None]:
    """Extract completed payload or error event from SSE response body."""
    event_name = None
    completed = None
    err = None
    for raw_line in sse_text.splitlines():
        line = raw_line.strip()
        if line.startswith("event:"):
            event_name = line.split(":", 1)[1].strip()
        elif line.startswith("data:"):
            data_str = line.split(":", 1)[1].strip()
            try:
                payload = json.loads(data_str)
            except ValueError:
                continue
            if event_name == "completed":
                completed = payload
            elif event_name == "error":
                err = f"{payload.get('code')}: {payload.get('message')}"
    return completed, err


def _run_turn(
    client: Any,
    nb_id: str,
    conv_id: str,
    *,
    provider_id: str,
    recipient_revision: str,
    model_id: str,
    question: str,
    mode: str,
    selected_source_ids: list[str],
    pin_source_ids: list[str] | None = None,
    turn_intent: str | None = None,
) -> tuple[dict[str, Any] | None, str | None, float]:
    t0 = time.perf_counter()
    body: dict[str, Any] = {
        "run_id": str(uuid.uuid4()),
        "question": question,
        "mode": mode,
        "selected_source_ids": selected_source_ids,
        "provider": "hub",
        "provider_id": provider_id,
        "recipients": dict(primary=recipient_revision, backup=None, vision=None),
        "model": model_id,
        "response_format": "v4",
    }
    if pin_source_ids:
        body["pin_source_ids"] = pin_source_ids
    if turn_intent:
        body["turn_intent"] = turn_intent

    resp = client.post(
        f"/api/v1/notebooks/{nb_id}/conversations/{conv_id}/turns",
        headers=WRITE_HEADERS,
        json=body,
        timeout=120.0,
    )
    elapsed_ms = round((time.perf_counter() - t0) * 1000, 1)
    if resp.status_code != 200:
        return None, f"HTTP {resp.status_code}: {resp.text[:240]}", elapsed_ms
    completed, err = _parse_sse_completed(resp.text)
    if err:
        return None, err, elapsed_ms
    if not completed:
        return None, f"No completed event in SSE ({len(resp.text)} chars)", elapsed_ms
    msgs = completed.get("messages") or []
    asst = next((m for m in msgs if m.get("role") == "assistant"), None)
    return asst, None, elapsed_ms


def main() -> int:
    parser = argparse.ArgumentParser(description="Run V2-4 isolated live-model 10-scenario verification.")
    parser.add_argument("--zhipu-model", default="", help="Opt in to this enabled Zhipu GLM model.")
    parser.add_argument("--deepseek-model", default="", help="Select this enabled DeepSeek model (default if no options: deepseek-flash).")
    parser.add_argument("--json-out", default="", help="Optional path to save structured JSON report.")
    args = parser.parse_args()

    requested = {}
    if args.zhipu_model:
        requested["zhipu_coding"] = args.zhipu_model
    if args.deepseek_model:
        requested["deepseek"] = args.deepseek_model
    creds = _load_daily_credentials_readonly(requested or None)
    if not creds:
        print("ERROR: Each requested chat model (default deepseek-flash) must be enabled "
              "on one unambiguous configured provider. No requests sent.", file=sys.stderr)
        return 2

    primary_key = "zhipu_coding" if "zhipu_coding" in creds else "deepseek"
    secondary_key = "deepseek" if primary_key == "zhipu_coding" and "deepseek" in creds else None

    tmp_root = Path(tempfile.mkdtemp(prefix="examnotebook_v24_live_"))
    try:
        os.environ["EXAMNOTEBOOK_DATA_DIR"] = str(tmp_root / "data")
        os.environ["EXAMNOTEBOOK_CONFIG_DIR"] = str(tmp_root / "config")
        os.environ["EXAMNOTEBOOK_DISABLE_LOCAL_EMBEDDINGS"] = "1"

        from fastapi.testclient import TestClient
        from backend.app import app as fastapi_app

        report: dict[str, Any] = {
            "primary_provider": {
                "preset": creds[primary_key].preset_id,
                "name": creds[primary_key].name,
                "model": creds[primary_key].model_id,
            },
            "secondary_provider": (
                {
                    "preset": creds[secondary_key].preset_id,
                    "name": creds[secondary_key].name,
                    "model": creds[secondary_key].model_id,
                }
                if secondary_key
                else None
            ),
            "scenarios": [],
            "pedagogy_checks": [],
            "latency_benchmarks": {},
        }

        with TestClient(fastapi_app, base_url="http://127.0.0.1") as client:
            prov_ids: dict[str, str] = {}
            revisions: dict[str, str] = {}
            for key, cred in creds.items():
                r = client.post(
                    "/api/v1/providers",
                    headers=WRITE_HEADERS,
                    json={
                        "preset_id": cred.preset_id,
                        "name": cred.name,
                        "base_url": cred.base_url,
                        "api_key": cred.api_key,
                        "models": [cred.model],
                        "enabled": True,
                    },
                )
                assert r.status_code in (200, 201), f"Failed creating isolated provider {key}: {r.text}"
                prov_ids[key] = r.json()["id"]
                revisions[key] = r.json()["recipient_revision"]

            nb_db = client.post("/api/v1/notebooks", headers=WRITE_HEADERS, json={"title": "数据库系统_V24实测"}).json()
            nb_os = client.post("/api/v1/notebooks", headers=WRITE_HEADERS, json={"title": "操作系统_隔离对照"}).json()

            # Upload 11+ realistic files into nb_db
            syllabus_md = (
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
            textbook_md = _build_textbook_markdown()
            hand_note_txt = "课堂速记：老师强调事务 ACID 四大特性和两段锁 2PL 必考，第 6 章 4NF 不考大题。"
            score_csv = "题型,分值,重点章节\n单选,10,1-7及11-12章\nSQL命令,20,第3章\n规范化分解,20,第6章\n"
            past_exam_md = (
                "# 历年真题汇编\n"
                "2024 期末真题：给定关系模式 R(S, T, J)，函数依赖集 F={S->T, T->J}，判断其属于第几范式并说明 BCNF 与 3NF 的区别；"
                "同时简述 GRANT WITH GRANT OPTION 级联回收规则。\n"
                + ("真题解析与采分点详细批注。" * 120)
            )
            ppt_files = [
                ("第1章绪论.md", "# 第1章 绪论课件\n三级模式两层映像与 1.5 数据库系统的组成。\n" + ("第1章课件讲解。" * 150)),
                ("第2章关系模型.md", "# 第2章 关系模型课件\n关系代数除运算与 2.5 关系演算（ALPHA/QBE）。\n" + ("第2章课件讲解。" * 150)),
                ("第3章SQL语言.md", "# 第3章 SQL 课件\nSELECT 嵌套查询、EXISTS 与视图更新。\n" + ("第3章课件讲解。" * 150)),
                ("第4章数据库安全性.md", "# 第4章 安全性课件\nDAC 存取控制：GRANT WITH GRANT OPTION 级联回收与角色权限管理。\n" + ("第4章课件讲解。" * 150)),
                ("第5章数据库完整性.md", "# 第5章 完整性课件\n5.5 断言 CREATE ASSERTION 与 5.6 触发器 ECA 规则。\n" + ("第5章课件讲解。" * 150)),
                ("第6章关系数据理论.md", "# 第6章 规范化课件\n老师口诀：BCNF 彻底消除主属性对候选码的部分和传递依赖；另含 6.2.7 多值依赖、6.2.8 4NF。\n" + ("第6章课件讲解。" * 150)),
                ("第7章数据库设计.md", "# 第7章 设计课件\n7.3.3 E-R图向关系模型转换与 7.3.4 数据模型优化。\n" + ("第7章课件讲解。" * 150)),
            ]

            src_ids: dict[str, str] = {}
            uploads: list[tuple[str, str, str, str]] = [
                ("syllabus", "《数据库系统》期末考试题型及范围.md", syllabus_md, "text/markdown"),
                ("book", "数据库系统概论(第6版).md", textbook_md, "text/markdown"),
                ("note", "手写课堂速记.txt", hand_note_txt, "text/plain"),
                ("csv", "分值分布表.csv", score_csv, "text/csv"),
                ("exam", "历年真题汇编.md", past_exam_md, "text/markdown"),
            ]
            for idx, (fname, content) in enumerate(ppt_files, start=1):
                uploads.append((f"ppt{idx}", fname, content, "text/markdown"))

            for key, fname, content, mime in uploads:
                r = client.post(
                    f"/api/v1/notebooks/{nb_db['id']}/sources",
                    headers=WRITE_HEADERS,
                    files={"file": (fname, content.encode("utf-8"), mime)},
                )
                assert r.status_code in (200, 201), f"Upload {fname} failed: {r.text}"
                src_ids[key] = r.json()["id"]

            src_os = client.post(
                f"/api/v1/notebooks/{nb_os['id']}/sources",
                headers=WRITE_HEADERS,
                files={"file": ("os_sched.md", ("# 进程调度\nSJF 与 MLFQ 调度算法。\n" + ("OS讲解。" * 120)).encode("utf-8"), "text/markdown")},
            ).json()

            _wait_ready(client, nb_db["id"], list(src_ids.values()))
            _wait_ready(client, nb_os["id"], [src_os["id"]])

            all_db_ids = list(src_ids.values())
            p_id = prov_ids[primary_key]
            p_model = creds[primary_key].model_id

            def _new_conv(title: str, nb_id: str = nb_db["id"]) -> str:
                return client.post(
                    f"/api/v1/notebooks/{nb_id}/conversations",
                    headers=WRITE_HEADERS,
                    json={"title": title},
                ).json()["id"]

            # ---- Run all 10 live retrieval scenarios on the selected primary model ----
            def _record(sid: str, title: str, passed: bool, detail: str, ms: float, trace: dict[str, Any] | None = None) -> None:
                entry = {
                    "id": sid,
                    "title": title,
                    "passed": passed,
                    "elapsed_ms": ms,
                    "detail": detail,
                    "strategy": trace.get("strategy") if trace else None,
                    "read_count": len(trace.get("read_sources", [])) if trace else None,
                    "second_hop": trace.get("second_hop_triggered") if trace else None,
                }
                report["scenarios"].append(entry)
                status = "PASS" if passed else "FAIL"
                print(f"[{status}] {sid} {title} ({ms:.0f}ms) -> {detail}", flush=True)

            # S1: 557B syllabus + big textbook + 7 PPTs two-hop
            c1 = _new_conv("S1_考纲二跳")
            asst, err, ms = _run_turn(
                client, nb_db["id"], c1,
                provider_id=p_id, recipient_revision=revisions[primary_key], model_id=p_model,
                question="这门课是数据库系统，我上传了一些课件、教材和期末题型说明。期末不考的一些章节，具体是哪些内容？请逐条列出对应章节标题。",
                mode="sources_only", selected_source_ids=all_db_ids,
            )
            if asst:
                raw = asst["content_json"]["raw_text"]
                trace = asst["content_json"].get("retrieval_trace") or {}
                expected_hits = [k for k in ("1.5", "2.5", "5.5", "5.6", "5.7", "6.2.7", "6.2.8", "6.5.4", "7.3.3", "7.3.4") if k in raw]
                concept_hits = [k for k in ("断言", "触发器", "多值依赖", "4NF", "优化") if k in raw]
                ok = len(expected_hits) >= 9 and len(concept_hits) >= 4 and len(asst["content_json"].get("citations", [])) >= 1
                _record("S1", "考纲小文件×大教材×多课件两跳", ok, f"matched_secs={len(expected_hits)}/10, concepts={len(concept_hits)}/5, cites={len(asst['content_json'].get('citations', []))}", ms, trace)
            else:
                _record("S1", "考纲小文件×大教材×多课件两跳", False, f"error={err}", ms)

            # S2: Deep late-chapter 3rd-level subsections
            c2 = _new_conv("S2_后半本三级小节")
            asst, err, ms = _run_turn(
                client, nb_db["id"], c2,
                provider_id=p_id, recipient_revision=revisions[primary_key], model_id=p_model,
                question="教材后半本 11.6.3 封锁粒度与意向锁、12.2.4 分布式两阶段提交 2PC 具体讲了什么？",
                mode="sources_only", selected_source_ids=[src_ids["book"], src_ids["syllabus"], src_ids["ppt6"]],
            )
            if asst:
                raw = asst["content_json"]["raw_text"]
                ok = ("意向锁" in raw or "IS" in raw) and ("两阶段提交" in raw or "2PC" in raw) and len(asst["content_json"].get("citations", [])) >= 1
                _record("S2", "大教材后半本深层三级小节", ok, f"cites={len(asst['content_json'].get('citations', []))}, snippet={raw[:80]!r}", ms, asst["content_json"].get("retrieval_trace"))
            else:
                _record("S2", "大教材后半本深层三级小节", False, f"error={err}", ms)

            # S3: Untitled txt + CSV mixed with giant textbook
            c3 = _new_conv("S3_无标题短文件与表格")
            asst, err, ms = _run_turn(
                client, nb_db["id"], c3,
                provider_id=p_id, recipient_revision=revisions[primary_key], model_id=p_model,
                question="手写课堂速记和分值分布表里强调了哪些必考点和分值？",
                mode="sources_only", selected_source_ids=[src_ids["book"], src_ids["note"], src_ids["csv"]],
            )
            if asst:
                raw = asst["content_json"]["raw_text"]
                trace = asst["content_json"].get("retrieval_trace") or {}
                ok = ("ACID" in raw or "2PL" in raw) and ("20" in raw or "SQL" in raw) and (src_ids["note"] in trace.get("pinned_source_ids", []))
                _record("S3", "无标题纯文本/CSV混选大教材保底直读", ok, f"pinned={len(trace.get('pinned_source_ids', []))}, cites={len(asst['content_json'].get('citations', []))}", ms, trace)
            else:
                _record("S3", "无标题纯文本/CSV混选大教材保底直读", False, f"error={err}", ms)

            # S4: Multi-source concept comparison (textbook + PPT + exam)
            c4 = _new_conv("S4_多源概念对比")
            asst, err, ms = _run_turn(
                client, nb_db["id"], c4,
                provider_id=p_id, recipient_revision=revisions[primary_key], model_id=p_model,
                question="请对比教材、第6章规范化课件和历年真题中对 BCNF 与 3NF 区别的讲法。",
                mode="sources_only", selected_source_ids=[src_ids["book"], src_ids["ppt6"], src_ids["exam"]],
            )
            if asst:
                trace = asst["content_json"].get("retrieval_trace") or {}
                read_sids = {s["source_id"] for s in trace.get("read_sources", [])}
                ok = len(read_sids) == 3 and ("BCNF" in asst["content_json"]["raw_text"])
                _record("S4", "教材/课件/真题多源对比防垄断", ok, f"read_sources={len(read_sids)}/3, cites={len(asst['content_json'].get('citations', []))}", ms, trace)
            else:
                _record("S4", "教材/课件/真题多源对比防垄断", False, f"error={err}", ms)

            # S5: Colloquial phrasing (mixed mode since local embeddings disabled in this fast script; verify graceful answer)
            c5 = _new_conv("S5_口语化语义提问")
            asst, err, ms = _run_turn(
                client, nb_db["id"], c5,
                provider_id=p_id, recipient_revision=revisions[primary_key], model_id=p_model,
                question="两个人同时改数据库里同一行账单记录，怎么防止互相覆盖把数据改乱了？",
                mode="mixed", selected_source_ids=[src_ids["book"], src_ids["ppt4"], src_ids["ppt5"]],
            )
            if asst:
                raw = asst["content_json"]["raw_text"]
                ok = any(k in raw for k in ("锁", "并发", "2PL", "事务", "隔离"))
                _record("S5", "口语化提问（混合模式+检索协同）", ok, f"cites={len(asst['content_json'].get('citations', []))}, len={len(raw)}", ms, asst["content_json"].get("retrieval_trace"))
            else:
                _record("S5", "口语化提问（混合模式+检索协同）", False, f"error={err}", ms)

            # S6: Named file / chapter targeted query
            c6 = _new_conv("S6_点名文件定向检索")
            asst, err, ms = _run_turn(
                client, nb_db["id"], c6,
                provider_id=p_id, recipient_revision=revisions[primary_key], model_id=p_model,
                question="第4章数据库安全性.md 这份课件里关于 GRANT 级联回收和角色权限怎么讲的？",
                mode="sources_only", selected_source_ids=all_db_ids,
            )
            if asst:
                raw = asst["content_json"]["raw_text"]
                trace = asst["content_json"].get("retrieval_trace") or {}
                read_sids = {s["source_id"] for s in trace.get("read_sources", [])}
                ok = (src_ids["ppt4"] in read_sids) and ("GRANT" in raw)
                _record("S6", "点名资料/章节强加权定向查询", ok, f"ppt4_read={src_ids['ppt4'] in read_sids}, cites={len(asst['content_json'].get('citations', []))}", ms, trace)
            else:
                _record("S6", "点名资料/章节强加权定向查询", False, f"error={err}", ms)

            # S7: Whole-course overview & exam framework
            c7 = _new_conv("S7_整课总览")
            asst, err, ms = _run_turn(
                client, nb_db["id"], c7,
                provider_id=p_id, recipient_revision=revisions[primary_key], model_id=p_model,
                question="帮我总览这门数据库系统课的所有已选资料框架，以及期末主要题型和分值分布。",
                mode="sources_only", selected_source_ids=all_db_ids,
            )
            if asst:
                raw = asst["content_json"]["raw_text"]
                trace = asst["content_json"].get("retrieval_trace") or {}
                ok = len(trace.get("read_sources", [])) >= 4 and ("SQL" in raw) and ("单选" in raw or "20" in raw)
                _record("S7", "整课框架总览与档案袋均衡覆盖", ok, f"read_sources={len(trace.get('read_sources', []))}/12, cites={len(asst['content_json'].get('citations', []))}", ms, trace)
            else:
                _record("S7", "整课框架总览与档案袋均衡覆盖", False, f"error={err}", ms)

            # S8: Multi-turn follow-up + dynamically swapping selected_source_ids
            c8 = _new_conv("S8_追问换选源")
            a8_1, err8_1, ms1 = _run_turn(
                client, nb_db["id"], c8,
                provider_id=p_id, recipient_revision=revisions[primary_key], model_id=p_model,
                question="先简要说明第4章数据库安全性里的 DAC 存取控制。",
                mode="sources_only", selected_source_ids=[src_ids["ppt4"]],
            )
            a8_2, err8_2, ms2 = _run_turn(
                client, nb_db["id"], c8,
                provider_id=p_id, recipient_revision=revisions[primary_key], model_id=p_model,
                question="那现在换成这份新选的资料，继续讲讲它里面的触发器 ECA 规则。",
                mode="sources_only", selected_source_ids=[src_ids["ppt5"]],
            )
            if a8_1 and a8_2:
                trace2 = a8_2["content_json"].get("retrieval_trace") or {}
                read2 = {s["source_id"] for s in trace2.get("read_sources", [])}
                ok = read2 == {src_ids["ppt5"]} and ("ECA" in a8_2["content_json"]["raw_text"] or "触发器" in a8_2["content_json"]["raw_text"])
                _record("S8", "多轮追问指代+动态换选源严格隔离", ok, f"turn2_read_only_ppt5={read2 == {src_ids['ppt5']}}", ms1 + ms2, trace2)
            else:
                _record("S8", "多轮追问指代+动态换选源严格隔离", False, f"err1={err8_1}, err2={err8_2}", ms1 + ms2)

            # S9: Strict negative (answer absent from selected sources) in sources_only & mixed
            c9 = _new_conv("S9_严格负例")
            a9_s, err9_s, ms9_s = _run_turn(
                client, nb_db["id"], c9,
                provider_id=p_id, recipient_revision=revisions[primary_key], model_id=p_model,
                question="请推导量子力学薛定谔方程的波函数坍缩过程。",
                mode="sources_only", selected_source_ids=[src_ids["book"]],
            )
            a9_m, err9_m, ms9_m = _run_turn(
                client, nb_db["id"], c9,
                provider_id=p_id, recipient_revision=revisions[primary_key], model_id=p_model,
                question="请简述量子力学薛定谔方程的物理含义。",
                mode="mixed", selected_source_ids=[src_ids["book"]],
            )
            if a9_s and a9_m:
                cites_s = a9_s["content_json"].get("citations", [])
                cites_m = a9_m["content_json"].get("citations", [])
                ok = (
                    "没有找到足够依据" in a9_s["content_json"]["raw_text"]
                    and len(cites_s) == 0
                    and len(cites_m) == 0
                )
                _record("S9", "资料无依据严格负例（sources_only+mixed零编造引用）", ok, f"strict_cites={len(cites_s)}, mixed_cites={len(cites_m)}", ms9_s + ms9_m)
            else:
                _record("S9", "资料无依据严格负例", False, f"err_s={err9_s}, err_m={err9_m}", ms9_s + ms9_m)

            # S10: Cross-notebook 404 + edited source re-index + pin_source_ids
            c_os = _new_conv("S10_OS隔离", nb_id=nb_os["id"])
            cross_resp = client.post(
                f"/api/v1/notebooks/{nb_os['id']}/conversations/{c_os}/turns",
                headers=WRITE_HEADERS,
                json={
                    "run_id": str(uuid.uuid4()),
                    "question": "查数据库考纲",
                    "mode": "sources_only",
                    "selected_source_ids": [src_ids["syllabus"]],
                    "provider": "hub",
                    "provider_id": p_id,
                    "recipients": dict(primary=revisions[primary_key], backup=None, vision=None),
                    "model": p_model,
                    "response_format": "v4",
                },
            )
            upd = client.put(
                f"/api/v1/notebooks/{nb_db['id']}/sources/{src_ids['note']}/content",
                headers=WRITE_HEADERS,
                json={"content": "最新修订速记：本次期末新增必考『WAL 先写日志原则与检查点恢复』，删除冗余旧条目。"},
            )
            assert upd.status_code == 200, upd.text
            _wait_ready(client, nb_db["id"], [src_ids["note"]])
            c10 = _new_conv("S10_重索引置顶重答")
            a10, err10, ms10 = _run_turn(
                client, nb_db["id"], c10,
                provider_id=p_id, recipient_revision=revisions[primary_key], model_id=p_model,
                question="最新修订速记里新增了什么必考点？",
                mode="sources_only",
                selected_source_ids=[src_ids["book"], src_ids["note"]],
                pin_source_ids=[src_ids["note"]],
            )
            if a10:
                trace10 = a10["content_json"].get("retrieval_trace") or {}
                raw10 = a10["content_json"]["raw_text"]
                ok = (
                    cross_resp.status_code in (404, 422)
                    and src_ids["note"] in trace10.get("pinned_source_ids", [])
                    and ("WAL" in raw10 or "检查点" in raw10)
                )
                _record("S10", "跨课隔离+改后重索引+一键置顶重答", ok, f"cross_status={cross_resp.status_code}, pinned_ok={src_ids['note'] in trace10.get('pinned_source_ids', [])}", ms10, trace10)
            else:
                _record("S10", "跨课隔离+改后重索引+一键置顶重答", False, f"err={err10}", ms10)

            # ---- Pedagogy Kernel Live Checks (Diagnose fault localization + Scaffold/Boundary) ----
            c_ped = _new_conv("教学内核实测")
            a_diag, err_d, ms_d = _run_turn(
                client, nb_db["id"], c_ped,
                provider_id=p_id, recipient_revision=revisions[primary_key], model_id=p_model,
                question=(
                    "请帮我检查我的解题过程错在哪一步：\n"
                    "题目：求关系模式 R(A,B,C), F={A->B, B->C} 是否满足 3NF。\n"
                    "我的步骤：\n"
                    "第1步：候选码是 A。\n"
                    "第2步：因为 A->B 和 B->C 的左部都不是超码，但 B 是主属性，所以没有传递依赖。\n"
                    "第3步：因此 R 满足 3NF。"
                ),
                mode="free",
                selected_source_ids=[],
                turn_intent="diagnose",
            )
            if a_diag:
                raw_d = a_diag["content_json"]["raw_text"]
                ok_d = ("第2步" in raw_d or "第 2 步" in raw_d or "第二步" in raw_d) and ("非主属性" in raw_d)
                report["pedagogy_checks"].append({"name": "顺思路逐行诊错(diagnose)", "passed": ok_d, "elapsed_ms": ms_d, "snippet": raw_d[:140]})
                print(f"[{'PASS' if ok_d else 'FAIL'}] Pedagogy diagnose ({ms_d:.0f}ms)", flush=True)
            else:
                report["pedagogy_checks"].append({"name": "顺思路逐行诊错(diagnose)", "passed": False, "error": err_d})

            # ---- Hot-Start Plain-Text First-Token Overhead Benchmarks (Zhipu GLM + DeepSeek) ----
            for key in [k for k in (primary_key, secondary_key) if k is not None]:
                c_lat = _new_conv(f"延迟基准_{key}")
                overheads: list[int] = []
                ttfb_list: list[int] = []
                sse_first_list: list[int] = []
                # 1 warm-up + 3 measured hot-start turns
                for trial in range(4):
                    a_lat, err_lat, _ = _run_turn(
                        client, nb_db["id"], c_lat,
                        provider_id=prov_ids[key],
                        recipient_revision=revisions[key],
                        model_id=creds[key].model_id,
                        question=f"请用两句话简明解释数据库事务的原子性（第{trial + 1}次）。",
                        mode="free",
                        selected_source_ids=[],
                    )
                    if a_lat and trial >= 1:
                        timing = a_lat["content_json"].get("timing") or {}
                        ov = timing.get("upstream_to_sse_overhead_ms")
                        if isinstance(ov, int):
                            overheads.append(ov)
                        if isinstance(timing.get("upstream_ttfb_ms"), int):
                            ttfb_list.append(timing["upstream_ttfb_ms"])
                        if isinstance(timing.get("sse_first_delta_ms"), int):
                            sse_first_list.append(timing["sse_first_delta_ms"])
                    elif err_lat:
                        print(f"[WARN] latency trial {trial} on {key}: {err_lat}", flush=True)
                p95_ov = max(overheads) if overheads else None
                report["latency_benchmarks"][key] = {
                    "model": creds[key].model_id,
                    "trials": len(overheads),
                    "upstream_to_sse_overhead_ms": overheads,
                    "overhead_max_ms": p95_ov,
                    "overhead_median_ms": statistics.median(overheads) if overheads else None,
                    "upstream_ttfb_ms": ttfb_list,
                    "sse_first_delta_ms": sse_first_list,
                    "meets_300ms_target": (p95_ov is not None and p95_ov <= 300),
                }
                print(
                    f"[LATENCY] {key} ({creds[key].model_id}): overhead_ms={overheads} (max={p95_ov}ms, <=300ms={p95_ov is not None and p95_ov <= 300}), sse_first_ms={sse_first_list}",
                    flush=True,
                )

            # Secondary provider cross-check on Scenario 1 (DeepSeek) if configured
            if secondary_key:
                c_ds = _new_conv("S1_DeepSeek交叉实测")
                a_ds, err_ds, ms_ds = _run_turn(
                    client, nb_db["id"], c_ds,
                    provider_id=prov_ids[secondary_key],
                    recipient_revision=revisions[secondary_key],
                    model_id=creds[secondary_key].model_id,
                    question="这门课是数据库系统，请根据期末题型说明和教材，逐条列出第1-7章期末不考的小节号及对应标题。",
                    mode="sources_only",
                    selected_source_ids=all_db_ids,
                )
                if a_ds:
                    raw_ds = a_ds["content_json"]["raw_text"]
                    hits = [k for k in ("1.5", "2.5", "5.5", "5.6", "5.7", "6.2.7", "6.2.8", "6.5.4", "7.3.3", "7.3.4") if k in raw_ds]
                    ok_ds = len(hits) >= 9 and len(a_ds["content_json"].get("citations", [])) >= 1
                    report["secondary_s1_check"] = {
                        "provider": secondary_key,
                        "model": creds[secondary_key].model_id,
                        "passed": ok_ds,
                        "matched_secs": len(hits),
                        "elapsed_ms": ms_ds,
                    }
                    print(f"[{'PASS' if ok_ds else 'FAIL'}] Secondary ({secondary_key}/{creds[secondary_key].model_id}) S1 matched={len(hits)}/10 ({ms_ds:.0f}ms)", flush=True)
                else:
                    report["secondary_s1_check"] = {"provider": secondary_key, "passed": False, "error": err_ds}

        passed_count = sum(1 for s in report["scenarios"] if s["passed"])
        total_count = len(report["scenarios"])
        report["summary"] = {"scenarios_passed": passed_count, "scenarios_total": total_count}
        print(f"\n=== SUMMARY: {passed_count}/{total_count} live retrieval scenarios passed ===", flush=True)
        if args.json_out:
            Path(args.json_out).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        return 0 if passed_count == total_count else 1
    finally:
        shutil.rmtree(tmp_root, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
