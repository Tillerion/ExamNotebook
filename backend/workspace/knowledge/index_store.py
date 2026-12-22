"""Versioned source index building, concurrency control, and current-chunk loading."""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
import uuid

logger = logging.getLogger(__name__)
from collections.abc import Sequence
from contextlib import nullcontext
from pathlib import Path
from uuid import UUID

from pydantic import TypeAdapter
from starlette.concurrency import run_in_threadpool

from ..common import WorkspaceError, require_notebook, utc_now
from ..db import WorkspaceManager
from ..sources import (
    OBSIDIAN_SOURCE_VISIBLE_SQL,
    IndexedSourceResponse, PdfIndexProgress, require_source, row_to_source_response, source_path,
)
from .chunk import chunk_segments, extract_source_outline
from .contracts import (
    INDEX_VERSION,
    INDEXABLE_KINDS,
    MAX_CANDIDATE_CHUNKS,
    MAX_SELECTED_SOURCES,
    ChunkDraft,
    ExtractedAsset,
    IndexStatus,
    Locator,
    ParsedLocator,
    StoredChunk,
    is_indexable_source,
)
from .embeddings import (
    DEFAULT_EMBEDDING_MODEL,
    embed_passages,
    embed_passages_with_spec,
    resolve_active_embedding_spec,
    save_chunk_embeddings,
)
from .extract import extract_source, extract_source_bundle
from .parsers.base import ImageMethod, load_parser_retrieval_settings
from .parsers.mineru_pdf import MineruPdfCheckpoint
from .parsers.registry import parse_source_with_plugins

MAX_CONCURRENT_INDEX_JOBS = 2

_INDEX_LOCK = threading.Lock()
_ACTIVE_INDEX_SOURCES: set[str] = set()
_LOCATOR_ADAPTER: TypeAdapter[Locator] = TypeAdapter(Locator)
_DEFAULT_EXTRACT_SOURCE = extract_source


def _parse_uuid_str(value: str | UUID, field_name: str) -> str:
    try:
        return str(UUID(str(value)))
    except (ValueError, TypeError, AttributeError) as exc:
        raise WorkspaceError(
            422, "invalid_input", f"{field_name} 必须为有效的 UUID。"
        ) from exc


def _acquire_index_slot(source_id: str) -> None:
    with _INDEX_LOCK:
        if source_id in _ACTIVE_INDEX_SOURCES:
            raise WorkspaceError(
                409, "index_busy", "该资料正在建立索引，请等待当前任务完成。"
            )
        if len(_ACTIVE_INDEX_SOURCES) >= MAX_CONCURRENT_INDEX_JOBS:
            raise WorkspaceError(
                409,
                "index_busy",
                "当前同时进行的索引任务已达上限，请稍后再试。",
            )
        _ACTIVE_INDEX_SOURCES.add(source_id)


def try_acquire_index_slot(source_id: str) -> bool:
    """Try to reserve an active indexing slot for ``source_id`` without raising."""
    with _INDEX_LOCK:
        if source_id in _ACTIVE_INDEX_SOURCES:
            return False
        if len(_ACTIVE_INDEX_SOURCES) >= MAX_CONCURRENT_INDEX_JOBS:
            return False
        _ACTIVE_INDEX_SOURCES.add(source_id)
        return True


def available_index_slots() -> int:
    """Return the remaining global concurrency slots available for indexing."""
    with _INDEX_LOCK:
        return max(0, MAX_CONCURRENT_INDEX_JOBS - len(_ACTIVE_INDEX_SOURCES))


def active_index_source_ids() -> frozenset[str]:
    """Return a snapshot of source IDs currently holding an active index slot."""
    with _INDEX_LOCK:
        return frozenset(_ACTIVE_INDEX_SOURCES)


def is_source_indexing_active(source_id: str) -> bool:
    """Return whether ``source_id`` currently holds an active indexing slot."""
    with _INDEX_LOCK:
        return source_id in _ACTIVE_INDEX_SOURCES


def _release_index_slot(source_id: str) -> None:
    with _INDEX_LOCK:
        _ACTIVE_INDEX_SOURCES.discard(source_id)


def release_index_slot(source_id: str) -> None:
    """Public wrapper to release a previously acquired indexing slot."""
    _release_index_slot(source_id)


