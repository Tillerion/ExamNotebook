"""Reusable synthetic Chinese knowledge corpus and labeled evaluation fixtures."""

from __future__ import annotations

import json
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from backend.workspace.common import WorkspaceError
from backend.workspace.knowledge.contracts import (
    INDEX_VERSION,
    MAX_CANDIDATE_CHUNKS,
    MAX_SELECTED_SOURCES,
    Locator,
    PdfLocator,
    StoredChunk,
    TextLocator,
)

FIXTURE_DIR = Path(__file__).resolve().parent
CORPUS_PATH = FIXTURE_DIR / "canonical_corpus.json"


@dataclass(frozen=True, slots=True)
class EvaluationCase:
    case_id: str
    split: Literal["calibration", "holdout"]
    positive: bool
    question: str
    course_key: str
    notebook_id: str
    selected_keys: tuple[str, ...]
    selected_source_ids: tuple[str, ...]
    expected_source_key: str | None
    expected_source_id: str | None
    expected_locator: Locator | None


@dataclass(frozen=True, slots=True)
class EvaluationFixturePack:
    raw: dict[str, Any]
    all_chunks: tuple[StoredChunk, ...]
    current_source_versions: dict[str, int]
    source_ids_by_key: dict[str, str]
    notebook_ids_by_key: dict[str, str]
    cases: tuple[EvaluationCase, ...]

    @property
    def calibration_cases(self) -> tuple[EvaluationCase, ...]:
        return tuple(case for case in self.cases if case.split == "calibration")

    @property
    def holdout_cases(self) -> tuple[EvaluationCase, ...]:
        return tuple(case for case in self.cases if case.split == "holdout")


def _parse_locator(payload: dict[str, Any] | None) -> Locator | None:
    if payload is None:
        return None
    if payload["kind"] == "pdf":
        return PdfLocator(kind="pdf", page=payload["page"])
    return TextLocator(
        kind="text",
        line_start=payload["line_start"],
        line_end=payload["line_end"],
    )


def locator_matches(actual: Locator, expected: Locator) -> bool:
    """Verify exact physical PDF page or overlapping text physical line span."""
    if isinstance(actual, PdfLocator) and isinstance(expected, PdfLocator):
        return actual.page == expected.page
    if isinstance(actual, TextLocator) and isinstance(expected, TextLocator):
        return (
            actual.line_start <= expected.line_end
            and actual.line_end >= expected.line_start
        )
    return False


def filter_candidate_chunks(
    chunks: Sequence[StoredChunk],
    *,
    notebook_id: str,
    selected_source_ids: Collection[str],
    current_source_versions: Mapping[str, int],
    index_version: int = INDEX_VERSION,
) -> list[StoredChunk]:
    """In-memory test helper mirroring P2-03 SQL candidate scoping and version checks."""
    selected = frozenset(selected_source_ids)
    if len(selected) > MAX_SELECTED_SOURCES:
        raise WorkspaceError(
            422,
            "retrieval_budget_exceeded",
            f"单次最多选择 {MAX_SELECTED_SOURCES} 份资料，请缩小检索范围。",
        )
    if not selected:
        return []

    filtered = [
        chunk
        for chunk in chunks
        if chunk.notebook_id == notebook_id
        and chunk.source_id in selected
        and current_source_versions.get(chunk.source_id) == chunk.source_version
        and chunk.index_version == index_version
    ]
    if len(filtered) > MAX_CANDIDATE_CHUNKS:
        raise WorkspaceError(
            422,
            "retrieval_budget_exceeded",
            f"候选文本块超出上限（{MAX_CANDIDATE_CHUNKS} 块），请减少所选资料后重试。",
        )
    filtered.sort(key=lambda item: (item.source_id, item.ordinal, item.id))
    return filtered


