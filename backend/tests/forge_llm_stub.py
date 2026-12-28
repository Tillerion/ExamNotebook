"""Deterministic LLM runtime stub for Forge unit tests (never used in production)."""

from __future__ import annotations

import json
import re
from types import SimpleNamespace
from typing import Any

from backend.workspace.forge import (
    content_service,
    exam_service,
    flashcard_service,
    jobs,
    llm_bridge,
    quiz_service,
)
from backend.workspace.forge.llm_bridge import ForgeLLMResult, ForgeRuntimeTarget


def _build_stub_quiz(user_prompt: str) -> str:
    def _cnt(key: str) -> int:
        m = re.search(rf"{key}\s*:\s*(\d+)", user_prompt)
        return int(m.group(1)) if m else 0

    batch = re.search(r"本套已收录 (\d+) 题", user_prompt)
    offset = int(batch[1]) if batch else 0
    sc = _cnt("single_choice")
    mc = _cnt("multiple_choice")
    tf = _cnt("true_false")
    fb = _cnt("fill_blank")
    sa = _cnt("short_answer")
    if sc + mc + tf + fb + sa == 0:
        sc, mc, tf, fb = 2, 1, 1, 1
    qs: list[dict[str, Any]] = []
    for i in range(sc):
        qs.append(
            {
                "type": "single_choice",
                "stem": f"关于香农采样定理，满足无失真恢复条件的是（第 {offset + i + 1} 题）：",
                "options": [
                    r"A. $f_s > 2 f_m$",
                    r"B. $f_s = f_m$",
                    r"C. $f_s < \dfrac{1}{2} f_m$",
                    r"D. $f_s = 0$",
                ],
                "answer": "A",
                "explanation": r"采样频率须严格满足 $f_s > 2f_m$，否则会产生频谱混叠。",
                "knowledge_point": "香农采样定理",
                "hint": "比较采样频率与被采信号频带的边界。",
                "source_citation": "课程讲义",
            }
        )
    for i in range(mc):
        qs.append(
            {
                "type": "multiple_choice",
                "stem": f"下列关于 LTI 系统与卷积性质的表述正确的有（第 {offset + i + 1} 题）：",
                "options": [
                    "A. 卷积运算满足交换律与结合律",
                    "B. 因果稳定系统收敛域包含虚轴",
                    "C. 任何离散系统均无频谱泄漏",
                    "D. 采样率低于奈奎斯特率仍可完全恢复",
                ],
                "answer": ["A", "B"],
                "explanation": "LTI 系统卷积满足交换律、结合律与分配律，且因果稳定系统 ROC 包含虚轴。",
                "knowledge_point": "LTI 系统与 ROC",
                "hint": "分别检查时域运算规则和复频域的判据。",
                "source_citation": "课程讲义",
            }
        )
    for i in range(tf):
        qs.append(
            {
                "type": "true_false",
                "stem": f"因果稳定系统的拉普拉斯变换收敛域必须包含虚轴（第 {offset + i + 1} 题）。",
                "options": ["正确", "错误"],
                "answer": True,
                "explanation": "因果稳定系统全部极点位于左半平面，收敛域包含虚轴。",
                "knowledge_point": "收敛域稳定性",
                "hint": "想想稳定性需要对哪些频率有定义。",
                "source_citation": "课程讲义",
            }
        )
    for i in range(fb):
        qs.append(
            {
                "type": "fill_blank",
                "stem": f"带限信号无失真恢复要求采样频率严格大于最高频率的 ______ 倍（第 {offset + i + 1} 题）。",
                "options": [],
                "answer": "两",
                "explanation": "由香农采样定理知 $f_s > 2f_m$。",
                "knowledge_point": "采样频率下界",
                "hint": "画出频域副本，想一想何时首次重叠。",
                "source_citation": "课程讲义",
            }
        )
    for i in range(sa):
        qs.append({"type": "short_answer", "stem": f"解释混叠现象（{offset + i + 1}）。",
                   "options": [], "answer": "频谱副本重叠", "explanation": "采样率过低时不同频率不可分辨。"})
    return json.dumps({"questions": qs}, ensure_ascii=False)