def enqueue_source_index_job(
    connection: sqlite3.Connection,
    *,
    notebook_id: str,
    source_id: str,
    source_version: int,
) -> bool:
    """Persist a durable queued indexing job inside an active SQLite write transaction."""
    now = utc_now()
    cursor = connection.execute(
        "INSERT INTO source_index_jobs "
        "(source_id, notebook_id, source_version, state, requested_at, updated_at) "
        "VALUES (?, ?, ?, 'queued', ?, ?) "
        "ON CONFLICT(source_id) DO NOTHING",
        (source_id, notebook_id, source_version, now, now),
    )
    return cursor.rowcount == 1


def _delete_index_job_in_tx(
    connection: sqlite3.Connection,
    *,
    notebook_id: str,
    source_id: str,
    source_version: int,
) -> None:
    connection.execute(
        "DELETE FROM source_index_jobs "
        "WHERE source_id = ? AND notebook_id = ? AND source_version = ?",
        (source_id, notebook_id, source_version),
    )


def _mark_existing_job_running(
    manager: WorkspaceManager,
    *,
    initial_root: Path,
    notebook_id: str,
    source_id: str,
    source_version: int,
) -> None:
    """If a durable queued job exists for this source version, mark it running."""
    with manager.lease() as store:
        if store.root != initial_root:
            raise WorkspaceError(
                409,
                "workspace_changed",
                "工作区存储目录已变更，请在新工作区重试。",
            )
        with store.transaction(write=True) as conn:
            conn.execute(
                "UPDATE source_index_jobs SET state = 'running', updated_at = ? "
                "WHERE source_id = ? AND notebook_id = ? AND source_version = ?",
                (utc_now(), source_id, notebook_id, source_version),
            )


def _extract_and_chunk(
    kind: str,
    file_path: Path,
    *,
    filename: str | None = None,
    mime: str | None = None,
    manager: WorkspaceManager | None = None,
    parser_id_override: str | None = None,
    image_method: ImageMethod = "auto",
    source_identity: tuple[str, str, int] | None = None,
) -> tuple[list[ChunkDraft], list[ExtractedAsset], str, dict[str, object]]:
    if extract_source is not _DEFAULT_EXTRACT_SOURCE:
        segments = extract_source(kind, file_path)
        return chunk_segments(segments), [], "builtin", {"custom_hook": True}
    if manager is not None:
        with manager.lease() as store:
            with store.transaction() as conn:
                settings = load_parser_retrieval_settings(conn)
            checkpoint = (
                MineruPdfCheckpoint(store, *source_identity)
                if kind in ("pdf", "document", "presentation") and source_identity is not None else None
            )
            # Only image indexing needs model slots from a live read transaction.
            with (store.transaction() if kind == "image" else nullcontext()) as conn:
                bundle, used_parser, detail = parse_source_with_plugins(
                    kind,
                    file_path,
                    filename=filename,
                    mime=mime,
                    conn=conn,
                    settings=settings,
                    parser_id_override=parser_id_override,
                    image_method=image_method,
                    pdf_checkpoint=checkpoint,
                )
    else:
        bundle, used_parser, detail = parse_source_with_plugins(
            kind, file_path, filename=filename, mime=mime,
            parser_id_override=parser_id_override, image_method=image_method,
        )
    if bundle.segmented_pdf_pages is not None:
        detail["segmented_pdf_pages"] = bundle.segmented_pdf_pages
        drafts = chunk_segments(bundle.segments, max_chunks=MAX_CANDIDATE_CHUNKS)
    else:
        drafts = chunk_segments(bundle.segments)
    return drafts, bundle.assets, used_parser, detail


