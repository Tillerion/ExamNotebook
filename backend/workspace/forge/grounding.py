"""Anti-hallucination evidence grounding and prompt rules for Forge modules."""

from __future__ import annotations

from dataclasses import dataclass
import json
import logging
from pathlib import Path
import re
import sqlite3
from typing import Any

from ..common import WorkspaceError
from ..preferences import ForgeDifficulty, resolve_effective_learning_profile
from ..sources import OBSIDIAN_SOURCE_VISIBLE_SQL

_LOGGER = logging.getLogger(__name__)

DIFFICULTY_DESCRIPTIONS: dict[ForgeDifficulty, str] = {
    "default": "默认难度（严格贴合所选来源资料与往年真题本身的平均难度与题型风格）",
    "L1": "L1 · 基础巩固（侧重核心概念定义、直接套用公式与基础辨析，降低计算复杂度）",
    "L2": "L2 · 标准常规（对齐常规期末/作业水准，涵盖核心考点与典型例题变式）",
    "L3": "L3 · 进阶提升（加入多知识点串联、易错干扰项与需要两步以上推导的综合题）",
    "L4": "L4 · 拔高拓展（高区分度压轴水准，考察深层原理迁移、边界条件与复杂证明/计算）",
    "L5": "L5 · 极难挑战（竞赛/考研难题级别，强调极端情形、反例构造与高阶综合推导）",
}

CREATIVITY_LEVEL_DESCRIPTIONS: dict[int, str] = {
    1: (
        "1 档 · 严格原卷（极度保守）：优先从所选往年真题或习题原件中直接遴选原题或仅做等价数值/符号微调，"
        "题型、措辞与知识点边界 100% 忠实于原件，严禁引入原件未出现的题型或拓展概念。"
    ),
    2: (
        "2 档 · 紧扣考点（默认推荐）：严格锁定所选课程资料明确覆盖的知识点、定理与原卷题型结构，"
        "在此边界内命制全新原创变式题与高质量干扰项，不超纲也不照搬原题干。"
    ),
    3: (
        "3 档 · 丰富情景（适度发散）：核心知识点严格遵守本课资料范围，但允许构思全新的实际应用案例、"
        "生活/工程/经济情景与多角度设问，适当做跨章节综合串联。"
    ),
    4: (
        "4 档 · 拓展迁移（较高发散）：以本课资料为知识主干，允许新增灵活题型（如对比辨析、反例构造、开放式推导）"
        "并适度延伸至相邻进阶考点或经典关联定理，拉开区分度。"
    ),
    5: (
        "5 档 · 完全开放（深度拓展）：围绕本课主题充分发散命题，允许融合学科经典难题、前沿/综合应用案例与高阶跨模块迁移，"
        "在保证学科严谨性的前提下充分考验深度理解与创新解题能力。"
    ),
}

CONDENSED_TYPESETTING_RULES = (
    "【通用出版级排版规范（按实际内容触发，不强加无关学科元素）】\n"
    "1. 按需规范表达：涉及数学公式/上下标/分数时，一律用标准 LaTeX（行内 `$...$`、独立公式 `$$...$$`、分数 `\\frac{分子}{分母}`）；涉及程序代码/SQL/命令时，用带语言标识的标准围栏代码块并保持规范缩进；涉及多维对照数据时，用列齐简洁的标准 GFM Markdown 表格；纯论述/概念分析保持清爽条目层次。\n"
    "2. 结构层次分明：标题、信息栏、大题/章节标题、题号与分值、题干、选项、留白答题区与参考答案/解析各有清晰层次；长解答与评分细则按条目分行，绝不把大段内容挤成一团。\n"
    "3. 纯净阅读体验：请像正式高校教材或纸质考卷一样纯粹自然地呈现题干、解析与讲解，**严禁**在正文或解析末尾反复附加「依据：xxx.pdf 第N页」「出自《xxx》」等冗长来源标注，避免干扰专注阅读。"
)

EXAM_CRAFT_RUBRIC = (
    "【真题命题范式（反冗长、高质量出题铁律）】\n"
    "1. 题干干练自然：直接切入学科概念、代码片段、计算条件或案例情境，**严禁**使用“根据课程资料，关于下列核心论述表述准确的是……”等生硬套话；小题题干尽量控制在 1–2 句内。\n"
    "2. 选项平行精炼：选择题 4 个选项（A/B/C/D）长度接近、语法结构平行；每个干扰项必须来自真实学科易错点（如边界条件弄反、漏掉前提、混淆相近概念或语法陷阱），**严禁**出现“与上述原理相反”“脱离课程前提”等一眼假凑数项。\n"
    "3. 一题一核：每道客观题聚焦一个明确考点；主观大题（计算/编程/分析/设计/论述等）给出清晰已知条件与规范评分要点。\n"
    "4. 闪卡极简精准：问答卡正面必须是 1 句精准直白的提问（尽量 ≤ 28 字），背面先给核心结论再用 1–2 点补充边界条件或示例；挖空卡仅挖去最关键的术语、语法或公式表达式（`{{c1::...}}`），不要把整段话全挖空。"
)