def _build_stub_flashcards(user_prompt: str) -> str:
    m = re.search(r"生成\s*(\d+)\s*张", user_prompt)
    count = int(m.group(1)) if m else 4
    offset = re.search(r"已生成 (\d+) 张", user_prompt)
    first = int(offset.group(1)) if offset else 0
    want_qa = "qa" in user_prompt
    want_cloze = "cloze" in user_prompt
    cards: list[dict[str, Any]] = []
    for i in range(first, first + count):
        if want_cloze and (not want_qa or i % 2 == 1):
            cards.append(
                {
                    "card_type": "cloze",
                    "front": f"香农采样定理要求采样率满足 {{{{c1::$f_s > 2 f_m$}}}} 以避免混叠（卡 {i + 1}）。",
                    "back": r"当 $f_s \le 2f_m$ 时频谱发生重叠。",
                    "hint": "从频谱移动后的边缘位置入手。",
                    "source_citation": "课程讲义",
                    "tags": ["采样定理"],
                }
            )
        else:
            cards.append(
                {
                    "card_type": "qa",
                    "front": f"因果稳定系统 ROC 的判定条件？（卡 {i + 1}）",
                    "back": r"收敛域为右半平面且包含虚轴（$\operatorname{Re}(s)=0$）。",
                    "hint": "分别从因果和绝对可积两个条件想。",
                    "source_citation": "课程讲义",
                    "tags": ["拉普拉斯变换"],
                }
            )
    return json.dumps({"cards": cards}, ensure_ascii=False)


def _build_stub_exam(system_instructions: str, user_prompt: str) -> str:
    combined = system_instructions + "\n" + user_prompt
    is_teacher = "教师解析版" in combined or "teacher_annotated" in combined
    is_standard = "全真" in combined or "姓名" in combined or "standard" in combined
    header = (
        "# 模拟试卷\n\n"
        "> 姓名：____________　学号：____________　班级：____________　成绩：______\n\n"
        "| 题号 | 一 | 二 | 三 | 四 | 总分 |\n| --- | --- | --- | --- | --- | --- |\n| 得分 | | | | | |\n\n"
        if is_standard
        else "# 模拟训练卷\n\n"
    )
    sections = [
        ("一、单项选择题（共 2 题，10 分）", [
            ("满足无失真采样的条件是（　）。\nA. $f_s > 2f_m$\nB. $f_s = \\dfrac{1}{2}f_m$", "A", "依据采样定理，采样频率须大于最高频率的两倍。"),
            ("离散序列中单位冲激在何处非零？\nA. 原点\nB. 所有点", "A", "单位冲激仅在零点取一。"),
        ]),
        ("二、填空题（共 2 题，10 分）", [
            ("采样周期为 0.1 秒时，采样率为 ____ Hz。", "10", "采样率为采样周期的倒数。"),
            ("长度为 8 的 DFT 输出 ____ 个系数。", "8", "DFT 的输入与输出维数相同。"),
        ]),
        ("三、计算题（40 分）", [
            ("已知带限信号最高频率为 $f_m$，计算奈奎斯特采样间隔。", "$T_s = \\dfrac{1}{2f_m}$", "取奈奎斯特频率的倒数。"),
        ]),
    ]
    if "综合论述题" in user_prompt:
        sections.append(("四、综合论述题（40 分）", [
            ("结合课程资料论述离散傅里叶变换截断导致的频谱泄漏及加窗抑制方法。", "采用平滑窗。", "通过降低旁瓣减少频谱泄漏。"),
        ]))
    body, keys = [], []
    for label, questions in sections:
        body.append("## " + label)
        for stem, answer, explanation in questions:
            number = len(keys) + 1
            body.append(f"{number}. {stem}")
            keys.append(f"{number}. 答案：{answer}\n解析：{explanation}")
            if is_teacher:
                body.append(f"答案：{answer}\n【教师解析】{explanation}")
    if not is_teacher:
        body.extend(["---", "## 参考答案与评分解析", *keys])
    return header + "\n\n".join(body)