def _record_index_failure(
    manager: WorkspaceManager,
    *,
    initial_root: Path,
    notebook_id: str,
    source_id: str,
    expected_version: int,
    expected_sha256: str,
    expected_kind: str,
    expected_storage_key: str,
    error_message: str | None = None,
) -> None:
    """Persist 'failed' status (and diagnostic reason) unless the same version already has a usable ready index."""
    try:
        with manager.lease() as publish_store:
            if publish_store.root != initial_root:
                return
            with publish_store.transaction(write=True) as conn:
                _delete_index_job_in_tx(
                    conn,
                    notebook_id=notebook_id,
                    source_id=source_id,
                    source_version=expected_version,
                )
                current_row = require_source(conn, notebook_id, source_id)
                if (
                    int(current_row["version"]) != expected_version
                    or str(current_row["sha256"]) != expected_sha256
                    or str(current_row["kind"]) != expected_kind
                    or str(current_row["storage_key"]) != expected_storage_key
                ):
                    return
                if str(current_row["index_status"]) == "ready":
                    has_usable_chunks = (
                        conn.execute(
                            "SELECT 1 FROM source_chunks "
                            "WHERE notebook_id = ? AND source_id = ? "
                            "  AND source_version = ? AND index_version = ? "
                            "LIMIT 1",
                            (notebook_id, source_id, expected_version, INDEX_VERSION),
                        ).fetchone()
                        is not None
                    )
                    if has_usable_chunks:
                        return
                conn.execute(
                    "UPDATE sources SET index_status = 'failed' "
                    "WHERE id = ? AND notebook_id = ?",
                    (source_id, notebook_id),
                )
                if error_message:
                    try:
                        conn.execute(
                            "INSERT INTO source_parse_meta "
                            "(source_id, notebook_id, source_version, parser_id, detail_json, updated_at) "
                            "VALUES (?, ?, ?, 'failed', ?, ?) "
                            "ON CONFLICT(source_id) DO UPDATE SET "
                            "  source_version = excluded.source_version, "
                            "  detail_json = excluded.detail_json, "
                            "  updated_at = excluded.updated_at",
                            (
                                source_id,
                                notebook_id,
                                expected_version,
                                json.dumps({"failed": True, "error": error_message[:300]}, ensure_ascii=False),
                                utc_now(),
                            ),
                        )
                    except sqlite3.OperationalError as exc:
                        if "no such table" in str(exc).lower():
                            logger.warning("Skipping source_parse_meta failure update (legacy schema): %s", exc)
                        else:
                            raise
    except WorkspaceError:
        return


def _load_source_for_index(
    manager: WorkspaceManager, nb_id: str, src_id: str
) -> tuple[Path, int, str, str, str, str, str, Path]:
    with manager.lease() as store:
        initial_root = store.root
        with store.transaction(write=False) as conn:
            row = require_source(conn, nb_id, src_id)
            return (
                initial_root,
                int(row["version"]),
                str(row["sha256"]),
                str(row["kind"]),
                str(row["storage_key"]),
                str(row["filename"]),
                str(row["mime"]),
                source_path(store, row),
            )


