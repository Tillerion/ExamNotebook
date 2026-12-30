"""Request-local observation of the chapter selector. Never persisted or used to generate."""
from collections import Counter
from dataclasses import asdict, replace
import hashlib
import json
import re

from .grounding import (
    GroundedChunk, _CONTENTS_PAGE, _CONTINUATION, _PAGE_HEADING, _PAGE_LINK, _format_locator,
)


class CandidateTrace:
    def __init__(self, expanded: bool):
        self.expanded = expanded
        self.selected = []
        self.files = {}
        self.limits = {}
        self.linked = set()
        self.pool = []

    def ranked(self, sid, name, rows, ranked, count, chars, total):
        self.total = total
        self.limits[sid] = (count, chars)
        if not self.expanded:
            return
        self.files[sid] = (name, rows, ranked)
        # Conservatively freeze both sides of every possible continuation or
        # answer edge. A preview must never split a bundle to fit a new hit.
        for i, row in enumerate(rows):
            heading = _PAGE_HEADING.sub("", row["text"].strip(), count=1)
            if (_PAGE_LINK.match(heading) or _CONTINUATION.match(heading)
                    or re.search(r"答案|解析|详析|解答|评分细则", heading.partition("\n")[0])):
                self.linked.add(row["id"])
                if i:
                    self.linked.add(rows[i - 1]["id"])

    def bind(self, bundle, budget, config, prompt, system):
        self.bundle = bundle
        self.budget = budget
        self.signature = hashlib.sha256(json.dumps(
            [config, asdict(budget), self.limits, self.selected, prompt, system], sort_keys=True,
        ).encode()).hexdigest()

    def prepare(self, snapshot, required):
        if len(self.selected) >= 80:
            return "已选段达到或超过 80 条，仅显示基线。"
        if not self.selected:
            return "没有基线摘录，无法验证同预算对照。"
        selected = set(self.selected)
        originals = {}
        queues = []
        for sid, (name, rows, ranked) in self.files.items():
            for row in rows:
                if row["id"] in selected:
                    originals[row["id"]] = self._item(sid, name, row)
            queues.append(self._extras(sid, name, ranked, selected))
        if len(originals) != len(self.selected):
            return "无法核对入选段身份，仅显示基线。"
        self.pool = [originals[key] for key in self.selected]
        self.fixed = [i for i, key in enumerate(self.selected) if required or key in self.linked]
        base = list(range(len(self.selected)))
        if ([item[1] for item in self.pool] != self.bundle.chunks or not self._fits(base)
                or any(len(chunk.text) < 2 for _, chunk in self.pool)):
            return "基线片段过短、已裁切或预算无法复现，仅显示基线。"
        seen = {c.text for _, c in self.pool}
        while queues and len(self.pool) < 80:
            remaining = []
            for queue in queues:
                for key, chunk in queue:
                    if chunk.text not in seen:
                        self.pool.append((key, chunk))
                        seen.add(chunk.text)
                        remaining.append(queue)
                        break
                if len(self.pool) == 80:
                    break
            queues = remaining
        if len(self.pool) == len(base):
            return "同批文件没有可独立比较的额外候选，仅显示基线。"
        snapshot["extra"] = []
        for i, (_, chunk) in enumerate(self.pool):
            if i < len(base):
                item = snapshot["sources"][i]
            else:
                item = dict(id=chunk.source_id, filename=chunk.filename, location=chunk.locator_label,
                            version=snapshot["versions"][chunk.source_id])
                snapshot["extra"].append(item)
            # Always withhold at least one character, even for short passages.
            item.update(excerpt=chunk.text[:min(120, len(chunk.text) - 1)],
                        length=len(chunk.text), fixed=i in self.fixed)
        self.signature = [self.signature, self.total, self.fixed,
                          [(key, hashlib.sha256(c.text.encode()).hexdigest()) for key, c in self.pool]]
        return None

    @staticmethod
    def _item(sid, name, row):
        return row["id"], GroundedChunk(
            sid, name, _format_locator(row["locator_json"]), row["text"].strip(),
            source_version=row["source_version"] if "source_version" in row.keys() else 0,
            chunk_id=row["id"],
        )

    def _extras(self, sid, name, ranked, selected):
        for row in ranked:
            if row["id"] in selected or row["id"] in self.linked:
                continue
            text = row["text"].strip()
            if len(text) >= 2 and not _CONTENTS_PAGE.search(_PAGE_HEADING.sub("", text, count=1)):
                yield self._item(sid, name, row)

    def _fits(self, indices):
        if len(indices) > self.budget.max_chunks:
            return False
        counts, costs = Counter(), Counter()
        chunks = [self.pool[i][1] for i in indices]
        used = 0
        for n, chunk in enumerate(chunks, 1):
            sid, name, loc = chunk.source_id, chunk.filename, chunk.locator_label
            counts[sid] += 1
            costs[sid] += len(chunk.text) + len(name) + len(loc) + 20
            used += len(f"[S{n}] {name} ({loc}):\n{chunk.text}\n") + 1
            limit, chars = self.limits[sid]
            if counts[sid] > limit or costs[sid] > chars or used > self.total:
                return False
        context = replace(self.bundle, chunks=chunks).render_prompt_context(max_chars=self.budget.max_chars)
        return all(f"[S{n}] {c.filename} ({c.locator_label}):\n{c.text}" in context
                   for n, c in enumerate(chunks, 1))

    def compare(self, order):
        chosen = list(self.fixed)
        for i in order:
            if i not in chosen and self._fits([*chosen, i]):
                chosen.append(i)

        def pages(indices):
            return {(self.pool[i][1].source_id, self.pool[i][1].locator_label): i for i in indices}

        before, after = pages(range(len(self.selected))), pages(chosen)
        return dict(selected=chosen, gained=[i for key, i in after.items() if key not in before],
                    lost=[i for key, i in before.items() if key not in after])
