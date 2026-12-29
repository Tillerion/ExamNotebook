"""Match generated references to complete entries in a single rendered evidence block."""

from collections.abc import Callable
import re
import sqlite3

from ..knowledge.contracts import INDEX_VERSION
from ..sources import OBSIDIAN_SOURCE_VISIBLE_SQL
from .grounding import CourseEvidenceBundle


def source_names(conn: sqlite3.Connection, notebook_id: str) -> dict[str, tuple[str, int]]:
    # The reader resolves names against the whole course, including unselected files.
    return {r["id"]: (r["filename"], r["version"]) for r in conn.execute(
        f"SELECT s.id, s.filename, s.version FROM sources s WHERE s.notebook_id=? AND {OBSIDIAN_SOURCE_VISIBLE_SQL}",
        (notebook_id,),
    )}


def citation_resolver(
    bundle: CourseEvidenceBundle, context: str, names: dict[str, tuple[str, int]],
    current: dict[str, tuple[str, int]] | None = None, *, numbered: bool = False,
    ready: set[str] | None = None,
) -> Callable[[str], str]:
    """Resolve identity only, never infer that a passage supports an answer."""
    # Walk complete indexed entries in render order. Never search the style
    # sample, blueprint, conversation or arbitrary user text for filenames.
    marker = "【课程已索引资料摘录】\n"
    body = context.partition(marker)[2] if context.count(marker) == 1 else ""
    offset = 0
    numbered_entries = {}
    pages: dict[str, set[str]] = {}
    for n, chunk in enumerate(bundle.chunks, 1):
        entry = f"[S{n}] {chunk.filename} ({chunk.locator_label}):\n{chunk.text.strip()}"
        end = offset + len(entry)
        if not body.startswith(entry, offset) or (len(body) > end and not body.startswith("\n\n", end)):
            break
        offset = end + 2
        if chunk.source_id not in names or names[chunk.source_id][0] != chunk.filename or not chunk.text.strip():
            continue
        if ready is not None and chunk.source_id not in ready:
            continue
        if current is not None and current.get(chunk.source_id) != names[chunk.source_id]:
            continue
        locations = pages.setdefault(chunk.source_id, set())
        match = re.fullmatch(r"第 ([1-9]\d*) 页(?:幻灯片)?", chunk.locator_label)
        if match:
            locations.add(match[1])
        numbered_entries[str(n)] = (chunk.source_id, match[1] if match else None)

    aliases: dict[str, set[str]] = {}
    for sid, (filename, _) in (*names.items(), *(current or {}).items()):
        for alias in (filename, re.sub(r"\.[^.]+$", "", filename)):
            aliases.setdefault(alias.strip().casefold(), set()).add(sid)

    def resolve(raw: str) -> str:
        value = re.sub(r"^(?:依据|来源|出自)[:：]\s*", "", raw.strip()).strip()
        if not value or "\n" in value or "\r" in value:
            return ""
        index = re.fullmatch(r"(?:[Ss]([1-9][0-9]*)|\[[Ss]([1-9][0-9]*)\])", value)
        if index:
            # Reserve both spellings before the case-insensitive filename lookup.
            # Only the original uppercase form can authorize a numbered citation.
            if not numbered or value != value.upper():
                return ""
            key = index[1] or index[2]
            if key not in numbered_entries or f"s{key}" in aliases or f"[s{key}]" in aliases:
                return ""
            sid, page = numbered_entries[key]
            filename = names[sid][0]
            if len(aliases[filename.strip().casefold()]) != 1:
                return ""
            return f"{filename} · P{page}" if page else filename
        suffix = re.search(r"(?:(?:[·•|｜]\s*)?第\s*(\d+)\s*页|(?:[·•|｜]\s*|\s+)[Pp]\.?\s*(\d+))$", value)
        if suffix and value.casefold() in aliases:
            # A literal file title ending in P12 could also mean page 12 of another file.
            return ""
        head = value[:suffix.start()].strip() if suffix else value
        matches = aliases.get(head.casefold(), set())
        if len(matches) != 1:
            return ""
        sid = next(iter(matches))
        if sid not in pages:
            return ""
        filename = names[sid][0]
        if suffix:
            page = (suffix[1] or suffix[2]).lstrip("0")
            return f"{filename} · P{page}" if page in pages[sid] else ""
        return filename

    return resolve


def generated_citations(conn, bundle: CourseEvidenceBundle, context: str, names: dict[str, tuple[str, int]]):
    """Recheck availability in the transaction that writes the generated items."""
    current = source_names(conn, bundle.notebook_id)
    ready = {row["id"] for row in conn.execute(
        """SELECT s.id FROM sources s WHERE s.notebook_id=? AND s.index_status='ready'
           AND EXISTS (SELECT 1 FROM source_chunks c WHERE c.notebook_id=s.notebook_id
                       AND c.source_id=s.id AND c.source_version=s.version AND c.index_version=?)""",
        (bundle.notebook_id, INDEX_VERSION),
    )}
    return citation_resolver(bundle, context, names, current, numbered=True, ready=ready)