@dataclass(frozen=True, slots=True)
class GroundedChunk:
    source_id: str
    filename: str
    locator_label: str
    text: str


@dataclass(frozen=True, slots=True)
class GroundedConversationExcerpt:
    conversation_id: str
    title: str
    role: str
    content: str


@dataclass(frozen=True, slots=True)
class CourseEvidenceBundle:
    notebook_id: str
    notebook_title: str
    effective_difficulty: ForgeDifficulty
    flashcard_daily_new_limit: int
    source_ids: list[str]
    source_filenames: list[str]
    conversation_ids: list[str]
    chunks: list[GroundedChunk]
    conversation_excerpts: list[GroundedConversationExcerpt]
    has_past_exam_hint: bool
    past_exam_excerpt: str
    outline_digest: str = ""

    def render_prompt_context(self, *, max_chars: int = 16000) -> str:
        parts: list[str] = []
        used = 0
        if self.outline_digest:
            cap = min(1800, int(max_chars * 0.14))
            block = f"【课程资料章节骨架（供把握全书结构）】\n{self.outline_digest[:cap].strip()}\n"
            parts.append(block)
            used += len(block)
        if self.chunks:
            parts.append("【课程已索引资料摘录】")
            for idx, chunk in enumerate(self.chunks, 1):
                entry = f"[S{idx}] {chunk.filename} ({chunk.locator_label}):\n{chunk.text.strip()}\n"
                if used + len(entry) > max_chars * 0.78:
                    break
                parts.append(entry)
                used += len(entry)
        if self.conversation_excerpts:
            parts.append("【课程对话与学习进度摘录】")
            for idx, msg in enumerate(self.conversation_excerpts, 1):
                role_label = "用户提问" if msg.role == "user" else "导师讲解"
                entry = f"[C{idx}] 会话「{msg.title}」({role_label}): {msg.content.strip()}\n"
                if used + len(entry) > max_chars:
                    break
                parts.append(entry)
                used += len(entry)
        if not parts:
            return (
                "【自由命题模式】用户已主动开启不限课程资料的自由生成模式，"
                "请严格围绕课程名称、标题与用户补充要求，按该学科权威教材与考试标准高质量命制内容。"
            )
        return "\n".join(parts).strip()

    def extract_key_sentences(self, limit: int = 24) -> list[tuple[str, str]]:
        """Extract clean (sentence, citation_label) pairs directly from real course evidence."""
        results: list[tuple[str, str]] = []
        seen: set[str] = set()

        def _push(raw_text: str, citation: str) -> None:
            for line in raw_text.splitlines():
                stripped_line = line.strip()
                if not stripped_line or re.match(r"^#{1,6}\s+", stripped_line):
                    continue
                cleaned = re.sub(r"\s+", " ", stripped_line)
                for piece in re.split(r"(?<=[。！？.!?])\s+", cleaned):
                    seg = re.sub(r"^#+\s*", "", piece).strip(" -*•\t")
                    if len(seg) < 12 or len(seg) > 260:
                        continue
                    norm = seg.lower()
                    if norm in seen:
                        continue
                    seen.add(norm)
                    results.append((seg, citation))
                    if len(results) >= limit:
                        return

        for chunk in self.chunks:
            _push(chunk.text, f"{chunk.filename} {chunk.locator_label}".strip())
            if len(results) >= limit:
                return results
        for msg in self.conversation_excerpts:
            _push(msg.content, f"会话「{msg.title}」")
            if len(results) >= limit:
                return results
        return results


def _extract_message_text(content_json: str | None) -> str:
    if not content_json:
        return ""
    try:
        parsed = json.loads(content_json)
    except (ValueError, TypeError):
        return str(content_json).strip()
    if isinstance(parsed, str):
        return parsed.strip()
    if isinstance(parsed, dict):
        for key in ("markdown", "text", "answer", "content"):
            val = parsed.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()
        blocks = parsed.get("blocks")
        if isinstance(blocks, list):
            parts: list[str] = []
            for blk in blocks:
                if isinstance(blk, dict):
                    txt = blk.get("markdown") or blk.get("text") or blk.get("title")
                    if isinstance(txt, str) and txt.strip():
                        parts.append(txt.strip())
            if parts:
                return "\n".join(parts)
    return ""


def _format_locator(locator_json: str | None) -> str:
    if not locator_json:
        return "正文"
    try:
        data: Any = json.loads(locator_json)
    except (ValueError, TypeError):
        return "正文"
    if not isinstance(data, dict):
        return "正文"
    kind = str(data.get("kind") or "")
    if kind == "pdf" and data.get("page"):
        return f"第 {data['page']} 页"
    if kind == "parsed" and data.get("page"):
        return f"第 {data['page']} 页"
    if kind == "slide" and data.get("slide"):
        return f"第 {data['slide']} 页幻灯片"
    if kind == "text" and data.get("line_start"):
        return f"第 {data['line_start']}-{data.get('line_end', data['line_start'])} 行"
    if kind == "spreadsheet" and data.get("sheet"):
        return f"工作表 {data['sheet']}"
    return "正文"


