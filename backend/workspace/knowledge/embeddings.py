"""Local offline ONNX embedding engine and SQLite vector storage helpers."""

from __future__ import annotations

import logging
import os
import sqlite3
import threading
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np

from ..common import utc_now

if TYPE_CHECKING:
    from ..db import WorkspaceManager

logger = logging.getLogger(__name__)

DEFAULT_EMBEDDING_MODEL = "BAAI/bge-small-zh-v1.5"
DISABLE_EMBEDDINGS_ENV = "EXAMNOTEBOOK_DISABLE_EMBEDDINGS"
MODEL_CACHE_DIR_ENV = "EXAMNOTEBOOK_MODEL_DIR"
BGE_ZH_QUERY_PREFIX = "为这个句子生成表示以用于检索相关文章："

_TRUTHY = frozenset({"1", "true", "yes", "on"})
_MODEL_LOCK = threading.Lock()
_LOADED_MODELS: dict[str, Any] = {}
_FAILED_MODELS: set[str] = set()
_UNAVAILABLE_FINGERPRINTS: dict[str, tuple[str, int, int, bool]] = {}


def _hf_hub_offline() -> bool:
    return os.environ.get("HF_HUB_OFFLINE", "").strip().lower() in _TRUTHY


def _model_cache_fingerprint(cache_dir: Path | None = None) -> tuple[str, int, int, bool]:
    """Cheap fingerprint of the local model cache directory for recovery detection."""
    target = cache_dir if cache_dir is not None else default_model_cache_dir()
    offline = _hf_hub_offline()
    try:
        st = target.stat()
        count = 0
        with os.scandir(target) as it:
            for _ in it:
                count += 1
        return (str(target), st.st_mtime_ns, count, offline)
    except OSError:
        return (str(target), 0, 0, offline)


def embeddings_disabled() -> bool:
    """Return True when local vector embeddings are explicitly disabled via env."""
    raw = os.environ.get(DISABLE_EMBEDDINGS_ENV, "").strip().lower()
    return raw in _TRUTHY


def default_model_cache_dir() -> Path:
    """Return the local directory outside the repository used to cache ONNX models."""
    override = os.environ.get(MODEL_CACHE_DIR_ENV, "").strip()
    if override:
        return Path(override)
    local_app_data = os.environ.get("LOCALAPPDATA", "").strip()
    base = Path(local_app_data) if local_app_data else Path.home()
    return base / "ExamNotebook" / "models"


def clear_embedding_model_cache() -> None:
    """Reset in-process model handles (primarily for tests)."""
    with _MODEL_LOCK:
        _LOADED_MODELS.clear()
        _FAILED_MODELS.clear()
        _UNAVAILABLE_FINGERPRINTS.clear()


def is_local_embedding_unavailable(model_name: str = DEFAULT_EMBEDDING_MODEL) -> bool:
    """Return True without heavy I/O when the local embedding model is known unavailable.

    Automatically clears the circuit-breaker if the model cache directory changes
    (e.g. user installs weights later) or HF_HUB_OFFLINE is turned off.
    """
    if embeddings_disabled():
        return True
    fp = _model_cache_fingerprint()
    with _MODEL_LOCK:
        if model_name in _LOADED_MODELS:
            return False
        recorded = _UNAVAILABLE_FINGERPRINTS.get(model_name)
        if recorded is not None:
            if recorded == fp:
                return True
            # Cache directory or offline state changed: allow a fresh attempt.
            _UNAVAILABLE_FINGERPRINTS.pop(model_name, None)
            _FAILED_MODELS.discard(model_name)
            return False
        if model_name in _FAILED_MODELS:
            _UNAVAILABLE_FINGERPRINTS[model_name] = fp
            return True
    from ...cloud.policy import CLOUD
    if (CLOUD or fp[3]) and fp[2] == 0:
        with _MODEL_LOCK:
            _UNAVAILABLE_FINGERPRINTS[model_name] = fp
        return True
    return False


def local_model_state() -> str:
    """Read process state without warming the model or downloading weights."""
    if embeddings_disabled():
        return "disabled"
    if DEFAULT_EMBEDDING_MODEL in _LOADED_MODELS:
        return "loaded"
    if DEFAULT_EMBEDDING_MODEL in _FAILED_MODELS or DEFAULT_EMBEDDING_MODEL in _UNAVAILABLE_FINGERPRINTS:
        return "failed"
    return "unverified"