def _publish_index_result(
    manager: WorkspaceManager,
    *,
    initial_root: Path,
    notebook_id: str,
    source_id: str,
    source_version: int,
    source_sha256: str,
    source_kind: str,
    source_storage_key: str,
    drafts: list[ChunkDraft],
    assets: Sequence[ExtractedAsset] = (),
    outline: Sequence[dict[str, object]] = (),
    toc_source: str = "heuristic",
    embedded: tuple[str, int, list[bytes]] | None = None,
    parser_id: str = "builtin",
    parse_detail: dict[str, object] | None = None,
) -> IndexedSourceResponse:
    with manager.lease() as publish_store:
        if publish_store.root != initial_root:
            raise WorkspaceError(
                409,
                "workspace_changed",
                "工作区存储目录在索引期间已变更，请在新工作区重试。",
            )
        with publish_store.transaction(write=True) as conn:
            current_row = require_source(conn, notebook_id, source_id)
            if (
                int(current_row["version"]) != source_version
                or str(current_row["sha256"]) != source_sha256
                or str(current_row["kind"]) != source_kind
                or str(current_row["storage_key"]) != source_storage_key
            ):
                raise WorkspaceError(
                    409,
                    "source_changed",
                    "资料在索引期间已变更，请刷新后重试。",
                )
            new_status: IndexStatus = "ready" if drafts else "no_text"
            conn.execute(
                "DELETE FROM source_chunks WHERE notebook_id = ? AND source_id = ?",
                (notebook_id, source_id),
            )
            conn.execute(
                "DELETE FROM source_outlines WHERE notebook_id = ? AND source_id = ?",
                (notebook_id, source_id),
            )
            conn.execute(
                "DELETE FROM source_evidence_assets WHERE notebook_id = ? AND source_id = ?",
                (notebook_id, source_id),
            )
            if drafts:
                chunk_ids = [str(uuid.uuid4()) for _ in drafts]
                conn.executemany(
                    "INSERT INTO source_chunks "
                    "(id, notebook_id, source_id, source_version, index_version, "
                    "ordinal, locator_json, text) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    [
                        (
                            cid,
                            notebook_id,
                            source_id,
                            source_version,
                            INDEX_VERSION,
                            draft.ordinal,
                            draft.locator.model_dump_json(),
                            draft.text,
                        )
                        for cid, draft in zip(chunk_ids, drafts)
                    ],
                )
                outline_list = list(outline)
                conn.execute(
                    "INSERT OR REPLACE INTO source_outlines "
                    "(source_id, notebook_id, source_version, index_version, outline_json, toc_source, node_count, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        source_id,
                        notebook_id,
                        source_version,
                        INDEX_VERSION,
                        json.dumps(outline_list, ensure_ascii=False, separators=(",", ":")),
                        toc_source,
                        len(outline_list),
                        utc_now(),
                    ),
                )
                if embedded is not None and len(embedded[2]) == len(chunk_ids):
                    emb_model, emb_dim, emb_vecs = embedded
                    save_chunk_embeddings(
                        conn,
                        notebook_id=notebook_id,
                        source_id=source_id,
                        source_version=source_version,
                        chunk_ids=chunk_ids,
                        model_name=emb_model,
                        dim=emb_dim,
                        vectors=emb_vecs,
                    )
                referenced_asset_ids = {
                    asset_id
                    for draft in drafts
                    if (asset_id := getattr(draft.locator, "asset_id", None))
                }
                publishable_assets = [
                    asset
                    for asset in assets
                    if asset.asset_id in referenced_asset_ids
                ]
                if publishable_assets:
                    conn.executemany(
                        "INSERT INTO source_evidence_assets "
                        "(id, notebook_id, source_id, source_version, index_version, "
                        "asset_id, part_path, mime, sha256, width, height, location_json) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        [
                            (
                                str(uuid.uuid4()),
                                notebook_id,
                                source_id,
                                source_version,
                                INDEX_VERSION,
                                asset.asset_id,
                                asset.part_path,
                                asset.mime,
                                asset.sha256,
                                asset.width,
                                asset.height,
                                asset.location_json,
                            )
                            for asset in publishable_assets
                        ],
                    )
            conn.execute(
                "UPDATE sources SET index_status = ? "
                "WHERE id = ? AND notebook_id = ?",
                (new_status, source_id, notebook_id),
            )
            try:
                conn.execute(
                    "INSERT INTO source_parse_meta "
                    "(source_id, notebook_id, source_version, parser_id, detail_json, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?) "
                    "ON CONFLICT(source_id) DO UPDATE SET "
                    "  source_version = excluded.source_version, "
                    "  parser_id = excluded.parser_id, "
                    "  detail_json = excluded.detail_json, "
                    "  updated_at = excluded.updated_at",
                    (
                        source_id,
                        notebook_id,
                        source_version,
                        parser_id,
                        json.dumps(parse_detail or {}, ensure_ascii=False),
                        utc_now(),
                    ),
                )
            except sqlite3.OperationalError as exc:
                if "no such table" in str(exc).lower():
                    logger.warning("Skipping source_parse_meta upsert (legacy schema): %s", exc)
                else:
                    raise
            if source_kind == "pdf":
                conn.execute(
                    "DELETE FROM source_mineru_pdf_parts WHERE source_id = ? AND notebook_id = ? "
                    "AND source_version = ?",
                    (source_id, notebook_id, source_version),
                )
            _delete_index_job_in_tx(
                conn,
                notebook_id=notebook_id,
                source_id=source_id,
                source_version=source_version,
            )
            updated_row = require_source(conn, notebook_id, source_id)
            source = row_to_source_response(updated_row)
            detail = parse_detail or {}
            fallback = detail.get("fallback")
            image_method = detail.get("image_method")
            pages = detail.get("segmented_pdf_pages")
            if isinstance(pages, int):
                source.index_pdf_progress = PdfIndexProgress(processed_pages=pages, total_pages=pages)
            return IndexedSourceResponse(
                **source.model_dump(),
                index_parser=parser_id,
                index_fallback=fallback if isinstance(fallback, bool) else None,
                index_image_method=image_method if isinstance(image_method, str) else None,
            )