def _ensure_notebook(conn: sqlite3.Connection, notebook_id: str) -> sqlite3.Row:
    row = conn.execute(
        "SELECT id, title, description, archived FROM notebooks WHERE id = ?",
        (notebook_id,),
    ).fetchone()
    if row is None or int(row["archived"]) != 0:
        raise WorkspaceError(404, "notebook_not_found", "未找到对应活跃课程。")
    return row


def resolve_forge_difficulty(
    conn: sqlite3.Connection,
    notebook_id: str,
    requested: ForgeDifficulty | None,
) -> tuple[ForgeDifficulty, int]:
    profile = resolve_effective_learning_profile(conn, notebook_id)
    effective: ForgeDifficulty = (
        requested if requested is not None else profile.forge_default_difficulty
    )
    return effective, profile.flashcard_daily_new_limit


_QUERY_STOPWORDS = frozenset({
    "结合", "本课", "课程", "资料", "内容", "一个", "做一个", "制作", "生成", "交互", "交互式",
    "网页", "页面", "模拟器", "实验", "讲义", "报告", "思维导图", "测验", "试卷", "闪卡",
    "支持", "演示", "展示", "显示", "提供", "包括", "包含", "以及", "通过", "使用", "可以",
    "用户", "手动", "自动", "动态", "实时", "可视化", "画布", "按钮", "控制", "底部", "顶部",
    "说明", "对比", "总结", "分析", "讲解", "随堂", "自检", "快检", "题目", "解析", "原理",
    "相关", "核心", "重点", "知识", "知识点", "考点", "概念", "方法", "问题", "要求", "设计",
    "如何", "为什么", "什么", "哪些", "进行", "实现", "功能", "效果", "适合", "用于", "关于",
})

_TOC_NOISE_RE = re.compile(r"(\.{4,}|…{2,}|^\s*目\s*录\b|ISBN\s*[\d\-]+|图书在版编目)", re.IGNORECASE)
_ASCII_TECH_RE = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_+#.\-/]{0,24}")
_CJK_RUN_RE = re.compile(r"[\u4e00-\u9fff]{2,}")
_CHAPTER_NUM_RE = re.compile(r"(?:第\s*(\d{1,2})\s*[章节讲回单元]|chapter\s*(\d{1,2})|\b(\d{1,2}\.\d{1,2})\b)", re.IGNORECASE)


def _extract_query_terms(query_hint: str) -> tuple[list[str], list[str], list[str]]:
    """Return (ascii_terms, cjk_terms, chapter_hints) for fast local chunk relevance scoring."""
    raw = (query_hint or "").strip()
    if not raw:
        return [], [], []
    ascii_terms: list[str] = []
    seen_a: set[str] = set()
    for m in _ASCII_TECH_RE.finditer(raw):
        tok = m.group(0).strip("._-/").lower()
        if len(tok) < 2 and "+" not in tok:
            continue
        if tok.isdigit() and len(tok) <= 2:
            continue
        if tok not in seen_a:
            seen_a.add(tok)
            ascii_terms.append(tok)

    chapter_hints: list[str] = []
    for m in _CHAPTER_NUM_RE.finditer(raw):
        num = m.group(1) or m.group(2) or m.group(3)
        if num:
            chapter_hints.append(num)

    cjk_terms: list[str] = []
    seen_c: set[str] = set()
    for m in _CJK_RUN_RE.finditer(raw):
        run = m.group(0)
        if run in _QUERY_STOPWORDS:
            continue
        # Extract 2-grams and 3-grams from CJK spans so phrases like "范围查询" / "双向链表" / "函数依赖" match robustly
        if len(run) <= 4:
            if run not in seen_c:
                seen_c.add(run)
                cjk_terms.append(run)
        for n in (2, 3):
            for i in range(0, len(run) - n + 1):
                gram = run[i : i + n]
                if gram in _QUERY_STOPWORDS or gram in seen_c:
                    continue
                seen_c.add(gram)
                cjk_terms.append(gram)
                if len(cjk_terms) >= 60:
                    break
            if len(cjk_terms) >= 60:
                break
    return ascii_terms[:30], cjk_terms[:60], chapter_hints[:8]


def _score_chunk_relevance(
    text: str,
    locator_label: str,
    ascii_terms: list[str],
    cjk_terms: list[str],
    chapter_hints: list[str],
) -> float:
    low = text.lower()
    head = low[:160]
    score = 0.0
    distinct_hits = 0

    for tok in ascii_terms:
        if tok in low:
            distinct_hits += 1
            score += 4.5 + (2.5 if tok in head else 0.0) + min(2.0, low.count(tok) * 0.4)

    for gram in cjk_terms:
        if gram in text:
            distinct_hits += 1
            w = 2.6 if len(gram) >= 3 else 1.5
            score += w + (1.4 if gram in text[:140] else 0.0) + min(1.5, text.count(gram) * 0.25)

    for ch in chapter_hints:
        if f"第{ch}章" in text or f"第 {ch} 章" in text or f"第{ch}节" in text or ch in locator_label:
            score += 5.0

    if distinct_hits >= 3:
        score += distinct_hits * 1.2

    # Strongly demote table-of-contents & copyright frontmatter so actual body chapters win
    if _TOC_NOISE_RE.search(text):
        score *= 0.2
    if len(text) < 80:
        score *= 0.6
    return score