def _get_model(model_name: str = DEFAULT_EMBEDDING_MODEL, *, cache_only: bool = False) -> Any | None:
    if embeddings_disabled():
        return None
    cache_dir = default_model_cache_dir()
    fp = _model_cache_fingerprint(cache_dir)
    with _MODEL_LOCK:
        if model_name in _LOADED_MODELS:
            return _LOADED_MODELS[model_name]
        recorded = _UNAVAILABLE_FINGERPRINTS.get(model_name)
        if recorded is not None:
            if recorded == fp:
                return None
            _UNAVAILABLE_FINGERPRINTS.pop(model_name, None)
            _FAILED_MODELS.discard(model_name)
        elif model_name in _FAILED_MODELS:
            _UNAVAILABLE_FINGERPRINTS[model_name] = fp
            return None
        try:
            from fastembed import TextEmbedding

            from ...cloud.policy import CLOUD
            local_only = cache_only or CLOUD or fp[3]
            if local_only and fp[2] == 0:
                # An unprovisioned offline/cloud cache has no weights. Keep lexical retrieval.
                if not cache_only:
                    _UNAVAILABLE_FINGERPRINTS[model_name] = fp
                return None
            cache_dir.mkdir(parents=True, exist_ok=True)
            options = {"local_files_only": True} if local_only else {}
            model = TextEmbedding(model_name=model_name, cache_dir=str(cache_dir), **options)
            _LOADED_MODELS[model_name] = model
            _UNAVAILABLE_FINGERPRINTS.pop(model_name, None)
            _FAILED_MODELS.discard(model_name)
            return model
        except Exception as exc:  # pragma: no cover - depends on offline host state
            if cache_only:
                # A preview cache miss must not disable a later regular query.
                return None
            logger.warning("Failed to initialize local embedding model %s: %s", model_name, exc)
            _FAILED_MODELS.add(model_name)
            _UNAVAILABLE_FINGERPRINTS[model_name] = _model_cache_fingerprint(cache_dir)
            return None


def is_embedding_available(model_name: str = DEFAULT_EMBEDDING_MODEL) -> bool:
    """Return whether local embedding inference is enabled and ready."""
    return _get_model(model_name) is not None


def _normalize_vector(raw: Any) -> np.ndarray:
    vec = np.asarray(raw, dtype=np.float32).reshape(-1)
    norm = float(np.linalg.norm(vec))
    if norm > 0.0:
        vec = vec / norm
    return vec


def warmup_embedding_model(model_name: str = DEFAULT_EMBEDDING_MODEL) -> bool:
    """Preload the local ONNX embedding model in a background thread so first query is instant."""
    if embeddings_disabled():
        return False
    return _get_model(model_name) is not None


def embed_passages(
    texts: Sequence[str],
    *,
    model_name: str = DEFAULT_EMBEDDING_MODEL,
) -> tuple[str, int, list[bytes]] | None:
    """Embed passage strings into L2-normalized float32 byte blobs."""
    if not texts or embeddings_disabled():
        return None
    model = _get_model(model_name)
    if model is None:
        return None
    try:
        raw_vecs = list(model.embed([t[:1_500] for t in texts]))
    except Exception as exc:  # pragma: no cover
        logger.warning("Passage embedding failed for %s: %s", model_name, exc)
        return None
    if len(raw_vecs) != len(texts):
        return None
    packed: list[bytes] = []
    dim = 0
    for raw in raw_vecs:
        vec = _normalize_vector(raw)
        if dim == 0:
            dim = int(vec.shape[0])
        elif int(vec.shape[0]) != dim:
            return None
        packed.append(vec.tobytes())
    if dim <= 0:
        return None
    return model_name, dim, packed


def embed_query(
    query: str,
    *,
    model_name: str = DEFAULT_EMBEDDING_MODEL,
    cache_only: bool = False,
) -> np.ndarray | None:
    """Embed a user query into a normalized float32 vector."""
    cleaned = query.strip()
    if not cleaned or embeddings_disabled():
        return None
    model = _get_model(model_name, cache_only=True) if cache_only else _get_model(model_name)
    if model is None:
        return None
    prompt = (
        f"{BGE_ZH_QUERY_PREFIX}{cleaned}"
        if "bge-" in model_name.lower() and "zh" in model_name.lower()
        else cleaned
    )
    try:
        raw_vecs = list(model.embed([prompt[:1_500]]))
    except Exception as exc:  # pragma: no cover
        logger.warning("Query embedding failed for %s: %s", model_name, exc)
        return None
    if not raw_vecs:
        return None
    return _normalize_vector(raw_vecs[0])