def _build_stub_report(user_prompt: str) -> str:
    extra = ""
    if "银行家算法" in user_prompt:
        extra = "\n\n### 补充专题：死锁银行家算法\n\n通过安全性检查确保系统始终处于安全状态。\n"
    return (
        "# 专题对比梳理报告\n\n"
        "| 序号 | 核心概念 | 关键特征 | 适用场景 |\n"
        "| --- | --- | --- | --- |\n"
        "| 1 | 进程调度 | FCFS / SJF / RR | 作业与时间片分配 |\n"
        "| 2 | 死锁条件 | 互斥、请求保持、不可剥夺、循环等待 | 死锁预防与检测 |\n"
        + extra
    )


def _build_stub_mindmap(user_prompt: str) -> str:
    extra = "\n  - 分页与分段差异\n" if "分页与分段差异" in user_prompt else ""
    return (
        "# 课程知识导图\n"
        "- 进程调度\n"
        "  - FCFS 与 SJF\n"
        "  - 时间片轮转 RR\n"
        "- 死锁管理\n"
        "  - 四个必要条件\n"
        "- 存储管理\n"
        "  - 页表与 TLB\n"
        + extra
    )


def install_forge_llm_stub(monkeypatch: Any) -> list[dict[str, Any]]:
    """Patch Forge LLM bridge & service imports with a deterministic stub. Returns call log."""
    calls: list[dict[str, Any]] = []

    def fake_resolve(
        conn: Any,
        *,
        provider_kind: str | None = None,
        provider_id: str | None = None,
        recipient_revision: str | None = None,
        prefer_fast: bool = False,
        strict_slots: bool = False,
        model: str | None = None,
        reasoning_effort: str | None = None,
    ) -> ForgeRuntimeTarget:
        resolved_model = (model or "").strip() or "stub-exam-model"
        resolved_kind = provider_kind or "hub"
        return ForgeRuntimeTarget(
            kind=resolved_kind,  # type: ignore[arg-type]
            cfg=SimpleNamespace(id=provider_id, recipient_revision=recipient_revision or "stub") if resolved_kind == "hub" else None,
            model_id=resolved_model,
            reasoning_effort=reasoning_effort,
            display_label=f"Stub AI · {resolved_model}",
        )

    async def fake_call(
        target: ForgeRuntimeTarget,
        *,
        system_instructions: str,
        user_prompt: str,
        json_schema: dict[str, Any] | None = None,
        schema_name: str = "forge_output",
        timeout_seconds: float = 120.0,
        generation_params: dict[str, Any] | None = None,
    ) -> ForgeLLMResult:
        calls.append(
            {
                "model": target.model_id,
                "provider_kind": target.kind,
                "reasoning_effort": target.reasoning_effort,
                "schema_name": schema_name,
                "system_instructions": system_instructions,
                "user_prompt": user_prompt,
            }
        )
        if schema_name == "forge_interactive_quiz":
            text = _build_stub_quiz(user_prompt)
        elif schema_name == "forge_flashcards_batch":
            text = _build_stub_flashcards(user_prompt)
        elif "Markmap" in system_instructions or "思维导图" in system_instructions:
            text = _build_stub_mindmap(user_prompt)
        elif "学习报告" in system_instructions or "专题对比梳理表" in user_prompt or "报告体裁" in user_prompt:
            text = _build_stub_report(user_prompt)
        elif "试卷" in system_instructions or "命题" in system_instructions:
            text = _build_stub_exam(system_instructions, user_prompt)
        else:
            text = _build_stub_report(user_prompt)
        return ForgeLLMResult(
            text=text,
            generation_mode="llm",
            provider_name="Stub AI",
            model=target.model_id,
        )

    for mod in (llm_bridge, exam_service, quiz_service, flashcard_service, content_service, jobs):
        if hasattr(mod, "resolve_forge_provider_runtime"):
            monkeypatch.setattr(mod, "resolve_forge_provider_runtime", fake_resolve)
        if hasattr(mod, "call_forge_llm_with_runtime"):
            monkeypatch.setattr(mod, "call_forge_llm_with_runtime", fake_call)

    return calls
