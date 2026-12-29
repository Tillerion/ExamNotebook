"""Durable, bounded background source indexing queue and app lifecycle helpers."""

from __future__ import annotations

import asyncio
import logging
import sqlite3
import threading
import time
from contextlib import suppress
from pathlib import Path

from fastapi import FastAPI, Request

from ..common import WorkspaceError, utc_now
from ..db import WorkspaceManager
from ..sources import (
    has_pending_source_cleanups,
    recover_source_candidates,
    run_pending_source_cleanups_for_store,
)
from .contracts import indexable_source_sql, is_indexable_source
from .embeddings import (
    backfill_source_embeddings_sync,
    embeddings_disabled,
    find_sources_missing_embeddings,
    is_local_embedding_unavailable,
    resolve_active_embedding_spec,
)
from .index_store import (
    active_index_source_ids,
    available_index_slots,
    is_source_indexing_active,
    rebuild_index,
    release_index_slot,
    try_acquire_index_slot,
)

logger = logging.getLogger(__name__)

DEFAULT_POLL_INTERVAL_SECONDS = 0.5
_INDEXABLE_SOURCE_SQL = indexable_source_sql("s")


class IndexQueueService:
    """Runs committed SQLite ``source_index_jobs`` with shared bounded concurrency.

    All blocking SQLite, workspace lease, and filesystem cleanup operations run in
    worker threads via ``asyncio.to_thread`` so the HTTP/SSE event loop stays
    responsive under competing writers. Idle polling uses read-only SQLite peeks
    and avoids opening ``BEGIN IMMEDIATE`` write transactions.
    """

    def __init__(
        self,
        manager: WorkspaceManager | None,
        *,
        poll_interval: float = DEFAULT_POLL_INTERVAL_SECONDS,
    ) -> None:
        self._manager = manager
        self._poll_interval = max(0.05, float(poll_interval))
        self._loop: asyncio.AbstractEventLoop | None = None
        self._wake_event: asyncio.Event | None = None
        self._runner_task: asyncio.Task[None] | None = None
        self._tasks: set[asyncio.Task[None]] = set()
        self._active_by_root: dict[Path, set[str]] = {}
        self._last_root: Path | None = None
        self._state_lock = threading.Lock()
        self._claim_thread_lock = threading.Lock()
        self._owned_slots: set[str] = set()
        self._closing = False
        self._started = False
        self._backfill_next_at: float = 0.0
        self._backfill_backoff: float = 0.0
        self._backfill_unavailable: bool = False
        self._idle_wait: float = self._poll_interval
        self._max_idle_wait: float = min(self._poll_interval * 30.0, 15.0)

    @property
    def active_task_count(self) -> int:
        return len(self._tasks)

    def _is_closing(self) -> bool:
        with self._state_lock:
            return self._closing

    def _release_owned_slot(self, source_id: str) -> None:
        with self._state_lock:
            if source_id in self._owned_slots:
                self._owned_slots.discard(source_id)
                release_index_slot(source_id)

    def _wait_claim_thread_idle(self) -> None:
        with self._claim_thread_lock:
            pass

    async def start(self) -> None:
        """Recover unfinished durable jobs and start the background dispatch loop."""
        if self._manager is None or self._started:
            return
        with self._state_lock:
            self._closing = False
        self._loop = asyncio.get_running_loop()
        self._wake_event = asyncio.Event()
        await asyncio.to_thread(self._recover_jobs_for_active_root)
        self._started = True
        self._runner_task = asyncio.create_task(
            self._run_loop(), name="examnotebook-index-queue"
        )
        self._wake_event.set()

    def notify(self) -> None:
        """Wake the background dispatcher immediately (safe from any thread)."""
        self._idle_wait = self._poll_interval
        # Wake idle backfill when new sources finish indexing (unless model is still unavailable).
        if not self._backfill_unavailable or not is_local_embedding_unavailable():
            self._backfill_next_at = 0.0
            self._backfill_backoff = 0.0
            self._backfill_unavailable = False
        loop = self._loop
        event = self._wake_event
        if loop is None or event is None or self._is_closing() or loop.is_closed():
            return
        with suppress(RuntimeError):
            loop.call_soon_threadsafe(event.set)

    async def aclose(self) -> None:
        """Stop dispatching, wait for in-flight claims, cancel tasks, and release owned slots."""
        with self._state_lock:
            self._closing = True
        if self._wake_event is not None:
            self._wake_event.set()

        runner = self._runner_task
        self._runner_task = None
        if runner is not None:
            runner.cancel()
            with suppress(asyncio.CancelledError):
                await runner

        # Ensure any worker thread still executing _claim_next_job/_recover has exited
        # before sweeping owned slots so no slot can be acquired after cleanup.
        await asyncio.to_thread(self._wait_claim_thread_idle)

        pending = list(self._tasks)
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        self._tasks.clear()
        self._active_by_root.clear()

        with self._state_lock:
            for sid in list(self._owned_slots):
                self._owned_slots.discard(sid)
                release_index_slot(sid)
        self._started = False

    async def wait_idle(self, timeout: float = 10.0) -> bool:
        """Wait until all active tasks and eligible queued/running jobs settle."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if not self._tasks and (await asyncio.to_thread(self._eligible_job_count)) == 0:
                return True
            await asyncio.sleep(0.02)
        return not self._tasks and (await asyncio.to_thread(self._eligible_job_count)) == 0

    def _eligible_job_count(self) -> int:
        if self._manager is None:
            return 0
        try:
            with self._manager.lease() as store:
                with store.transaction(write=False) as conn:
                    row = conn.execute(
                        f"SELECT COUNT(*) FROM source_index_jobs AS j "
                        f"INNER JOIN sources AS s "
                        f"  ON s.id = j.source_id "
                        f" AND s.notebook_id = j.notebook_id "
                        f" AND s.version = j.source_version "
                        f"INNER JOIN notebooks AS n "
                        f"  ON n.id = j.notebook_id "
                        f" AND n.archived = 0 "
                        f"WHERE {_INDEXABLE_SOURCE_SQL}"
                    ).fetchone()
                    return int(row[0]) if row is not None else 0
        except (WorkspaceError, sqlite3.Error):
            return 1

    def _prune_ineligible_jobs(self, conn: sqlite3.Connection) -> None:
        conn.execute(
            f"DELETE FROM source_index_jobs "
            f"WHERE NOT EXISTS ("
            f"    SELECT 1 FROM sources AS s "
            f"    INNER JOIN notebooks AS n ON n.id = s.notebook_id "
            f"    WHERE s.id = source_index_jobs.source_id "
            f"      AND s.notebook_id = source_index_jobs.notebook_id "
            f"      AND s.version = source_index_jobs.source_version "
            f"      AND n.archived = 0 "
            f"      AND {_INDEXABLE_SOURCE_SQL}"
            f")"
        )

    def _recover_jobs_for_active_root(self) -> None:
        if self._manager is None or self._is_closing():
            return
        with self._claim_thread_lock:
            if self._is_closing():
                return
            try:
                with self._manager.lease() as store:
                    root = store.root
                    recover_source_candidates(store)
                    with store.transaction(write=False) as conn:
                        has_index_jobs = (
                            conn.execute(
                                "SELECT 1 FROM source_index_jobs LIMIT 1"
                            ).fetchone()
                            is not None
                        )
                        has_cleanups = has_pending_source_cleanups(conn)

                    if has_index_jobs:
                        active_for_root = self._active_by_root.get(root, set()) | set(
                            active_index_source_ids()
                        )
                        with store.transaction(write=True) as conn:
                            self._prune_ineligible_jobs(conn)
                            running_rows = conn.execute(
                                "SELECT source_id FROM source_index_jobs WHERE state = 'running'"
                            ).fetchall()
                            now = utc_now()
                            for row in running_rows:
                                sid = str(row["source_id"])
                                if sid not in active_for_root:
                                    conn.execute(
                                        "UPDATE source_index_jobs "
                                        "SET state = 'queued', updated_at = ? "
                                        "WHERE source_id = ? AND state = 'running'",
                                        (now, sid),
                                    )
                    if has_cleanups:
                        run_pending_source_cleanups_for_store(store)
                    else:
                        from ..forge.audio_service import cleanup_unreferenced_audio_files

                        cleanup_unreferenced_audio_files(store)
                    self._last_root = root
            except (WorkspaceError, sqlite3.Error):
                # Workspace may be temporarily migrating or busy; dispatch loop will retry.
                return

    def _claim_next_job(self) -> tuple[str, str, int, Path] | None:
        if self._manager is None or self._is_closing():
            return None
        with self._claim_thread_lock:
            if self._is_closing():
                return None
            try:
                from ...cloud import policy
                if policy.CLOUD:
                    policy.enabled()
                with self._manager.lease() as store:
                    root = store.root
                    root_changed = self._last_root != root

                    # Phase 1: Pure read-only peek so idle ticks never open BEGIN IMMEDIATE.
                    with store.transaction(write=False) as conn:
                        has_cleanups = has_pending_source_cleanups(conn)
                        job_rows = conn.execute(
                            "SELECT j.notebook_id, j.source_id, j.source_version, j.state, "
                            "       s.id AS live_source_id, s.version AS live_version, "
                            "       s.kind AS live_kind, s.filename AS live_filename, "
                            "       s.mime AS live_mime, n.archived AS notebook_archived "
                            "FROM source_index_jobs AS j "
                            "LEFT JOIN sources AS s "
                            "  ON s.id = j.source_id AND s.notebook_id = j.notebook_id "
                            "LEFT JOIN notebooks AS n "
                            "  ON n.id = j.notebook_id "
                            "ORDER BY j.requested_at ASC, j.source_id ASC"
                        ).fetchall()

                    if has_cleanups and not self._is_closing():
                        run_pending_source_cleanups_for_store(store)

                    if not job_rows:
                        self._last_root = root
                        return None

                    active_global = active_index_source_ids()
                    active_for_root = self._active_by_root.get(root, set()) | set(
                        active_global
                    )
                    needs_prune = False
                    needs_root_recovery = False
                    has_claimable_queued = False

                    for row in job_rows:
                        sid = str(row["source_id"])
                        eligible = (
                            row["live_source_id"] is not None
                            and row["notebook_archived"] == 0
                            and int(row["live_version"]) == int(row["source_version"])
                            and is_indexable_source(
                                str(row["live_kind"]),
                                filename=str(row["live_filename"] or ""),
                                mime=str(row["live_mime"] or ""),
                            )
                        )
                        if not eligible:
                            needs_prune = True
                            continue
                        state = str(row["state"])
                        if state == "running":
                            if root_changed and sid not in active_for_root:
                                needs_root_recovery = True
                        elif state == "queued" and sid not in active_global:
                            has_claimable_queued = True

                    if available_index_slots() <= 0 and not needs_prune and not needs_root_recovery:
                        self._last_root = root
                        return None

                    if not (needs_prune or needs_root_recovery or has_claimable_queued):
                        self._last_root = root
                        return None

                    # Phase 2: Write tx commits state='running' BEFORE reserving any global slot.
                    claimed_candidate: tuple[str, str, int, Path] | None = None
                    with store.transaction(write=True) as conn:
                        if needs_root_recovery:
                            running_rows = conn.execute(
                                "SELECT source_id FROM source_index_jobs WHERE state = 'running'"
                            ).fetchall()
                            now = utc_now()
                            for row in running_rows:
                                sid = str(row["source_id"])
                                if sid not in active_for_root:
                                    conn.execute(
                                        "UPDATE source_index_jobs "
                                        "SET state = 'queued', updated_at = ? "
                                        "WHERE source_id = ? AND state = 'running'",
                                        (now, sid),
                                    )
                        if needs_prune:
                            self._prune_ineligible_jobs(conn)

                        if available_index_slots() > 0 and not self._is_closing():
                            candidates = conn.execute(
                                f"SELECT j.notebook_id, j.source_id, j.source_version "
                                f"FROM source_index_jobs AS j "
                                f"INNER JOIN sources AS s "
                                f"  ON s.id = j.source_id "
                                f" AND s.notebook_id = j.notebook_id "
                                f" AND s.version = j.source_version "
                                f"INNER JOIN notebooks AS n "
                                f"  ON n.id = j.notebook_id "
                                f" AND n.archived = 0 "
                                f"WHERE j.state = 'queued' "
                                f"  AND {_INDEXABLE_SOURCE_SQL} "
                                f"ORDER BY j.requested_at ASC, j.source_id ASC"
                            ).fetchall()
                            now = utc_now()
                            current_active = active_index_source_ids()
                            for row in candidates:
                                nb_id = str(row["notebook_id"])
                                src_id = str(row["source_id"])
                                src_version = int(row["source_version"])
                                if src_id in current_active:
                                    continue
                                cursor = conn.execute(
                                    "UPDATE source_index_jobs "
                                    "SET state = 'running', updated_at = ? "
                                    "WHERE source_id = ? AND notebook_id = ? "
                                    "  AND source_version = ? AND state = 'queued'",
                                    (now, src_id, nb_id, src_version),
                                )
                                if cursor.rowcount == 1:
                                    claimed_candidate = (nb_id, src_id, src_version, root)
                                    break

                    self._last_root = root
                    if claimed_candidate is None:
                        return None

                    # Phase 3: Transfer global slot ownership ONLY after SQLite commit succeeded.
                    nb_id, src_id, src_version, claimed_root = claimed_candidate
                    with self._state_lock:
                        if self._closing:
                            return None
                        if try_acquire_index_slot(src_id):
                            self._owned_slots.add(src_id)
                            return claimed_candidate

                    # Slot became unavailable concurrently after commit (e.g., manual index or full slots).
                    if not is_source_indexing_active(src_id):
                        self._requeue_if_same_root(
                            claimed_root=claimed_root,
                            notebook_id=nb_id,
                            source_id=src_id,
                            source_version=src_version,
                        )
                    return None
            except (WorkspaceError, sqlite3.Error) as exc:
                logger.debug("Index queue claim deferred due to workspace/SQLite state: %s", exc)
                return None

    def _requeue_if_same_root(
        self,
        *,
        claimed_root: Path,
        notebook_id: str,
        source_id: str,
        source_version: int,
    ) -> None:
        if self._manager is None:
            return
        with suppress(WorkspaceError, sqlite3.Error):
            with self._manager.lease() as store:
                if store.root != claimed_root:
                    return
                with store.transaction(write=True) as conn:
                    conn.execute(
                        "UPDATE source_index_jobs "
                        "SET state = 'queued', updated_at = ? "
                        "WHERE source_id = ? AND notebook_id = ? "
                        "  AND source_version = ? AND state = 'running'",
                        (utc_now(), source_id, notebook_id, source_version),
                    )

    def _delete_stale_job_if_same_root(
        self,
        *,
        claimed_root: Path,
        notebook_id: str,
        source_id: str,
        source_version: int,
    ) -> None:
        if self._manager is None:
            return
        with suppress(WorkspaceError, sqlite3.Error):
            with self._manager.lease() as store:
                if store.root != claimed_root:
                    return
                with store.transaction(write=True) as conn:
                    conn.execute(
                        "DELETE FROM source_index_jobs "
                        "WHERE source_id = ? AND notebook_id = ? "
                        "  AND source_version = ?",
                        (source_id, notebook_id, source_version),
                    )

    async def _run_loop(self) -> None:
        assert self._wake_event is not None
        while not self._is_closing():
            did_work = False
            while not self._is_closing():
                claimed = await asyncio.to_thread(self._claim_next_job)
                if claimed is None:
                    break
                did_work = True
                nb_id, src_id, src_version, claimed_root = claimed
                if self._is_closing():
                    self._release_owned_slot(src_id)
                    break
                root_set = self._active_by_root.setdefault(claimed_root, set())
                root_set.add(src_id)
                task = asyncio.create_task(
                    self._execute_job(nb_id, src_id, src_version, claimed_root),
                    name=f"examnotebook-index-{src_id[:8]}",
                )
                self._tasks.add(task)

            if self._is_closing():
                break
            if not self._tasks and not embeddings_disabled():
                now = time.monotonic()
                if now >= self._backfill_next_at:
                    status = await asyncio.to_thread(
                        self._backfill_one_missing_embedding_source
                    )
                    if status == "done":
                        did_work = True
                        self._backfill_backoff = 0.0
                        self._backfill_next_at = 0.0
                        self._backfill_unavailable = False
                    elif status == "unavailable":
                        self._backfill_unavailable = True
                        self._backfill_backoff = (
                            30.0
                            if self._backfill_backoff <= 0.0
                            else min(self._backfill_backoff * 2.0, 300.0)
                        )
                        self._backfill_next_at = time.monotonic() + self._backfill_backoff
                    else:
                        # "empty" or "hub_active": quiet idle until notify() or 60s recheck.
                        self._backfill_unavailable = False
                        self._backfill_backoff = 0.0
                        self._backfill_next_at = time.monotonic() + 60.0
            if self._is_closing():
                break
            if did_work or self._tasks:
                self._idle_wait = self._poll_interval
            else:
                self._idle_wait = min(self._idle_wait * 2.0, self._max_idle_wait)
            self._wake_event.clear()
            with suppress(asyncio.TimeoutError):
                await asyncio.wait_for(
                    self._wake_event.wait(), timeout=self._idle_wait
                )

    def _backfill_one_missing_embedding_source(self) -> str:
        if self._manager is None or self._is_closing() or embeddings_disabled():
            return "unavailable"
        if is_local_embedding_unavailable():
            return "unavailable"
        try:
            from ...cloud import policy
            if policy.CLOUD:
                policy.enabled()
            with self._manager.lease() as store:
                root = store.root
                with store.transaction(write=False) as conn:
                    _, hub_runtime, _ = resolve_active_embedding_spec(conn)
                    if hub_runtime is not None:
                        return "hub_active"
                    missing = find_sources_missing_embeddings(conn, limit=1)
            if not missing or self._is_closing():
                return "empty"
            nb_id, src_id, src_ver = missing[0]
            inserted = backfill_source_embeddings_sync(
                self._manager,
                initial_root=root,
                notebook_id=nb_id,
                source_id=src_id,
                source_version=src_ver,
            )
            if inserted > 0:
                return "done"
            return "unavailable" if is_local_embedding_unavailable() else "empty"
        except (WorkspaceError, sqlite3.Error):
            return "empty"

    async def _execute_job(
        self,
        notebook_id: str,
        source_id: str,
        source_version: int,
        claimed_root: Path,
    ) -> None:
        assert self._manager is not None
        current_task = asyncio.current_task()
        try:
            await rebuild_index(
                self._manager,
                notebook_id,
                source_id,
                expected_version=source_version,
                slot_acquired=True,
            )
        except asyncio.CancelledError:
            # Shutdown requested: preserve durable job state for restart recovery.
            raise
        except WorkspaceError as exc:
            if exc.code == "migration_in_progress":
                await asyncio.to_thread(
                    self._requeue_if_same_root,
                    claimed_root=claimed_root,
                    notebook_id=notebook_id,
                    source_id=source_id,
                    source_version=source_version,
                )
            elif exc.code == "workspace_changed":
                # Active root switched during extraction; next loop cycle recovers new root.
                pass
            elif exc.code in ("not_found", "source_changed"):
                await asyncio.to_thread(
                    self._delete_stale_job_if_same_root,
                    claimed_root=claimed_root,
                    notebook_id=notebook_id,
                    source_id=source_id,
                    source_version=source_version,
                )
            else:
                logger.debug(
                    "Background index failed for source %s (%s): %s",
                    source_id,
                    exc.code,
                    exc.message,
                )
        except Exception:
            logger.exception("Unexpected background indexing error for %s", source_id)
        finally:
            self._release_owned_slot(source_id)
            root_set = self._active_by_root.get(claimed_root)
            if root_set is not None:
                root_set.discard(source_id)
                if not root_set:
                    self._active_by_root.pop(claimed_root, None)
            if current_task is not None:
                self._tasks.discard(current_task)
            if not self._is_closing():
                self.notify()


def attach_index_service(
    app: FastAPI,
    manager: WorkspaceManager | None,
    *,
    poll_interval: float = DEFAULT_POLL_INTERVAL_SECONDS,
) -> IndexQueueService:
    """Create and attach an ``IndexQueueService`` to ``app.state.index_service``."""
    service = IndexQueueService(manager, poll_interval=poll_interval)
    app.state.index_service = service
    return service


def get_index_service(request: Request) -> IndexQueueService | None:
    """Return the wired ``IndexQueueService`` from ``app.state``, or ``None``."""
    service = getattr(request.app.state, "index_service", None)
    return service if isinstance(service, IndexQueueService) else None


__all__ = [
    "DEFAULT_POLL_INTERVAL_SECONDS",
    "IndexQueueService",
    "attach_index_service",
    "get_index_service",
]