def resolve_active_embedding_spec(
    connection: sqlite3.Connection | None,
) -> tuple[str, Any | None, str | None]:
    """Return ``(model_storage_key, hub_runtime_or_none, cloud_model_id_or_none)``."""
    if connection is None:
        return DEFAULT_EMBEDDING_MODEL, None, None
    try:
        from ..providers.registry import resolve_slot_runtime
        from .parsers.base import load_parser_retrieval_settings

        settings = load_parser_retrieval_settings(connection)
        if settings.embedding_backend == "provider_slot":
            resolved = resolve_slot_runtime(connection, "embedding")
            if resolved is not None:
                runtime, cloud_model, _ = resolved
                return f"hub:{runtime.id}:{cloud_model}", runtime, cloud_model
    except Exception:
        pass
    return DEFAULT_EMBEDDING_MODEL, None, None


def embed_passages_with_spec(
    texts: Sequence[str],
    *,
    model_storage_key: str,
    hub_runtime: Any | None = None,
    cloud_model_id: str | None = None,
) -> tuple[str, int, list[bytes]] | None:
    """Compute normalized float32 passage embeddings via local ONNX or Provider Hub cloud slot."""
    if not texts:
        return None
    if hub_runtime is not None and cloud_model_id:
        import asyncio
        from ..providers.adapters import run_hub_embeddings

        try:
            raw_vecs = asyncio.run(
                run_hub_embeddings(hub_runtime, model=cloud_model_id, texts=texts)
            )
        except Exception as exc:
            logger.warning("Cloud embedding failed (%s): %s", model_storage_key, exc)
            return None
        if len(raw_vecs) != len(texts):
            return None
        packed: list[bytes] = []
        dim = 0
        for raw in raw_vecs:
            vec = _normalize_vector(raw)
            if dim == 0:
                dim = int(vec.shape[0])
            elif int(vec.shape[0]) != dim:
                return None
            packed.append(vec.tobytes())
        return (model_storage_key, dim, packed) if dim > 0 else None
    return embed_passages(texts, model_name=model_storage_key)


def embed_query_with_spec(
    query: str,
    *,
    model_storage_key: str,
    hub_runtime: Any | None = None,
    cloud_model_id: str | None = None,
) -> np.ndarray | None:
    """Compute normalized float32 query embedding via local ONNX or Provider Hub cloud slot."""
    cleaned = query.strip()
    if not cleaned:
        return None
    if hub_runtime is not None and cloud_model_id:
        import asyncio
        from ..providers.adapters import run_hub_embeddings

        try:
            raw_vecs = asyncio.run(
                run_hub_embeddings(
                    hub_runtime,
                    model=cloud_model_id,
                    texts=[cleaned],
                    timeout_seconds=4.0,
                )
            )
        except Exception as exc:
            logger.warning("Cloud query embedding failed (%s): %s", model_storage_key, exc)
            return None
        if not raw_vecs:
            return None
        return _normalize_vector(raw_vecs[0])
    return embed_query(cleaned, model_name=model_storage_key)


def save_chunk_embeddings(
    connection: sqlite3.Connection,
    *,
    notebook_id: str,
    source_id: str,
    source_version: int,
    chunk_ids: Sequence[str],
    model_name: str,
    dim: int,
    vectors: Sequence[bytes],
) -> None:
    """Persist packed float32 chunk embeddings within an active write transaction."""
    if len(chunk_ids) != len(vectors) or not chunk_ids:
        return
    now = utc_now()
    connection.execute(
        "DELETE FROM source_chunk_embeddings "
        "WHERE notebook_id = ? AND source_id = ? AND model_name = ?",
        (notebook_id, source_id, model_name),
    )
    connection.executemany(
        "INSERT OR REPLACE INTO source_chunk_embeddings "
        "(chunk_id, notebook_id, source_id, source_version, model_name, dim, vector, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        [
            (cid, notebook_id, source_id, source_version, model_name, dim, blob, now)
            for cid, blob in zip(chunk_ids, vectors)
        ],
    )