def _resolve_embedding_spec_for_manager(
    manager: WorkspaceManager,
) -> tuple[str, object | None, str | None]:
    with manager.lease() as store:
        with store.transaction(write=False) as conn:
            return resolve_active_embedding_spec(conn)


async def rebuild_index(
    manager: WorkspaceManager,
    notebook_id: str | UUID,
    source_id: str | UUID,
    *,
    expected_version: int | None = None,
    slot_acquired: bool = False,
    parser_id_override: str | None = None,
    image_method: ImageMethod = "auto",
) -> IndexedSourceResponse:
    """Build and atomically publish versioned chunks for a single owned source.

    When ``slot_acquired=True``, the caller retains slot ownership and is
    responsible for releasing it. Blocking DB work runs in the threadpool.
    """
    nb_id = _parse_uuid_str(notebook_id, "notebook_id")
    src_id = _parse_uuid_str(source_id, "source_id")

    (
        initial_root,
        source_version,
        source_sha256,
        source_kind,
        source_storage_key,
        source_filename,
        source_mime,
        file_path,
    ) = await run_in_threadpool(_load_source_for_index, manager, nb_id, src_id)

    if expected_version is not None and source_version != expected_version:
        raise WorkspaceError(
            409,
            "source_changed",
            "资料在索引期间已变更，请刷新后重试。",
        )

    if not is_indexable_source(
        source_kind, filename=source_filename, mime=source_mime
    ):
        raise WorkspaceError(
            415,
            "index_unsupported",
            "当前资料格式暂不支持建立索引（支持 PDF、Markdown、TXT、DOCX、PPTX、图片与电子表格，旧版 .doc/.ppt 仍可预览和下载原件）。",
        )

    if image_method != "auto" and (
        source_kind != "image" or parser_id_override not in (None, "builtin")
    ):
        raise WorkspaceError(422, "invalid_input", "指定的图片识别方式仅适用于内置图片解析。")

    acquired_locally = False
    if not slot_acquired:
        _acquire_index_slot(src_id)
        acquired_locally = True

    try:
        if acquired_locally:
            await run_in_threadpool(
                _mark_existing_job_running,
                manager,
                initial_root=initial_root,
                notebook_id=nb_id,
                source_id=src_id,
                source_version=source_version,
            )

        try:
            drafts, assets, used_parser, parse_detail = await run_in_threadpool(
                _extract_and_chunk,
                source_kind,
                file_path,
                filename=source_filename,
                mime=source_mime,
                manager=manager,
                parser_id_override=parser_id_override,
                image_method=image_method,
                source_identity=(nb_id, src_id, source_version),
            )
        except WorkspaceError as exc:
            await run_in_threadpool(
                _record_index_failure,
                manager,
                initial_root=initial_root,
                notebook_id=nb_id,
                source_id=src_id,
                expected_version=source_version,
                expected_sha256=source_sha256,
                expected_kind=source_kind,
                expected_storage_key=source_storage_key,
                error_message=exc.message,
            )
            raise
        except Exception as exc:
            await run_in_threadpool(
                _record_index_failure,
                manager,
                initial_root=initial_root,
                notebook_id=nb_id,
                source_id=src_id,
                expected_version=source_version,
                expected_sha256=source_sha256,
                expected_kind=source_kind,
                expected_storage_key=source_storage_key,
                error_message="资料提取过程中出现未预期错误。",
            )
            raise WorkspaceError(
                422, "index_parse_failed", "资料提取过程中出现未预期错误。"
            ) from exc

        toc_source = "heuristic"
        outline: list[dict[str, object]] = []
        if drafts:
            if source_kind == "pdf":
                from .chunk import extract_pdf_native_outline

                outline, toc_source = await run_in_threadpool(
                    extract_pdf_native_outline,
                    file_path,
                    drafts,
                    filename=source_filename,
                )
            else:
                outline = extract_source_outline(
                    drafts,
                    filename=source_filename,
                    source_kind=source_kind,
                )
                toc_source = (
                    "fallback_root"
                    if len(outline) == 1 and outline[0].get("is_fallback_root")
                    else "heuristic"
                )
        embedded = None
        if drafts:
            emb_key, hub_rt, cloud_model = await run_in_threadpool(
                _resolve_embedding_spec_for_manager, manager
            )
            embedded = await run_in_threadpool(
                embed_passages_with_spec,
                [d.text for d in drafts],
                model_storage_key=emb_key,
                hub_runtime=hub_rt,
                cloud_model_id=cloud_model,
            )

        return await run_in_threadpool(
            _publish_index_result,
            manager,
            initial_root=initial_root,
            notebook_id=nb_id,
            source_id=src_id,
            source_version=source_version,
            source_sha256=source_sha256,
            source_kind=source_kind,
            source_storage_key=source_storage_key,
            drafts=drafts,
            assets=assets,
            outline=outline,
            toc_source=toc_source,
            embedded=embedded,
            parser_id=used_parser,
            parse_detail=parse_detail,
        )
    except WorkspaceError as exc:
        if exc.code == "disk_quota":
            await run_in_threadpool(
                _record_index_failure, manager, initial_root=initial_root,
                notebook_id=nb_id, source_id=src_id, expected_version=source_version,
                expected_sha256=source_sha256, expected_kind=source_kind,
                expected_storage_key=source_storage_key, error_message=exc.message,
            )
        raise
    finally:
        if acquired_locally:
            _release_index_slot(src_id)