_BARE_NUMERIC_OUTLINE_RE = re.compile(
    r"^(?:p\.?\s*)?\d{1,5}(?:\s*[-–—]\s*\d{1,5})?$|^[ivxlcdm]+$|^第?\s*\d{1,4}\s*页$",
    re.IGNORECASE,
)


def _load_usable_source_outlines(
    conn: sqlite3.Connection,
    notebook_id: str,
    source_ids: list[str],
) -> dict[str, list[dict[str, Any]]]:
    """Load structured outline nodes for selected sources, filtering useless bare-numeric bookmarks."""
    if not source_ids:
        return {}
    ph = ",".join("?" for _ in source_ids)
    try:
        rows = conn.execute(
            f"""
            SELECT o.source_id, o.outline_json
            FROM source_outlines AS o
            JOIN sources AS s ON s.id = o.source_id AND s.version = o.source_version
            WHERE o.notebook_id = ? AND o.source_id IN ({ph})
            """,
            (notebook_id, *source_ids),
        ).fetchall()
    except sqlite3.OperationalError as exc:
        if "no such column" in str(exc).lower():
            _LOGGER.warning("source_outlines schema mismatch in grounding: %s", exc)
        return {}
    out: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        sid = str(row["source_id"])
        raw = row["outline_json"]
        if not isinstance(raw, str) or not raw.strip():
            continue
        try:
            parsed = json.loads(raw)
        except ValueError:
            continue
        nodes = parsed if isinstance(parsed, list) else []
        usable: list[dict[str, Any]] = []
        for node in nodes:
            if not isinstance(node, dict):
                continue
            title = re.sub(r"\s+", " ", str(node.get("title") or "")).strip()
            if not title or _BARE_NUMERIC_OUTLINE_RE.match(title) or node.get("is_fallback_root"):
                continue
            usable.append(node)
        if usable:
            out[sid] = usable
    return out


def _compute_optional_semantic_scores(
    conn: sqlite3.Connection,
    notebook_id: str,
    source_ids: list[str],
    query_hint: str | None,
) -> dict[str, float]:
    """Compute local BGE cosine similarity scores when embeddings already exist in DB (fast, zero-network)."""
    q = (query_hint or "").strip()
    if not q or not source_ids:
        return {}
    try:
        import numpy as np
        from ..knowledge.embeddings import (
            DEFAULT_EMBEDDING_MODEL,
            embed_query,
            embeddings_disabled,
            load_chunk_embeddings,
        )

        if embeddings_disabled():
            return {}
        chunk_vecs = load_chunk_embeddings(
            conn,
            notebook_id=notebook_id,
            source_ids=source_ids,
            model_name=DEFAULT_EMBEDDING_MODEL,
        )
        if not chunk_vecs:
            return {}
        q_vec = embed_query(q, model_name=DEFAULT_EMBEDDING_MODEL)
        if q_vec is None:
            return {}
        scores: dict[str, float] = {}
        for cid, c_vec in chunk_vecs.items():
            if c_vec.shape == q_vec.shape:
                sim = float(np.dot(q_vec, c_vec))
                if sim > 0.05:
                    scores[cid] = sim
        return scores
    except Exception:
        return {}