def load_chunk_embeddings(
    connection: sqlite3.Connection,
    *,
    notebook_id: str,
    source_ids: Sequence[str],
    model_name: str = DEFAULT_EMBEDDING_MODEL,
) -> dict[str, np.ndarray]:
    """Load normalized float32 vectors for the selected sources' current chunks."""
    if not source_ids:
        return {}
    placeholders = ",".join("?" for _ in source_ids)
    rows = connection.execute(
        f"SELECT e.chunk_id, e.dim, e.vector "
        f"FROM source_chunk_embeddings AS e "
        f"INNER JOIN sources AS s "
        f"  ON s.id = e.source_id AND s.notebook_id = e.notebook_id AND s.version = e.source_version "
        f"WHERE e.notebook_id = ? AND e.model_name = ? AND e.source_id IN ({placeholders})",
        (notebook_id, model_name, *source_ids),
    ).fetchall()
    out: dict[str, np.ndarray] = {}
    for row in rows:
        blob = row["vector"]
        dim = int(row["dim"])
        if not blob or dim <= 0:
            continue
        vec = np.frombuffer(blob, dtype=np.float32)
        if vec.shape[0] == dim:
            out[str(row["chunk_id"])] = vec
    return out


def find_sources_missing_embeddings(
    connection: sqlite3.Connection,
    *,
    model_name: str = DEFAULT_EMBEDDING_MODEL,
    limit: int = 8,
) -> list[tuple[str, str, int]]:
    """Return ready sources whose current chunks do not yet have embeddings for ``model_name``."""
    rows = connection.execute(
        "SELECT DISTINCT c.notebook_id, c.source_id, c.source_version "
        "FROM source_chunks AS c "
        "INNER JOIN sources AS s "
        "  ON s.id = c.source_id AND s.notebook_id = c.notebook_id AND s.version = c.source_version "
        "INNER JOIN notebooks AS n ON n.id = s.notebook_id AND n.archived = 0 "
        "LEFT JOIN source_chunk_embeddings AS e "
        "  ON e.chunk_id = c.id AND e.model_name = ? "
        "WHERE s.index_status = 'ready' AND e.chunk_id IS NULL "
        "LIMIT ?",
        (model_name, max(1, int(limit))),
    ).fetchall()
    return [
        (str(row["notebook_id"]), str(row["source_id"]), int(row["source_version"]))
        for row in rows
    ]


def backfill_source_embeddings_sync(
    manager: WorkspaceManager,
    *,
    initial_root: Path,
    notebook_id: str,
    source_id: str,
    source_version: int,
    model_name: str = DEFAULT_EMBEDDING_MODEL,
) -> int:
    """Compute and store missing chunk embeddings for a single ready source."""
    if embeddings_disabled():
        return 0
    with manager.lease() as store:
        if store.root != initial_root:
            return 0
        with store.transaction(write=False) as conn:
            rows = conn.execute(
                "SELECT c.id, c.text FROM source_chunks AS c "
                "INNER JOIN sources AS s "
                "  ON s.id = c.source_id AND s.notebook_id = c.notebook_id AND s.version = c.source_version "
                "WHERE c.notebook_id = ? AND c.source_id = ? AND c.source_version = ? "
                "  AND s.index_status = 'ready' "
                "ORDER BY c.ordinal ASC",
                (notebook_id, source_id, source_version),
            ).fetchall()
    if not rows:
        return 0

    chunk_ids = [str(r["id"]) for r in rows]
    texts = [str(r["text"]) for r in rows]
    embedded = embed_passages(texts, model_name=model_name)
    if embedded is None:
        return 0
    resolved_model, dim, vectors = embedded

    with manager.lease() as store:
        if store.root != initial_root:
            return 0
        with store.transaction(write=True) as conn:
            current = conn.execute(
                "SELECT version, index_status FROM sources WHERE id = ? AND notebook_id = ?",
                (source_id, notebook_id),
            ).fetchone()
            if (
                current is None
                or int(current["version"]) != source_version
                or str(current["index_status"]) != "ready"
            ):
                return 0
            save_chunk_embeddings(
                conn,
                notebook_id=notebook_id,
                source_id=source_id,
                source_version=source_version,
                chunk_ids=chunk_ids,
                model_name=resolved_model,
                dim=dim,
                vectors=vectors,
            )
    return len(chunk_ids)
