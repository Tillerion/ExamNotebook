"""Deterministic, read-only routing over already authorized source rows."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
import json
import re
import unicodedata

from ..knowledge.chunk import is_section_heading

_DIGITS = r"零〇一二两三四五六七八九十百\d"
_NUM = rf"[{_DIGITS}]+"
_GROUP = re.compile(rf"第?({_NUM}(?:[、,，和及与至到~—-]第?{_NUM})*)(章|讲|节|单元|篇|页)")
_HEAD = re.compile(rf"^(?:第?({_NUM})(?:章|讲|单元|篇)|chapter(\d+)|ch(\d+))", re.I)
_STRICT = re.compile(
    r"(?:只|仅)(?:基于|根据|依据|使用|限于?|考|出|从|针对|围绕|允许)"
    r"|限于|限在|限定在|严格|不要涉及其他|不得超出"
)
_FILE_SUFFIX = re.compile(r"\.(?:pdf|pptx?|docx?|md|txt|rtf)$")
_PART = re.compile(r"(?:[上中下](?:篇|册|部|半|卷)?|[一二三]|(?:part)?\d+)$")
_DECIMAL = re.compile(r"(?<![\d.])(\d+\.\d+(?:\.\d+)?)(?![\d.])(?:节)?")
_FOCUS = re.compile("重点|着重|围绕|主要考|针对|专练|范围|集中|聚焦|只考|仅考|限于|考查|考察|关于")
# Resume only at an explicit positive request, not a comma inside an excluded list.
_EXCLUSION = re.compile(
    r"(?:不要(?:超出|涉及|混入|包含|出|考)|不考|排除|不包括|不涉及|勿考|不含).*?"
    rf"(?=$|{_STRICT.pattern}|[,;。\n]\s*请?(?:{_FOCUS.pattern}|[考出]第))",
    re.S,
)
_PREREQ = re.compile("先修|前置|铺垫|预备|必要基础|依赖|回顾")
_GENERIC = re.compile("期末|资料|章节|理论|定义|方法|基本|基础|计算|概念|应用|常见|综合|分析|重点|核心|问题|习题|练习|知识点|考试|考点|推导|原理|公式|考查|内容|学习|课件|讲义|课程|部分|测验|例题|出题|选择题|判断题|内容|题目|模型|试题|要求|掌握|证明|允许|相关|适当|必要|可以|只要|兼顾|不要|其他|引用|题型|不限|选取|严格|参考|拓展|超纲|补充|覆盖|简答题|多选题|单选题")


def _norm(value):
    return re.sub(r"[\s#*_：:《》「」()（）·\[\]【】]+", "", unicodedata.normalize("NFKC", value).lower())


def _norm_title(value):
    # Preserve the subtitle boundary before _norm removes brackets and colons.
    if not _GROUP.search(value):
        return _norm(value)
    return _norm(re.sub(r"([上中下](?:篇|册|部|半|卷)?|[一二三]|\d+)[）)】\]]?\s*[:：_·—\-（(【\[]",
                        r"\1|", value))


def _number(value):
    if value.isdecimal():
        return int(value[:6])
    units = {"十": 10, "百": 100}
    n = part = 0
    for ch in value.replace("两", "二").replace("〇", "零"):
        if ch in units:
            n += (part or 1) * units[ch]
            part = 0
        elif ch in "零一二三四五六七八九":
            part = "零一二三四五六七八九".index(ch)
    return n + part


def _numbers(value):
    parts = re.findall(_NUM, value)
    if len(parts) == 1 and re.fullmatch("[一二三四五六七八九]{2,4}", value):
        parts = list(value)
    ids = [_number(p) for p in parts]
    if len(ids) == 2 and re.search("[至到~—-]", value) and 0 < ids[1]-ids[0] <= 100:
        return set(range(ids[0], ids[1]+1))
    return set(ids)


def _terms(text):
    # Exact distinctive phrases, never isolated common exam vocabulary.
    text = _STRICT.sub(",", text)
    parts = re.split(r"[^\w]+|重点出|重点考|辨析题|出一些|比较|涉及|以及|或者|中的|与|和|的|及|请|只考|仅考|围绕|聚焦|针对|严格|限于|主要|重点|着重|关于|考查|考察|题型|范围|出题", text)
    return [word for part in parts for word in _GENERIC.split(part)
            if len(word) >= 2 and not word.isdecimal() and word not in {"定理", "引理", "性质", "题目", "相关"}]


def _score(text, terms):
    return max((len(term) for term in terms if term in text), default=0)


@dataclass
class Scope:
    mode: str
    entries: list = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    gaps: list[str] = field(default_factory=list)
    prerequisite_ids: set[str] = field(default_factory=set)


def _blocks(entry, nodes, by_section, warnings, *, title_only, by_chapter):
    """Keep headings and their bodies together, splitting mixed boundary chunks."""
    name = _norm_title(entry["filename"].rsplit(".",1)[0])
    name_match = _GROUP.search(name)
    name_numbers = _numbers(name_match[1]) if name_match and name_match[2] != "页" else set()
    number = next(iter(name_numbers)) if len(name_numbers) == 1 else None
    if not name_match and (m := re.match(r"^(?:ch(?:apter)?)?(\d{1,2})(?!\d)", name)):
        number = int(m[1])
    title = name
    parent_chapter = bool(name_match and name_match[2] == "章")
    roots = set()
    heads = {}
    ends = {}
    page_hints = {}
    active_end = None
    for node in nodes:
        if node.get("is_fallback_root"):
            continue
        head = _norm_title(node["title"])
        start = node.get("chunk_start", node.get("ordinal"))
        end = node.get("chunk_end")
        if not isinstance(start, int):
            continue
        if node.get("is_page_hint"):
            page_hints[start] = head
            continue
        if node.get("level") == 1:
            roots.add(start)
        if title_only or _HEAD.match(head) or (by_section and re.match(rf"^(第{_NUM}节|\d+\.\d+)",head)):
            if start not in heads:
                heads[start] = head
                if isinstance(end, int) and end >= start:
                    ends[start] = end
    previous = 0
    blocks = []
    for row in entry["all_rows"]:
        try:
            loc = json.loads(row["locator_json"] or "{}")
            page = int(loc.get("page") or loc.get("slide") or 0)
        except (TypeError, ValueError, AttributeError):
            page = 0
        if page and page > previous + 1 and len(warnings) < 20:
            warnings.append(f"《{entry['filename']}》第 {previous+1}–{page-1} 页解析缺文，请核对原件。")
        previous = max(previous,page)
        text = row["text"].strip()
        toc_rows = re.findall(r"(?:\.{3,}|…{2,})\s*\d+\s*$", text, re.M)
        if not text or len(toc_rows) >= 2 or toc_rows and re.search(r"目录|contents",text[:60],re.I):
            continue
        if re.fullmatch(r"[\[【（( ]*(?:OCR\s*)?(?:缺文|识别失败|无法识别|无正文|空白页|模糊|未识别|缺失)[】\]）) ]*",text,re.I):
            warnings.append(f"《{entry['filename']}》第 {page} 页解析缺文。")
            continue
        lines = text.splitlines()
        explicit = []
        for i, raw in enumerate(lines):
            line = re.sub(r"^\[(?:第\d+页|幻灯片\s*\d+)\]\s*", "", raw.strip())
            if len(line) > 120:
                continue
            head = _norm_title(line)
            heading = is_section_heading(line) or re.match(r"^(?:chapter|ch)\d+", head)
            if (heading or re.match(rf"^{_NUM}(?:章|讲|单元)", head)) and (
                title_only or _HEAD.match(head) or by_section and re.match(rf"^(第{_NUM}节|\d+\.\d+)",head)
            ):
                explicit.append((i,head))
        ordinal = row["ordinal"]
        if active_end is not None and ordinal > active_end:
            number, title, active_end, parent_chapter = None, "", None, False
        if not explicit and ordinal in heads:
            explicit.append((0,heads[row["ordinal"]]))
        if not explicit or explicit[0][0] > 0:
            explicit.insert(0,(0,""))
        for idx,(start,head) in enumerate(explicit):
            end = explicit[idx+1][0] if idx+1<len(explicit) else len(lines)
            if head and by_chapter and not by_section:
                if re.match(rf"^(?:第?{_NUM}章|chapter\d+)", head):
                    parent_chapter = True
                elif parent_chapter and re.match(rf"^第?{_NUM}讲", head):
                    if ordinal in roots and heads.get(ordinal) == head:
                        parent_chapter = False  # A top-level lecture overrides a filename hint.
                    else:
                        head = ""  # Preserve a lecture nested inside a real chapter.
            if head:
                outline_head = heads.get(ordinal, "")
                # Printed and body titles can differ in length or punctuation.
                # Apply the stored end only to that chapter, not the next
                # heading sharing its first chunk.
                printed, actual = _HEAD.match(outline_head), _HEAD.match(head)
                same_number = printed and actual and ("讲" in printed[0]) == ("讲" in actual[0]) and (
                    _number(next(g for g in printed.groups() if g))
                    == _number(next(g for g in actual.groups() if g))
                )
                active_end = ends.get(ordinal) if outline_head == head or same_number else None
                title = head
                m = re.match(rf"^(?:第|chapter|ch)?({_NUM})",head)
                number = _number(m[1]) if m else None
            body = "\n".join(lines[start:end]).strip()
            if body:
                blocks.append((number, title, page, dict(row, text=body, page_hint=page_hints.get(ordinal, ""))))
    return blocks


def _chapter_title(title):
    title = _GROUP.sub("", _FILE_SUFFIX.sub("", title)).strip("._-")
    title = re.sub(r"^(?:ch(?:apter)?)?\d+[.、_-]?", "", title)
    return _PART.sub("", title.partition("|")[0]).rstrip("._-")


def _split_titles(matches):
    """Group complementary part labels, not all files sharing a number."""
    groups = defaultdict(lambda: defaultdict(set))
    for _, _, title, _ in matches:
        label = _FILE_SUFFIX.sub("", title)
        match = _GROUP.search(label)
        if not match:
            continue
        suffix, separator, _ = label[match.end():].strip("._-").partition("|")
        part = _PART.search(suffix)
        if not part:
            continue
        numbered = part[0][0] not in "上中下"
        core = _chapter_title(title) if separator or numbered else ""
        key = (label[:match.start()], match[2], core, "number" if numbered else part[0][1:])
        groups[key][part[0]].add(title)
    return [set().union(*parts.values()) for parts in groups.values()
            if len(parts) > 1 and all(len(names) == 1 for names in parts.values())]


def _unit(title):
    label = _GROUP.search(title)
    if label:
        return label[2]
    return "章" if re.match(r"^(?:chapter|ch)\d+", title) else ""


def route_scope(entries, outlines, instruction: str) -> Scope | None:
    # Keep phrase boundaries for title matching while joining spaced chapter labels.
    query = unicodedata.normalize("NFKC", instruction).lower().strip()
    if not query:
        return None
    query = re.sub(rf"(?<=[第{_DIGITS}、,])\s+(?=[{_DIGITS}章讲节页、,])", "", query)
    strict = bool(_STRICT.search(query))
    query = _EXCLUSION.sub(",", query)
    primary, extra = query, ""
    if match := _PREREQ.search(query):
        primary, extra = query[:match.start()], query[match.end():]
    decimals = set(_DECIMAL.findall(primary)) if (strict or "节" in primary or _FOCUS.search(primary)) else set()
    if decimals:
        primary = _DECIMAL.sub(",", primary)
    numbers, pages = set(), set()
    units = defaultdict(set)
    by_section = bool(decimals)
    for match in _GROUP.finditer(primary):
        (pages if match[2] == "页" else numbers).update(_numbers(match[1]))
        if match[2] in ("章", "讲"):
            for number in _numbers(match[1]):
                units[number].add(match[2])
        by_section |= match[2] == "节"
    topic = _GROUP.sub(",", primary)
    # An explicit chapter title disambiguates its number. Without a chapter
    # number, the course name alone cannot authorize the whole handout.
    named_chapter = ""
    if "中的" in topic:
        chapter_topic, narrower = topic.rsplit("中的", 1)
        named_chapter = _norm(chapter_topic.rsplit(",", 1)[-1]) if numbers else ""
        if named_chapter:
            topic = chapter_topic
        elif _terms(narrower):
            topic = narrower
    terms = _terms(topic)
    # A one-character chapter title is meaningful only as an exact label
    # beside an explicit chapter number. Never search for it in OCR prose.
    short_title = ""
    if len(numbers) == 1 and not terms and (chapter := _GROUP.search(primary)):
        tail = _norm(primary[chapter.end():]).strip("，,。")
        if re.fullmatch(r"[\u4e00-\u9fff]", tail) and tail not in "的和与及":
            short_title = tail
    explicit_title = re.search(r"[《「“](.*?)[》」”]", primary)
    if not numbers and not pages and not decimals and not (_FOCUS.search(primary) or strict or explicit_title
                                          or re.search(r"超纲|课外|资料外|只问|出一?套.*题", primary) and terms):
        # Plain named topics may match a title. Style and quantity prompts stay balanced.
        if not any(_score(_norm(t), terms) for e in entries for t in
                   [e["filename"], *(n["title"] for n in outlines.get(e["id"], []))]):
            return None
    result = Scope("strict_scope" if strict else "focus_with_prereq")
    candidates = defaultdict(list)
    alternatives = []
    title_only = not numbers and not pages and not decimals
    found_pages = set()
    local_hits = []
    # OCR often separates a subject and the requested aspect across lines.
    # Only recover a distinctive stem, never match a common suffix on its own.
    strong_terms = {re.sub(r"(?:成因|原因|过程|机制|特点|影响|作用|防护|现象|条件|关系)$", "", t)
                    for t in terms}
    strong_terms = {t for t in strong_terms if len(t) >= 3 and t not in {"知识点", "计算题", "知识体系"}}
    for entry in entries:
        blocks = _blocks(entry, outlines.get(entry["id"], []), by_section, result.warnings,
                         title_only=title_only, by_chapter="章" in primary)
        for num, title, page, row in blocks:
            unit = ""
            if num in units:
                unit = _unit(title)
                if unit not in units[num] and (unit or len(units[num]) > 1):
                    # A same-number lecture can be related context, never a
                    # substitute for a requested chapter (or vice versa).
                    if not strict and (not pages or page in pages):
                        alternatives.append((num, entry, title, row))
                    continue
                unit = unit or next(iter(units[num]))
            head = _norm(row["text"].splitlines()[0][:80])
            score = int(short_title == _chapter_title(title)) if short_title else _score(title, terms)
            if title_only and num is None and title == _norm(entry["filename"].rsplit(".", 1)[0]):
                # No chapter boundary. A filename hit alone is too broad for
                # local OCR evidence unless the user named the whole file.
                if title not in terms:
                    score = 0
            # OCR has no reliable chapter boundary. Use a positive local hit
            # only, never inherit a page hint as the title of later pages.
            local_score = 0
            if num is None and (not pages or page in pages):
                local_score = _score(row["page_hint"], terms) or _score(_norm(row["text"]), strong_terms)
            if decimals:
                decimal = _DECIMAL.match(title)
                if decimal and decimal[1] in decimals and (not pages or page in pages):
                    found_pages.add(page)
                    candidates[decimal[1]].append((score, entry, title, row))
                continue
            if not title_only and (not numbers or num in numbers) and (not pages or page in pages):
                found_pages.add(page)
                candidates[(num, unit) if unit else num].append((score, entry, title, row))
            elif numbers and local_score:
                local_hits.append((entry, row))
            elif title_only and (score or _score(head, terms) or local_score):
                candidates[num].append((score, entry, title, row))
            else:
                alternatives.append((num, entry, title, row))
    if pages - found_pages:
        missing = "、".join(str(n) for n in sorted(pages - found_pages)[:15])
        result.warnings.append(f"指定范围第 {missing} 页缺少可用正文，请核对页码或 OCR 结果。")
    selected = defaultdict(list)
    for key, matches in candidates.items():
        num, unit = key if isinstance(key, tuple) else (key, "章")
        # Resolve collisions by topic membership across a set of titles.
        # A shorter positive title is still evidence, not a losing rank.
        split_groups = _split_titles(matches)
        positive = {t for score, _, t, _ in matches if score}
        if named_chapter:
            exact = {title for _, _, title, _ in matches if _chapter_title(title) == named_chapter}
            positive = exact or positive
        for titles in split_groups:
            if titles & positive:
                positive.update(titles)
        matched_titles = {_chapter_title(t) for t in positive}
        matched_titles.discard("")
        if numbers and not matched_titles:
            titles = {_chapter_title(m[2]) for m in matches} - {""}
            split = any({t for _, _, t, _ in matches} <= group for group in split_groups)
            if len(titles) > 1 and not split:
                result.gaps.append(f"第{num}{unit}存在同号资料，请补充标题或缩小选择。")
                continue
            if explicit_title or short_title or terms and len(numbers) == 1 and not any(
                _score(_norm(m[3]["text"]), terms) for m in matches
            ):
                result.gaps.append(f"第{num}{unit}与指定主题不符，请核对标题。")
                continue
        for score, entry, title, row in matches:
            if numbers and matched_titles and title not in positive:
                alias = _chapter_title(title)
                if alias not in matched_titles:
                    continue
            selected[entry["id"]].append(row)
    for section in sorted(decimals - set(candidates)):
        result.gaps.append(f"第{section}节未找到对应正文。")
    # A single otherwise unlocated topic may be evidenced by OCR body
    # text. Never use that inference to fill a second missing chapter.
    if not candidates and len(numbers) == 1 and sum(map(len, units.values())) <= 1 and local_hits and not decimals:
        for entry, row in local_hits:
            selected[entry["id"]].append(row)
        result.warnings.append("扫描正文命中指定主题，未识别到可靠章号，仅采用命中片段。")
    elif not decimals:
        for num in sorted(numbers):
            for unit in sorted(units.get(num) or {""}):
                if ((num, unit) if unit else num) not in candidates:
                    result.gaps.append(f"第{num}{unit or '章'}未找到对应正文。")
    if not selected:
        result.gaps.append("所选资料没有目标范围的可靠依据，请补充资料或更改范围。")
        return result
    prerequisites = defaultdict(list)
    if not strict:
        prereq_nums = {(n, m[2]) for m in _GROUP.finditer(extra) for n in _numbers(m[1])}
        prereq_terms = _terms(_GROUP.sub(",", extra))
        named = re.compile(r"(?:由|参见|依据|依赖|先修|用到|使用|根据|应用|利用|需要|回顾|借助|引用)([\w-]{2,18}?(?:定理|引理|法则|公式))")
        for rows in selected.values():
            for row in rows:
                for ref in re.finditer(r"(?:参见|回顾|先修|依赖|见)(第?[\d一二三四五六七八九十百]+[章讲])", _norm(row["text"])):
                    prereq_nums.update((n, ref[1][-1]) for n in _numbers(ref[1]))
                prereq_terms.extend(named.findall(_norm(row["text"])))
        prereq_terms = set(prereq_terms)
        for num, entry, title, row in alternatives:
            related_topic = (num in units and _PREREQ.search(query) and _chapter_title(title) in terms)
            if ((num, _unit(title)) in prereq_nums or related_topic or _score(title, prereq_terms)
                    or _score(_norm(row["text"][:120]), prereq_terms)):
                prerequisites[entry["id"]].append(row)
                result.prerequisite_ids.add(entry["id"])
    for group in (selected, prerequisites):
        for entry in entries:
            rows = group.get(entry["id"])
            if rows:
                result.entries.append(dict(entry, all_rows=rows, is_short_doc=False, is_exam_file=False,
                                           is_answer_key=False, prerequisite=group is prerequisites,
                                           total_chars=sum(len(r["text"]) for r in rows)))
    return result