def load_current_chunks(
    connection: sqlite3.Connection,
    notebook_id: str | UUID,
    selected_source_ids: Sequence[str | UUID],
) -> list[StoredChunk]:
    """Load current-version chunks for explicitly selected owned ready sources in one snapshot."""
    nb_id = _parse_uuid_str(notebook_id, "notebook_id")
    require_notebook(connection, nb_id)

    normalized_ids = [
        _parse_uuid_str(source_id, "selected_source_ids")
        for source_id in selected_source_ids
    ]
    if len(normalized_ids) != len(set(normalized_ids)):
        raise WorkspaceError(422, "invalid_input", "所选资料不能重复。")
    if not normalized_ids:
        return []
    if len(normalized_ids) > MAX_SELECTED_SOURCES:
        raise WorkspaceError(
            413,
            "retrieval_budget_exceeded",
            f"单次最多选择 {MAX_SELECTED_SOURCES} 份资料，请缩小范围后重试。",
        )

    placeholders = ", ".join("?" for _ in normalized_ids)
    source_rows = connection.execute(
        f"SELECT s.id, s.filename, s.version, s.index_status, m.parser_id "
        f"FROM sources AS s LEFT JOIN source_parse_meta AS m "
        f"ON m.source_id = s.id AND m.notebook_id = s.notebook_id AND m.source_version = s.version "
        f"WHERE s.notebook_id = ? AND s.id IN ({placeholders}) "
        f"AND {OBSIDIAN_SOURCE_VISIBLE_SQL}",
        (nb_id, *normalized_ids),
    ).fetchall()
    if len(source_rows) != len(normalized_ids):
        raise WorkspaceError(
            404, "not_found", "所选资料不存在或不属于当前课程。"
        )

    for row in source_rows:
        if str(row["index_status"]) != "ready":
            raise WorkspaceError(
                409,
                "source_not_ready",
                "所选资料尚未建立可用索引，请先建立索引后再提问。",
            )

    count_rows = connection.execute(
        f"SELECT s.id AS source_id, COUNT(c.id) AS chunk_count "
        f"FROM sources AS s "
        f"LEFT JOIN source_chunks AS c "
        f"  ON c.source_id = s.id "
        f" AND c.notebook_id = s.notebook_id "
        f" AND c.source_version = s.version "
        f" AND c.index_version = ? "
        f"WHERE s.notebook_id = ? AND s.id IN ({placeholders}) "
        f"GROUP BY s.id",
        (INDEX_VERSION, nb_id, *normalized_ids),
    ).fetchall()
    counts_by_source = {
        str(row["source_id"]): int(row["chunk_count"]) for row in count_rows
    }
    for sid in normalized_ids:
        if counts_by_source.get(sid, 0) <= 0:
            raise WorkspaceError(
                409,
                "source_not_ready",
                "所选资料缺少当前版本的有效索引块，请重新建立索引。",
            )

    total_chunks = sum(counts_by_source.values())
    if total_chunks > MAX_CANDIDATE_CHUNKS:
        raise WorkspaceError(
            413,
            "retrieval_budget_exceeded",
            f"所选资料的候选文本块总数（{total_chunks}）超出上限（{MAX_CANDIDATE_CHUNKS}），请减少所选资料后重试。",
        )

    chunk_rows = connection.execute(
        f"SELECT c.id, c.notebook_id, c.source_id, c.source_version, "
        f"       c.index_version, c.ordinal, c.locator_json, c.text, s.filename "
        f"FROM source_chunks AS c "
        f"INNER JOIN sources AS s "
        f"  ON s.id = c.source_id "
        f" AND s.notebook_id = c.notebook_id "
        f" AND s.version = c.source_version "
        f"WHERE c.notebook_id = ? "
        f"  AND c.index_version = ? "
        f"  AND s.index_status = 'ready' "
        f"  AND s.id IN ({placeholders}) "
        f"ORDER BY c.source_id ASC, c.ordinal ASC",
        (nb_id, INDEX_VERSION, *normalized_ids),
    ).fetchall()

    # Old local Office and RTF locators defaulted to MinerU. Only trust matching
    # per-version metadata, without rewriting frozen citations or the stored index.
    builtin_ids = {row["id"] for row in source_rows if row["parser_id"] == "builtin"}
    result: list[StoredChunk] = []
    for row in chunk_rows:
        try:
            locator = _LOCATOR_ADAPTER.validate_json(row["locator_json"])
        except Exception as exc:
            raise WorkspaceError(
                500, "corrupt_index", "资料索引定位信息损坏，请重新建立索引。"
            ) from exc
        if isinstance(locator, ParsedLocator) and row["source_id"] in builtin_ids and locator.parser_id == "mineru":
            locator = locator.model_copy(update={"parser_id": "builtin"})
        result.append(
            StoredChunk(
                id=str(row["id"]),
                notebook_id=str(row["notebook_id"]),
                source_id=str(row["source_id"]),
                source_version=int(row["source_version"]),
                index_version=int(row["index_version"]),
                ordinal=int(row["ordinal"]),
                locator=locator,
                text=str(row["text"]),
                filename=str(row["filename"]),
            )
        )
    return result