def load_evaluation_fixture_pack() -> EvaluationFixturePack:
    """Load synthetic sources, distractors, in-memory StoredChunks, and 20 labeled cases."""
    raw = json.loads(CORPUS_PATH.read_text(encoding="utf-8"))
    notebook_ids_by_key = {
        key: course["notebook_id"] for key, course in raw["courses"].items()
    }
    source_ids_by_key = {
        key: src["source_id"] for key, src in raw["sources"].items()
    }
    current_source_versions = {
        src["source_id"]: src["current_version"] for src in raw["sources"].values()
    }

    chunks: list[StoredChunk] = []
    for source_key, src in raw["sources"].items():
        source_id = src["source_id"]
        notebook_id = src["notebook_id"]
        filename = src["filename"]
        current_version = src["current_version"]

        if "pages" in src:
            for ordinal, page_entry in enumerate(src["pages"], start=1):
                chunks.append(
                    StoredChunk(
                        id=f"{source_key.lower()}-v{current_version}-iv{INDEX_VERSION}-p{page_entry['page']}",
                        notebook_id=notebook_id,
                        source_id=source_id,
                        source_version=current_version,
                        index_version=INDEX_VERSION,
                        ordinal=ordinal,
                        locator=PdfLocator(kind="pdf", page=page_entry["page"]),
                        text=page_entry["text"],
                        filename=filename,
                    )
                )

        if "old_version_pages" in src:
            for idx, stale in enumerate(src["old_version_pages"], start=1):
                chunks.append(
                    StoredChunk(
                        id=(
                            f"{source_key.lower()}-stale-{idx}-v{stale['source_version']}"
                            f"-iv{stale['index_version']}-p{stale['page']}"
                        ),
                        notebook_id=notebook_id,
                        source_id=source_id,
                        source_version=stale["source_version"],
                        index_version=stale["index_version"],
                        ordinal=idx,
                        locator=PdfLocator(kind="pdf", page=stale["page"]),
                        text=stale["text"],
                        filename=filename,
                    )
                )

        if "file" in src and "line_chunks" in src:
            lines = (FIXTURE_DIR / src["file"]).read_text(encoding="utf-8").splitlines()
            for entry in src["line_chunks"]:
                start = entry["line_start"]
                end = entry["line_end"]
                excerpt = "\n".join(lines[start - 1 : end])
                chunks.append(
                    StoredChunk(
                        id=f"{source_key.lower()}-v{current_version}-iv{INDEX_VERSION}-l{start}_{end}",
                        notebook_id=notebook_id,
                        source_id=source_id,
                        source_version=current_version,
                        index_version=INDEX_VERSION,
                        ordinal=entry["ordinal"],
                        locator=TextLocator(kind="text", line_start=start, line_end=end),
                        text=excerpt,
                        filename=filename,
                    )
                )

        if "chunks" in src:
            for entry in src["chunks"]:
                chunks.append(
                    StoredChunk(
                        id=(
                            f"{source_key.lower()}-v{current_version}-iv{INDEX_VERSION}"
                            f"-o{entry['ordinal']}"
                        ),
                        notebook_id=notebook_id,
                        source_id=source_id,
                        source_version=current_version,
                        index_version=INDEX_VERSION,
                        ordinal=entry["ordinal"],
                        locator=TextLocator(
                            kind="text",
                            line_start=entry["line_start"],
                            line_end=entry["line_end"],
                        ),
                        text=entry["text"],
                        filename=filename,
                    )
                )

    cases: list[EvaluationCase] = []
    for item in raw["cases"]:
        selected_keys = tuple(item["selected"])
        expected_key = item["expected_source"]
        cases.append(
            EvaluationCase(
                case_id=item["case_id"],
                split=item["split"],
                positive=item["positive"],
                question=item["question"],
                course_key=item["course"],
                notebook_id=notebook_ids_by_key[item["course"]],
                selected_keys=selected_keys,
                selected_source_ids=tuple(source_ids_by_key[k] for k in selected_keys),
                expected_source_key=expected_key,
                expected_source_id=(
                    source_ids_by_key[expected_key] if expected_key is not None else None
                ),
                expected_locator=_parse_locator(item["expected_locator"]),
            )
        )

    return EvaluationFixturePack(
        raw=raw,
        all_chunks=tuple(chunks),
        current_source_versions=current_source_versions,
        source_ids_by_key=source_ids_by_key,
        notebook_ids_by_key=notebook_ids_by_key,
        cases=tuple(cases),
    )