def _select_source_chunks(
    all_rows: list[Any],
    *,
    limit: int,
    query_hint: str | None,
    outline_nodes: list[dict[str, Any]] | None = None,
    semantic_scores: dict[str, float] | None = None,
) -> list[Any]:
    """Select topic-relevant chunks via lexical + BGE hybrid + outline boost when query_hint is given,
    else stratify evenly across real chapter buckets from source_outlines (falling back to non-TOC stride)."""
    if not all_rows or limit <= 0:
        return []
    if len(all_rows) <= limit:
        return all_rows

    ascii_terms, cjk_terms, chapter_hints = _extract_query_terms(query_hint or "")
    sem = semantic_scores or {}

    # Compute optional outline-matching chunk ordinal ranges when query_hint hits a chapter/section title
    matched_outline_ranges: list[tuple[int, int]] = []
    if outline_nodes and (ascii_terms or cjk_terms or chapter_hints):
        for node in outline_nodes:
            ntitle = str(node.get("title") or "")
            ntitle_low = ntitle.lower()
            hit = any(tok in ntitle_low for tok in ascii_terms) or any(g in ntitle for g in cjk_terms)
            if not hit and chapter_hints:
                hit = any(f"第{ch}章" in ntitle or f"第 {ch} 章" in ntitle or f"{ch}." in ntitle for ch in chapter_hints)
            if hit:
                cs = int(node.get("chunk_start") or node.get("ordinal") or 0)
                ce = int(node.get("chunk_end") or cs)
                if cs > 0:
                    matched_outline_ranges.append((cs, max(cs, ce)))

    if ascii_terms or cjk_terms or chapter_hints or sem:
        scored: list[tuple[float, int, Any]] = []
        for idx, row in enumerate(all_rows):
            txt = str(row["text"] or "").strip()
            if not txt:
                continue
            loc = _format_locator(row["locator_json"])
            sc = _score_chunk_relevance(txt, loc, ascii_terms, cjk_terms, chapter_hints)
            cid = str(row["id"]) if "id" in row.keys() else ""
            if cid and cid in sem:
                sc += sem[cid] * 14.0
            ord_n = int(row["ordinal"] or 0)
            if matched_outline_ranges and any(cs <= ord_n <= ce for cs, ce in matched_outline_ranges):
                sc += 3.5
            if sc > 0:
                scored.append((sc, idx, row))
        if scored:
            scored.sort(key=lambda item: (-item[0], item[1]))
            picked = scored[:limit]
            picked.sort(key=lambda item: item[1])
            return [row for _, _, row in picked]

    # No query_hint (or zero hits): prefer chapter-bucket stratified sampling over real outline chapters
    body_rows = [r for r in all_rows if not _TOC_NOISE_RE.search(str(r["text"] or ""))]
    pool = body_rows if len(body_rows) >= limit else all_rows
    if len(pool) <= limit:
        return pool

    if outline_nodes:
        top_nodes = [n for n in outline_nodes if int(n.get("level") or 2) == 1]
        bucket_nodes = top_nodes if len(top_nodes) >= 3 else outline_nodes[:24]
        if len(bucket_nodes) >= 3:
            buckets: list[list[Any]] = []
            for b_idx, node in enumerate(bucket_nodes):
                cs = int(node.get("chunk_start") or node.get("ordinal") or 0)
                ce = int(node.get("chunk_end") or cs)
                if b_idx + 1 < len(bucket_nodes):
                    next_cs = int(bucket_nodes[b_idx + 1].get("chunk_start") or bucket_nodes[b_idx + 1].get("ordinal") or 0)
                    if next_cs > cs:
                        ce = max(ce, next_cs - 1)
                else:
                    ce = max(ce, int(pool[-1]["ordinal"] or ce))
                b_rows = [r for r in pool if cs <= int(r["ordinal"] or 0) <= ce]
                if b_rows:
                    buckets.append(b_rows)
            if len(buckets) >= 3:
                picked_rows: list[Any] = []
                seen_ords: set[int] = set()
                # Round-robin across every chapter bucket, picking substantial body chunks from each chapter
                round_idx = 0
                while len(picked_rows) < limit:
                    progressed = False
                    for b_rows in buckets:
                        if round_idx == 0:
                            # Prefer a substantial body chunk near the first third of the chapter
                            cand_pos = min(len(b_rows) - 1, len(b_rows) // 3)
                        else:
                            cand_pos = min(len(b_rows) - 1, (round_idx * len(b_rows)) // max(2, limit // len(buckets) + 1))
                        cand = b_rows[cand_pos]
                        ord_val = int(cand["ordinal"] or 0)
                        if ord_val not in seen_ords:
                            seen_ords.add(ord_val)
                            picked_rows.append(cand)
                            progressed = True
                            if len(picked_rows) >= limit:
                                break
                    if not progressed:
                        break
                    round_idx += 1
                if len(picked_rows) >= min(limit, len(buckets)):
                    picked_rows.sort(key=lambda r: int(r["ordinal"] or 0))
                    return picked_rows

    # Fallback: evenly spread across non-TOC body chunks
    step = (len(pool) - 1) / float(max(1, limit - 1))
    picked_indices: list[int] = []
    seen_idx: set[int] = set()
    for i in range(limit):
        idx = min(len(pool) - 1, int(round(i * step)))
        if idx not in seen_idx:
            seen_idx.add(idx)
            picked_indices.append(idx)
    return [pool[i] for i in picked_indices]


_PAST_EXAM_FILENAME_KEYWORDS = (
    "真题", "试卷", "考卷", "期末", "期中", "考纲", "大纲", "题型", "分值",
    "重点", "复习", "范围", "模拟", "样卷", "exam", "test", "paper", "quiz",
    "syllabus", "outline", "blueprint",
)
_EXAM_SCORE_SIGNAL_RE = re.compile(
    r"(?:每[小]?题\s*\d+\s*分|共\s*\d+\s*分|总分\s*[:：]?\s*\d+|满分\s*[:：]?\s*\d+|\d+\s*[题道]\s*[×xX*]\s*\d+\s*分|\(\s*\d+\s*分\s*\)|（\s*\d+\s*分\s*）)",
)
_EXAM_STRUCTURE_SIGNAL_RE = re.compile(
    r"(?:题型|分值分布|试卷结构|考试大纲|考试范围|考查题型|一、\s*[^\n]{1,18}(?:题|解释|分析|设计|编写|应用|计算|论述))",
)
_EXAM_QTYPE_SIGNAL_RE = re.compile(
    r"(?:单选题|单项选择题|多选题|多项选择题|选择题|判断题|填空题|名词解释|简答题|计算题|分析题|应用题|综合题|编程题|设计题|论述题|证明题|案例分析|SQL|E-?R\s*图|关系代数)",
    re.IGNORECASE,
)


def indexed_exam_references(conn, notebook_id: str) -> list[str]:
    """Local, metadata-only response. Match the same first 12 chunks as exam generation."""
    candidates = conn.execute(
        f"""SELECT s.id, s.filename, s.version FROM sources s
            WHERE s.notebook_id = ? AND s.index_status = 'ready'
            AND NOT COALESCE(length(s.forge_provenance_json), 0)
            AND {OBSIDIAN_SOURCE_VISIBLE_SQL}""",
        (notebook_id,),
    )
    matches = []
    for source in candidates:
        key = (notebook_id, source["id"], source["version"])
        rows = conn.execute(
            """SELECT text FROM source_chunks WHERE notebook_id=? AND source_id=? AND source_version=?
               AND index_version=(SELECT MAX(index_version) FROM source_chunks
                 WHERE notebook_id=? AND source_id=? AND source_version=?)
               ORDER BY ordinal LIMIT 12""",
            (*key, *key),
        )
        sample = "\n".join(str(row["text"] or "").strip() for row in rows)
        if _detect_exam_blueprint_source(source["filename"], sample, False):
            matches.append(str(source["id"]))
    return matches


def _detect_exam_blueprint_source(filename: str, full_text: str, is_forge_generated: bool) -> bool:
    """Detect whether a user source specifies exam structure/scoring or is a past exam (filename OR content)."""
    if is_forge_generated:
        return False
    low_name = (filename or "").lower()
    if any(kw in low_name for kw in _PAST_EXAM_FILENAME_KEYWORDS):
        # Filename strongly indicates syllabus / exam / review outline; confirm it has real text
        if len(full_text.strip()) >= 20:
            return True
    # Content-based detection: catches arbitrary filenames like `数据库说明.md` or `notes.md`
    # that explicitly specify final exam question types and point distribution!
    sample = full_text[:8000]
    score_hits = len(_EXAM_SCORE_SIGNAL_RE.findall(sample))
    struct_hits = len(_EXAM_STRUCTURE_SIGNAL_RE.findall(sample))
    qtype_hits = len(set(m.group(0).lower() for m in _EXAM_QTYPE_SIGNAL_RE.finditer(sample)))
    if score_hits >= 2 and qtype_hits >= 2:
        return True
    if struct_hits >= 1 and (score_hits >= 1 or qtype_hits >= 3):
        return True
    return False


def _read_plain_text_source_fallback(conn: sqlite3.Connection, storage_key: str) -> str:
    """Safely read UTF-8 text/markdown source directly from originals/ when chunks are not yet indexed."""
    if not storage_key or "\x00" in storage_key:
        return ""
    rel = Path(storage_key)
    if rel.is_absolute() or rel.drive or rel.root or ".." in rel.parts:
        return ""
    try:
        db_rows = conn.execute("PRAGMA database_list").fetchall()
        main_file = ""
        for r in db_rows:
            if str(r[1]) == "main" and r[2]:
                main_file = str(r[2])
                break
        if not main_file:
            return ""
        originals_root = (Path(main_file).parent / "originals").resolve(strict=False)
        target = (originals_root / rel).resolve(strict=False)
        if target == originals_root or not target.is_relative_to(originals_root) or not target.is_file():
            return ""
        raw = target.read_bytes()[:24_000]
        return raw.decode("utf-8", errors="replace").strip()
    except OSError:
        return ""


def collect_course_evidence(
    conn: sqlite3.Connection,
    notebook_id: str,
    *,
    source_ids: list[str] | None = None,
    conversation_ids: list[str] | None = None,
    requested_difficulty: ForgeDifficulty | None = None,
    allow_empty_evidence: bool = False,
    max_chunks: int = 36,
    max_messages: int = 24,
    query_hint: str | None = None,
) -> CourseEvidenceBundle:
    """Load strictly course-scoped indexed source chunks and/or conversation messages.

    Raises 400 (forge_grounding_required) when a course has neither indexed source
    chunks nor conversation messages, preventing empty-air hallucination.
    """
    nb = _ensure_notebook(conn, notebook_id)
    effective_diff, daily_limit = resolve_forge_difficulty(
        conn, notebook_id, requested_difficulty
    )

    source_ids_explicit = source_ids is not None
    conv_ids_explicit = conversation_ids is not None
    clean_source_ids = [s.strip() for s in (source_ids or []) if s and s.strip()]
    clean_conv_ids = [c.strip() for c in (conversation_ids or []) if c and c.strip()]

    # Load indexed chunks for selected sources (or all ready sources only when source_ids is omitted/None).
    # An explicit empty list `source_ids=[]` means the user intentionally cleared all sources!
    chunks: list[GroundedChunk] = []
    used_source_ids: list[str] = []
    used_source_names: list[str] = []
    seen_sources: set[str] = set()

    if source_ids_explicit:
        if clean_source_ids:
            placeholders = ",".join("?" for _ in clean_source_ids)
            src_rows = conn.execute(
                f"""
                SELECT s.id, s.filename, s.version, s.index_status, s.forge_provenance_json, s.kind, s.size, s.storage_key
                FROM sources s
                WHERE s.notebook_id = ? AND s.id IN ({placeholders}) AND {OBSIDIAN_SOURCE_VISIBLE_SQL}
                ORDER BY s.created_at DESC
                """,
                (notebook_id, *clean_source_ids),
            ).fetchall()
        else:
            src_rows = []
    else:
        src_rows = conn.execute(
            f"""
            SELECT s.id, s.filename, s.version, s.index_status, s.forge_provenance_json, s.kind, s.size, s.storage_key
            FROM sources s
            WHERE s.notebook_id = ? AND (s.index_status = 'ready' OR s.kind IN ('markdown', 'text'))
              AND {OBSIDIAN_SOURCE_VISIBLE_SQL}
            ORDER BY s.created_at DESC
            LIMIT 20
            """,
            (notebook_id,),
        ).fetchall()

    # Preload chunks per source so short Markdown/text syllabus & exam-outline docs are NEVER
    # truncated or buried behind giant 500-page PDFs (ports V2-4 Phase D short-file guarantee to Forge).
    source_entries: list[dict[str, Any]] = []
    for srow in src_rows:
        sid = str(srow["id"])
        fname = str(srow["filename"])
        ver = int(srow["version"])
        kind = str(srow["kind"] or "")
        size_bytes = int(srow["size"] or 0)
        storage_key = str(srow["storage_key"] or "")
        all_chunk_rows: list[Any] = list(conn.execute(
            """
            SELECT id, ordinal, text, locator_json
            FROM source_chunks
            WHERE notebook_id = ? AND source_id = ? AND source_version = ?
              AND index_version = (
                  SELECT MAX(index_version) FROM source_chunks
                  WHERE notebook_id = ? AND source_id = ? AND source_version = ?
              )
            ORDER BY ordinal ASC
            """,
            (notebook_id, sid, ver, notebook_id, sid, ver),
        ).fetchall())
        if not all_chunk_rows and kind in ("markdown", "text"):
            fallback_txt = _read_plain_text_source_fallback(conn, storage_key)
            if fallback_txt:
                all_chunk_rows = [{
                    "id": f"fallback:{sid}",
                    "ordinal": 1,
                    "text": fallback_txt,
                    "locator_json": '{"kind":"text","line_start":1}',
                }]
        if not all_chunk_rows:
            continue
        total_chars = sum(len(str(r["text"] or "")) for r in all_chunk_rows)
        full_preview = "\n".join(str(r["text"] or "").strip() for r in all_chunk_rows[:12])
        is_short_doc = (
            (kind in ("markdown", "text") and size_bytes <= 24_000 and total_chars <= 8_000)
            or (len(all_chunk_rows) <= 6 and total_chars <= 5_000)
        )
        is_exam_file = _detect_exam_blueprint_source(
            fname, full_preview, bool(srow["forge_provenance_json"])
        )
        source_entries.append({
            "id": sid,
            "filename": fname,
            "all_rows": all_chunk_rows,
            "is_short_doc": is_short_doc,
            "is_exam_file": is_exam_file,
            "total_chars": total_chars,
        })

    # Priority order: exam blueprint / short markdown notes FIRST, then large textbooks/slides
    source_entries.sort(
        key=lambda e: (
            0 if (e["is_exam_file"] and e["is_short_doc"]) else
            1 if e["is_short_doc"] else
            2 if e["is_exam_file"] else
            3
        )
    )

    large_count = sum(1 for e in source_entries if not e["is_short_doc"])
    short_chunk_total = sum(len(e["all_rows"]) for e in source_entries if e["is_short_doc"])
    remaining_for_large = max(1, max_chunks - min(short_chunk_total, max_chunks // 2)) if large_count else 0
    per_large_limit = max(1, remaining_for_large // max(1, large_count)) if large_count else 0

    large_ids = [str(e["id"]) for e in source_entries if not e["is_short_doc"]]
    outlines_by_source = _load_usable_source_outlines(conn, notebook_id, large_ids)
    semantic_scores = _compute_optional_semantic_scores(conn, notebook_id, large_ids, query_hint)

    outline_digest_lines: list[str] = []
    for entry in source_entries:
        sid = str(entry["id"])
        onodes = outlines_by_source.get(sid)
        if not onodes:
            continue
        top = [str(n.get("title") or "").strip() for n in onodes if int(n.get("level") or 2) == 1]
        picked_titles = top[:24] if len(top) >= 3 else [str(n.get("title") or "").strip() for n in onodes[:18]]
        picked_titles = [t for t in picked_titles if t]
        if picked_titles:
            outline_digest_lines.append(f"- {entry['filename']}：{' / '.join(picked_titles)}")
    outline_digest = "\n".join(outline_digest_lines)

    has_past_exam = False
    past_exam_parts: list[str] = []
    past_exam_chars = 0

    for entry in source_entries:
        sid = entry["id"]
        fname = entry["filename"]
        all_chunk_rows = entry["all_rows"]
        is_short_doc = bool(entry["is_short_doc"])
        is_exam_file = bool(entry["is_exam_file"])

        if is_short_doc:
            # Preserve EVERY chunk of short .md/.txt outlines in full without lexical dropping
            chunk_rows = list(all_chunk_rows)
        else:
            chunk_rows = _select_source_chunks(
                all_chunk_rows,
                limit=per_large_limit,
                query_hint=query_hint,
                outline_nodes=outlines_by_source.get(sid),
                semantic_scores=semantic_scores,
            )
        if not chunk_rows:
            continue
        if sid not in seen_sources:
            seen_sources.add(sid)
            used_source_ids.append(sid)
            used_source_names.append(fname)
        if is_exam_file:
            has_past_exam = True
        chunk_char_cap = 3500 if is_short_doc else 1300
        for crow in chunk_rows:
            text = str(crow["text"] or "").strip()
            if not text:
                continue
            loc = _format_locator(crow["locator_json"])
            chunks.append(GroundedChunk(source_id=sid, filename=fname, locator_label=loc, text=text[:chunk_char_cap]))
            if is_exam_file and past_exam_chars < 4500:
                piece = f"[{fname} {loc}]\n{text[:chunk_char_cap]}"
                past_exam_parts.append(piece)
                past_exam_chars += len(piece)
            if not is_short_doc and len(chunks) >= max_chunks:
                break
        if not is_short_doc and len(chunks) >= max_chunks:
            break

    # Load conversation messages:
    # - If conversation_ids is explicitly provided: load ONLY those conversations (empty [] => none).
    # - If conversation_ids is omitted (None): only include recent conversations when source_ids was ALSO omitted (default course scope),
    #   preventing silent conversation leakage when the user explicitly scoped or cleared sources.
    conv_excerpts: list[GroundedConversationExcerpt] = []
    used_conv_ids: list[str] = []
    seen_convs: set[str] = set()

    if conv_ids_explicit:
        if clean_conv_ids:
            placeholders = ",".join("?" for _ in clean_conv_ids)
            msg_rows = conn.execute(
                f"""
                SELECT m.conversation_id, c.title, m.role, m.content_json
                FROM messages m
                JOIN conversations c ON c.id = m.conversation_id
                WHERE c.notebook_id = ? AND m.conversation_id IN ({placeholders})
                  AND m.role IN ('user', 'assistant')
                ORDER BY m.created_at DESC
                LIMIT ?
                """,
                (notebook_id, *clean_conv_ids, max_messages),
            ).fetchall()
        else:
            msg_rows = []
    elif not source_ids_explicit:
        msg_rows = conn.execute(
            """
            SELECT m.conversation_id, c.title, m.role, m.content_json
            FROM messages m
            JOIN conversations c ON c.id = m.conversation_id
            WHERE c.notebook_id = ? AND m.role IN ('user', 'assistant')
            ORDER BY m.created_at DESC
            LIMIT ?
            """,
            (notebook_id, max_messages),
        ).fetchall()
    else:
        msg_rows = []

    for mrow in reversed(msg_rows):
        content = _extract_message_text(mrow["content_json"])
        if not content:
            continue
        cid = str(mrow["conversation_id"])
        if cid not in seen_convs:
            seen_convs.add(cid)
            used_conv_ids.append(cid)
        conv_excerpts.append(
            GroundedConversationExcerpt(
                conversation_id=cid,
                title=str(mrow["title"] or "未命名会话"),
                role=str(mrow["role"]),
                content=content[:800],
            )
        )

    if not chunks and not conv_excerpts and not allow_empty_evidence:
        raise WorkspaceError(
            400,
            "forge_grounding_required",
            "Forge 默认依托课程资料生成：请先导入并索引至少 1 份资料，或勾选「自由命题（不限课程资料）」后直接生成。",
        )

    return CourseEvidenceBundle(
        notebook_id=notebook_id,
        notebook_title=str(nb["title"]),
        effective_difficulty=effective_diff,
        flashcard_daily_new_limit=daily_limit,
        source_ids=used_source_ids,
        source_filenames=used_source_names,
        conversation_ids=used_conv_ids,
        chunks=chunks,
        conversation_excerpts=conv_excerpts,
        has_past_exam_hint=has_past_exam,
        past_exam_excerpt="\n\n".join(past_exam_parts),
        outline_digest=outline_digest,
    )