def load_source_outlines(
    connection: sqlite3.Connection,
    notebook_id: str | UUID,
    selected_source_ids: Sequence[str | UUID],
) -> dict[str, tuple[str, list[dict[str, object]]]]:
    """Load persisted compact outlines keyed by source_id for the selected ready sources."""
    nb_id = _parse_uuid_str(notebook_id, "notebook_id")
    normalized_ids = [
        _parse_uuid_str(source_id, "selected_source_ids")
        for source_id in selected_source_ids
    ]
    if not normalized_ids:
        return {}
    placeholders = ", ".join("?" for _ in normalized_ids)
    rows = connection.execute(
        f"SELECT s.id AS source_id, s.filename, o.outline_json "
        f"FROM sources AS s "
        f"LEFT JOIN source_outlines AS o "
        f"  ON o.source_id = s.id AND o.notebook_id = s.notebook_id "
        f" AND o.source_version = s.version AND o.index_version = ? "
        f"WHERE s.notebook_id = ? AND s.id IN ({placeholders}) "
        f"AND {OBSIDIAN_SOURCE_VISIBLE_SQL} "
        f"ORDER BY s.created_at ASC, s.id ASC",
        (INDEX_VERSION, nb_id, *normalized_ids),
    ).fetchall()
    out: dict[str, tuple[str, list[dict[str, object]]]] = {}
    for row in rows:
        parsed: list[dict[str, object]] = []
        raw_json = row["outline_json"]
        if isinstance(raw_json, str) and raw_json:
            try:
                loaded = json.loads(raw_json)
                if isinstance(loaded, list):
                    parsed = [item for item in loaded if isinstance(item, dict)]
            except ValueError:
                parsed = []
        out[str(row["source_id"])] = (str(row["filename"]), parsed)
    return out


__all__ = [
    "MAX_CONCURRENT_INDEX_JOBS",
    "active_index_source_ids",
    "available_index_slots",
    "enqueue_source_index_job",
    "is_source_indexing_active",
    "load_current_chunks",
    "load_source_outlines",
    "rebuild_index",
    "release_index_slot",
    "try_acquire_index_slot",
]
