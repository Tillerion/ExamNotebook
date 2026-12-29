"""SQLite workspace storage, numbered schema migrations, leases, and root migration."""

from __future__ import annotations

import ctypes
import hashlib
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import threading
import time
from collections.abc import Iterator, Sequence
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Any

from .common import WorkspaceError, utc_now

DEFAULT_MAX_UPLOAD_MIB = 1024
MIGRATION_SAFETY_MARGIN_BYTES = 64 * 1024
LEASE_WAIT_TIMEOUT_SECONDS = 0.5
COPY_CHUNK_BYTES = 64 * 1024
DEFAULT_SUBDIRECTORY_NAME = "ExamNotebook"
DATA_FOLDERS = ("originals", "course-files", "forge_audio")
_FILE_READ_ONLY_VOLUME = 0x00080000
_INITIAL_LOCALAPPDATA = (
    ""
    if (
        os.environ.get("EXAMNOTEBOOK_TEST_MODE", "").strip() == "1"
        or os.environ.get("PLAYWRIGHT_TEST", "").strip() == "1"
    )
    else os.environ.get("LOCALAPPDATA", "").strip()
)

REPO_ROOT = Path(__file__).resolve().parents[2]


class _TestIsolationError(RuntimeError):
    """Raised when automated tests attempt to open or activate a live user workspace."""


class _WindowsGuid(ctypes.Structure):
    _fields_ = [
        ("Data1", ctypes.c_uint32),
        ("Data2", ctypes.c_uint16),
        ("Data3", ctypes.c_uint16),
        ("Data4", ctypes.c_ubyte * 8),
    ]

MIGRATIONS: tuple[tuple[int, str, tuple[str, ...]], ...] = (
    (
        1,
        "0001_initial_workspace_schema",
        (
            """
            CREATE TABLE IF NOT EXISTS notebooks (
                id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                description TEXT NOT NULL DEFAULT '',
                archived INTEGER NOT NULL DEFAULT 0 CHECK (archived IN (0, 1)),
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS sources (
                id TEXT PRIMARY KEY,
                notebook_id TEXT NOT NULL REFERENCES notebooks(id) ON DELETE CASCADE,
                filename TEXT NOT NULL,
                storage_key TEXT NOT NULL UNIQUE,
                mime TEXT NOT NULL,
                size INTEGER NOT NULL CHECK (size >= 0),
                sha256 TEXT NOT NULL,
                created_at TEXT NOT NULL,
                version INTEGER NOT NULL DEFAULT 1 CHECK (version >= 1),
                index_status TEXT NOT NULL DEFAULT 'not_indexed',
                kind TEXT NOT NULL CHECK (
                    kind IN (
                        'pdf',
                        'markdown',
                        'text',
                        'image',
                        'document',
                        'presentation',
                        'spreadsheet'
                    )
                ),
                UNIQUE (notebook_id, sha256)
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS notes (
                id TEXT PRIMARY KEY,
                notebook_id TEXT NOT NULL REFERENCES notebooks(id) ON DELETE CASCADE,
                title TEXT NOT NULL,
                markdown TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS conversations (
                id TEXT PRIMARY KEY,
                notebook_id TEXT NOT NULL REFERENCES notebooks(id) ON DELETE CASCADE,
                title TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS messages (
                id TEXT PRIMARY KEY,
                conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
                position INTEGER NOT NULL CHECK (position >= 1),
                role TEXT NOT NULL CHECK (role IN ('user', 'assistant')),
                content_json TEXT NOT NULL,
                created_at TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'complete',
                UNIQUE (conversation_id, position)
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_notebooks_archived_updated "
            "ON notebooks(archived, updated_at DESC, id ASC)",
            "CREATE INDEX IF NOT EXISTS idx_sources_notebook_created "
            "ON sources(notebook_id, created_at DESC, id ASC)",
            "CREATE INDEX IF NOT EXISTS idx_notes_notebook_updated "
            "ON notes(notebook_id, updated_at DESC, id ASC)",
            "CREATE INDEX IF NOT EXISTS idx_conversations_notebook_updated "
            "ON conversations(notebook_id, updated_at DESC, id ASC)",
            "CREATE INDEX IF NOT EXISTS idx_messages_conversation_pos "
            "ON messages(conversation_id, position ASC)",
        ),
    ),
    (
        2,
        "0002_knowledge_chunks_and_answer_turns",
        (
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_sources_id_notebook "
            "ON sources(id, notebook_id)",
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_messages_id_conversation "
            "ON messages(id, conversation_id)",
            """
            CREATE TABLE IF NOT EXISTS source_chunks (
                id TEXT PRIMARY KEY,
                notebook_id TEXT NOT NULL REFERENCES notebooks(id) ON DELETE CASCADE,
                source_id TEXT NOT NULL,
                source_version INTEGER NOT NULL CHECK (source_version >= 1),
                index_version INTEGER NOT NULL CHECK (index_version >= 1),
                ordinal INTEGER NOT NULL CHECK (ordinal >= 1),
                locator_json TEXT NOT NULL,
                text TEXT NOT NULL,
                FOREIGN KEY (source_id, notebook_id)
                    REFERENCES sources(id, notebook_id) ON DELETE CASCADE,
                UNIQUE (source_id, source_version, index_version, ordinal)
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_source_chunks_lookup "
            "ON source_chunks(notebook_id, source_id, source_version, index_version, ordinal ASC)",
            """
            CREATE TABLE IF NOT EXISTS answer_turns (
                conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
                run_id TEXT NOT NULL,
                request_hash TEXT NOT NULL,
                user_message_id TEXT NOT NULL,
                assistant_message_id TEXT NOT NULL,
                PRIMARY KEY (conversation_id, run_id),
                FOREIGN KEY (user_message_id, conversation_id)
                    REFERENCES messages(id, conversation_id) ON DELETE CASCADE,
                FOREIGN KEY (assistant_message_id, conversation_id)
                    REFERENCES messages(id, conversation_id) ON DELETE CASCADE,
                CHECK (user_message_id != assistant_message_id)
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_answer_turns_messages "
            "ON answer_turns(conversation_id, user_message_id, assistant_message_id)",
            """
            UPDATE sources
            SET index_status = 'unsupported'
            WHERE kind NOT IN ('pdf', 'markdown', 'text')
              AND index_status != 'unsupported'
            """,
        ),
    ),
    (
        3,
        "0003_source_index_jobs",
        (
            """
            CREATE TABLE IF NOT EXISTS source_index_jobs (
                source_id TEXT PRIMARY KEY,
                notebook_id TEXT NOT NULL REFERENCES notebooks(id) ON DELETE CASCADE,
                source_version INTEGER NOT NULL CHECK (source_version >= 1),
                state TEXT NOT NULL CHECK (state IN ('queued', 'running')),
                requested_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                FOREIGN KEY (source_id, notebook_id)
                    REFERENCES sources(id, notebook_id) ON DELETE CASCADE
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_source_index_jobs_queue "
            "ON source_index_jobs(state, requested_at ASC, source_id ASC)",
            """
            CREATE TABLE IF NOT EXISTS source_cleanup_jobs (
                source_id TEXT PRIMARY KEY,
                notebook_id TEXT NOT NULL,
                storage_key TEXT NOT NULL UNIQUE,
                created_at TEXT NOT NULL
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_source_cleanup_jobs_created "
            "ON source_cleanup_jobs(created_at ASC, source_id ASC)",
        ),
    ),
    (
        4,
        "0004_multimodal_evidence_assets_and_office_backfill",
        (
            """
            CREATE TABLE IF NOT EXISTS source_evidence_assets (
                id TEXT PRIMARY KEY,
                notebook_id TEXT NOT NULL REFERENCES notebooks(id) ON DELETE CASCADE,
                source_id TEXT NOT NULL,
                source_version INTEGER NOT NULL CHECK (source_version >= 1),
                index_version INTEGER NOT NULL CHECK (index_version >= 1),
                asset_id TEXT NOT NULL,
                part_path TEXT NOT NULL,
                mime TEXT NOT NULL CHECK (mime IN ('image/png', 'image/jpeg', 'image/webp')),
                sha256 TEXT NOT NULL,
                width INTEGER NOT NULL CHECK (width > 0),
                height INTEGER NOT NULL CHECK (height > 0),
                location_json TEXT NOT NULL,
                FOREIGN KEY (source_id, notebook_id)
                    REFERENCES sources(id, notebook_id) ON DELETE CASCADE,
                UNIQUE (source_id, source_version, index_version, asset_id)
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_source_evidence_assets_lookup "
            "ON source_evidence_assets(notebook_id, source_id, source_version, index_version, asset_id)",
            """
            UPDATE sources
            SET index_status = 'not_indexed'
            WHERE index_status = 'unsupported'
              AND (
                  (kind = 'document' AND lower(filename) LIKE '%.docx')
                  OR (kind = 'presentation' AND lower(filename) LIKE '%.pptx')
              )
            """,
        ),
    ),
    (
        5,
        "0005_conversation_preferences_and_compactions",
        (
            "ALTER TABLE conversations ADD COLUMN default_model TEXT",
            "ALTER TABLE conversations ADD COLUMN default_reasoning_effort TEXT",
            """
            CREATE TABLE IF NOT EXISTS conversation_compactions (
                id TEXT PRIMARY KEY,
                conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
                up_to_position INTEGER NOT NULL CHECK (up_to_position >= 1),
                summary_text TEXT NOT NULL,
                compacted_turn_count INTEGER NOT NULL CHECK (compacted_turn_count >= 1),
                source_chars INTEGER NOT NULL CHECK (source_chars >= 0),
                summary_chars INTEGER NOT NULL CHECK (summary_chars >= 0),
                scope_hash TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_conversation_compactions_conv_pos "
            "ON conversation_compactions(conversation_id, up_to_position DESC, created_at DESC)",
        ),
    ),
    (
        6,
        "0006_source_folders_and_note_sources",
        (
            """
            CREATE TABLE IF NOT EXISTS source_folders (
                id TEXT PRIMARY KEY,
                notebook_id TEXT NOT NULL REFERENCES notebooks(id) ON DELETE CASCADE,
                name TEXT NOT NULL,
                system_kind TEXT CHECK (system_kind IN ('notes', 'supplementary')),
                sort_order INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                UNIQUE (notebook_id, name)
            )
            """,
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_source_folders_system_kind "
            "ON source_folders(notebook_id, system_kind) WHERE system_kind IS NOT NULL",
            "CREATE INDEX IF NOT EXISTS idx_source_folders_notebook_sort "
            "ON source_folders(notebook_id, sort_order ASC, created_at ASC, id ASC)",
            "ALTER TABLE sources ADD COLUMN folder_id TEXT REFERENCES source_folders(id) ON DELETE SET NULL",
            "ALTER TABLE sources ADD COLUMN note_id TEXT",
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_sources_note_id "
            "ON sources(note_id) WHERE note_id IS NOT NULL",
            "CREATE INDEX IF NOT EXISTS idx_sources_notebook_folder "
            "ON sources(notebook_id, folder_id, created_at DESC, id ASC)",
        ),
    ),
    (
        7,
        "0007_source_outlines_and_chunk_embeddings",
        (
            """
            CREATE TABLE IF NOT EXISTS source_outlines (
                source_id TEXT PRIMARY KEY,
                notebook_id TEXT NOT NULL REFERENCES notebooks(id) ON DELETE CASCADE,
                source_version INTEGER NOT NULL CHECK (source_version >= 1),
                index_version INTEGER NOT NULL CHECK (index_version >= 1),
                outline_json TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                FOREIGN KEY (source_id, notebook_id)
                    REFERENCES sources(id, notebook_id) ON DELETE CASCADE
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_source_outlines_notebook "
            "ON source_outlines(notebook_id, source_id, source_version)",
            """
            CREATE TABLE IF NOT EXISTS source_chunk_embeddings (
                chunk_id TEXT PRIMARY KEY REFERENCES source_chunks(id) ON DELETE CASCADE,
                notebook_id TEXT NOT NULL REFERENCES notebooks(id) ON DELETE CASCADE,
                source_id TEXT NOT NULL,
                source_version INTEGER NOT NULL CHECK (source_version >= 1),
                model_name TEXT NOT NULL,
                dim INTEGER NOT NULL CHECK (dim >= 1),
                vector BLOB NOT NULL,
                created_at TEXT NOT NULL,
                FOREIGN KEY (source_id, notebook_id)
                    REFERENCES sources(id, notebook_id) ON DELETE CASCADE
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_source_chunk_embeddings_lookup "
            "ON source_chunk_embeddings(notebook_id, source_id, source_version, model_name)",
        ),
    ),
    (
        8,
        "0008_learning_preferences_and_course_memories",
        (
            """
            CREATE TABLE IF NOT EXISTS workspace_settings (
                key TEXT PRIMARY KEY,
                value_json TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS notebook_learning_overrides (
                notebook_id TEXT PRIMARY KEY REFERENCES notebooks(id) ON DELETE CASCADE,
                override_json TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS course_learning_memories (
                id TEXT PRIMARY KEY,
                notebook_id TEXT NOT NULL REFERENCES notebooks(id) ON DELETE CASCADE,
                conversation_id TEXT,
                source_message_id TEXT,
                question TEXT NOT NULL,
                topic_summary TEXT NOT NULL,
                key_takeaway TEXT NOT NULL,
                cited_filenames_json TEXT NOT NULL DEFAULT '[]',
                ask_count INTEGER NOT NULL DEFAULT 1 CHECK (ask_count >= 1),
                model_name TEXT,
                dim INTEGER,
                vector BLOB,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_course_learning_memories_nb_updated "
            "ON course_learning_memories(notebook_id, updated_at DESC, id ASC)",
        ),
    ),
    (
        9,
        "0009_v2_provider_hub_and_parsers",
        (
            """
            CREATE TABLE IF NOT EXISTS provider_configs (
                id TEXT PRIMARY KEY,
                preset_id TEXT NOT NULL,
                name TEXT NOT NULL,
                protocol TEXT NOT NULL CHECK (
                    protocol IN ('openai_compat', 'anthropic', 'gemini', 'codex_siwc')
                ),
                base_url TEXT NOT NULL DEFAULT '',
                api_key_encrypted TEXT NOT NULL DEFAULT '',
                enabled INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
                models_json TEXT NOT NULL DEFAULT '[]',
                extra_json TEXT NOT NULL DEFAULT '{}',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_provider_configs_enabled_updated "
            "ON provider_configs(enabled, updated_at DESC, id ASC)",
            """
            CREATE TABLE IF NOT EXISTS capability_slots (
                slot TEXT PRIMARY KEY CHECK (
                    slot IN (
                        'chat',
                        'reasoning',
                        'vision',
                        'embedding',
                        'tts',
                        'stt',
                        'image_gen',
                        'web_search'
                    )
                ),
                provider_id TEXT REFERENCES provider_configs(id) ON DELETE SET NULL,
                model_id TEXT NOT NULL DEFAULT '',
                config_json TEXT NOT NULL DEFAULT '{}',
                updated_at TEXT NOT NULL
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS source_parse_meta (
                source_id TEXT PRIMARY KEY,
                notebook_id TEXT NOT NULL REFERENCES notebooks(id) ON DELETE CASCADE,
                source_version INTEGER NOT NULL CHECK (source_version >= 1),
                parser_id TEXT NOT NULL,
                detail_json TEXT NOT NULL DEFAULT '{}',
                updated_at TEXT NOT NULL,
                FOREIGN KEY (source_id, notebook_id)
                    REFERENCES sources(id, notebook_id) ON DELETE CASCADE
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_source_parse_meta_nb "
            "ON source_parse_meta(notebook_id, source_id, source_version)",
            """
            UPDATE sources
            SET index_status = 'not_indexed'
            WHERE index_status = 'unsupported'
              AND kind IN ('image', 'spreadsheet')
            """,
        ),
    ),
    (
        10,
        "0010_provider_local_cli_protocol",
        (
            """
            CREATE TABLE provider_configs_v10 (
                id TEXT PRIMARY KEY,
                preset_id TEXT NOT NULL,
                name TEXT NOT NULL,
                protocol TEXT NOT NULL CHECK (
                    protocol IN ('openai_compat', 'anthropic', 'gemini', 'codex_siwc', 'local_cli')
                ),
                base_url TEXT NOT NULL DEFAULT '',
                api_key_encrypted TEXT NOT NULL DEFAULT '',
                enabled INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
                models_json TEXT NOT NULL DEFAULT '[]',
                extra_json TEXT NOT NULL DEFAULT '{}',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """,
            """
            INSERT INTO provider_configs_v10
                (id, preset_id, name, protocol, base_url, api_key_encrypted, enabled, models_json, extra_json, created_at, updated_at)
            SELECT id, preset_id, name, protocol, base_url, api_key_encrypted, enabled, models_json, extra_json, created_at, updated_at
            FROM provider_configs
            """,
            "CREATE TEMP TABLE _v10_saved_slots AS SELECT slot, provider_id, model_id, config_json, updated_at FROM capability_slots",
            "DROP TABLE capability_slots",
            "DROP TABLE provider_configs",
            "ALTER TABLE provider_configs_v10 RENAME TO provider_configs",
            "CREATE INDEX IF NOT EXISTS idx_provider_configs_enabled_updated "
            "ON provider_configs(enabled, updated_at DESC, id ASC)",
            """
            CREATE TABLE capability_slots (
                slot TEXT PRIMARY KEY CHECK (
                    slot IN (
                        'chat',
                        'reasoning',
                        'vision',
                        'embedding',
                        'tts',
                        'stt',
                        'image_gen',
                        'web_search'
                    )
                ),
                provider_id TEXT REFERENCES provider_configs(id) ON DELETE SET NULL,
                model_id TEXT NOT NULL DEFAULT '',
                config_json TEXT NOT NULL DEFAULT '{}',
                updated_at TEXT NOT NULL
            )
            """,
            "INSERT INTO capability_slots (slot, provider_id, model_id, config_json, updated_at) "
            "SELECT slot, provider_id, model_id, config_json, updated_at FROM _v10_saved_slots",
            "DROP TABLE _v10_saved_slots",
        ),
    ),
    (
        11,
        "0011_mineru_pdf_checkpoints",
        (
            """
            CREATE TABLE source_mineru_pdf_parts (
                source_id TEXT NOT NULL,
                notebook_id TEXT NOT NULL,
                source_version INTEGER NOT NULL CHECK (source_version >= 1),
                plan TEXT NOT NULL,
                total_pages INTEGER NOT NULL CHECK (total_pages > 0),
                first_page INTEGER NOT NULL CHECK (first_page >= 0),
                last_page INTEGER NOT NULL CHECK (last_page BETWEEN first_page AND total_pages),
                segments_json BLOB,
                PRIMARY KEY (source_id, source_version, plan, first_page),
                FOREIGN KEY (source_id, notebook_id)
                    REFERENCES sources(id, notebook_id) ON DELETE CASCADE
            )
            """,
            "CREATE INDEX idx_mineru_pdf_parts_notebook "
            "ON source_mineru_pdf_parts(notebook_id, source_id, source_version)",
        ),
    ),
    (
        12,
        "0012_v2_forge_learning_tables",
        (
            """
            CREATE TABLE IF NOT EXISTS forge_assets (
                id TEXT PRIMARY KEY,
                notebook_id TEXT NOT NULL REFERENCES notebooks(id) ON DELETE CASCADE,
                kind TEXT NOT NULL CHECK (kind IN ('exam_paper', 'report', 'mindmap')),
                title TEXT NOT NULL,
                difficulty TEXT NOT NULL DEFAULT 'default',
                generation_mode TEXT NOT NULL DEFAULT 'grounded_offline',
                config_json TEXT NOT NULL DEFAULT '{}',
                content_markdown TEXT NOT NULL DEFAULT '',
                meta_json TEXT NOT NULL DEFAULT '{}',
                source_ids_json TEXT NOT NULL DEFAULT '[]',
                conversation_ids_json TEXT NOT NULL DEFAULT '[]',
                parent_asset_id TEXT,
                revision INTEGER NOT NULL DEFAULT 1 CHECK (revision >= 1),
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_forge_assets_nb_kind_updated "
            "ON forge_assets(notebook_id, kind, updated_at DESC, id ASC)",
            """
            CREATE TABLE IF NOT EXISTS forge_quiz_sessions (
                id TEXT PRIMARY KEY,
                notebook_id TEXT NOT NULL REFERENCES notebooks(id) ON DELETE CASCADE,
                title TEXT NOT NULL,
                mode TEXT NOT NULL CHECK (mode IN ('instant', 'mock', 'mistake_retry')),
                difficulty TEXT NOT NULL DEFAULT 'default',
                generation_mode TEXT NOT NULL DEFAULT 'grounded_offline',
                config_json TEXT NOT NULL DEFAULT '{}',
                questions_json TEXT NOT NULL DEFAULT '[]',
                answers_json TEXT NOT NULL DEFAULT '{}',
                score REAL,
                total_count INTEGER NOT NULL DEFAULT 0,
                correct_count INTEGER NOT NULL DEFAULT 0,
                status TEXT NOT NULL DEFAULT 'in_progress' CHECK (status IN ('in_progress', 'completed')),
                source_ids_json TEXT NOT NULL DEFAULT '[]',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                completed_at TEXT
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_forge_quiz_sessions_nb_updated "
            "ON forge_quiz_sessions(notebook_id, updated_at DESC, id ASC)",
            """
            CREATE TABLE IF NOT EXISTS forge_quiz_attempts (
                id TEXT PRIMARY KEY,
                session_id TEXT NOT NULL REFERENCES forge_quiz_sessions(id) ON DELETE CASCADE,
                notebook_id TEXT NOT NULL REFERENCES notebooks(id) ON DELETE CASCADE,
                question_index INTEGER NOT NULL CHECK (question_index >= 0),
                question_type TEXT NOT NULL,
                knowledge_point TEXT NOT NULL DEFAULT '',
                is_correct INTEGER NOT NULL CHECK (is_correct IN (0, 1)),
                user_answer_json TEXT NOT NULL DEFAULT 'null',
                elapsed_ms INTEGER NOT NULL DEFAULT 0 CHECK (elapsed_ms >= 0),
                created_at TEXT NOT NULL
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_forge_quiz_attempts_nb_created "
            "ON forge_quiz_attempts(notebook_id, created_at DESC)",
            """
            CREATE TABLE IF NOT EXISTS forge_mistakes (
                id TEXT PRIMARY KEY,
                notebook_id TEXT NOT NULL REFERENCES notebooks(id) ON DELETE CASCADE,
                source_session_id TEXT,
                question_fingerprint TEXT NOT NULL,
                question_type TEXT NOT NULL,
                stem TEXT NOT NULL,
                options_json TEXT NOT NULL DEFAULT '[]',
                answer_json TEXT NOT NULL DEFAULT 'null',
                explanation TEXT NOT NULL DEFAULT '',
                knowledge_point TEXT NOT NULL DEFAULT '',
                source_citation TEXT NOT NULL DEFAULT '',
                difficulty TEXT NOT NULL DEFAULT 'default',
                retry_correct_count INTEGER NOT NULL DEFAULT 0 CHECK (retry_correct_count >= 0),
                wrong_count INTEGER NOT NULL DEFAULT 1 CHECK (wrong_count >= 1),
                user_note TEXT NOT NULL DEFAULT '',
                tags_json TEXT NOT NULL DEFAULT '[]',
                is_removed INTEGER NOT NULL DEFAULT 0 CHECK (is_removed IN (0, 1)),
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                UNIQUE (notebook_id, question_fingerprint)
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_forge_mistakes_nb_active "
            "ON forge_mistakes(notebook_id, is_removed, updated_at DESC)",
            """
            CREATE TABLE IF NOT EXISTS forge_flashcards (
                id TEXT PRIMARY KEY,
                notebook_id TEXT NOT NULL REFERENCES notebooks(id) ON DELETE CASCADE,
                card_type TEXT NOT NULL DEFAULT 'qa' CHECK (card_type IN ('qa', 'cloze')),
                front TEXT NOT NULL,
                back TEXT NOT NULL,
                source_citation TEXT NOT NULL DEFAULT '',
                source_id TEXT,
                tags_json TEXT NOT NULL DEFAULT '[]',
                difficulty TEXT NOT NULL DEFAULT 'default',
                fsrs_state_json TEXT NOT NULL DEFAULT '{}',
                due_at TEXT NOT NULL,
                reps INTEGER NOT NULL DEFAULT 0 CHECK (reps >= 0),
                lapses INTEGER NOT NULL DEFAULT 0 CHECK (lapses >= 0),
                state INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_forge_flashcards_nb_due "
            "ON forge_flashcards(notebook_id, due_at ASC, id ASC)",
            """
            CREATE TABLE IF NOT EXISTS forge_flashcard_reviews (
                id TEXT PRIMARY KEY,
                card_id TEXT NOT NULL REFERENCES forge_flashcards(id) ON DELETE CASCADE,
                notebook_id TEXT NOT NULL REFERENCES notebooks(id) ON DELETE CASCADE,
                rating INTEGER NOT NULL CHECK (rating BETWEEN 1 AND 4),
                elapsed_ms INTEGER NOT NULL DEFAULT 0 CHECK (elapsed_ms >= 0),
                reviewed_at TEXT NOT NULL
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_forge_flashcard_reviews_nb_time "
            "ON forge_flashcard_reviews(notebook_id, reviewed_at DESC)",
            """
            CREATE TABLE IF NOT EXISTS forge_bookmarks (
                id TEXT PRIMARY KEY,
                notebook_id TEXT NOT NULL REFERENCES notebooks(id) ON DELETE CASCADE,
                title TEXT NOT NULL,
                excerpt TEXT NOT NULL,
                source_id TEXT,
                source_title TEXT NOT NULL DEFAULT '',
                page_number INTEGER,
                conversation_id TEXT,
                message_id TEXT,
                note TEXT NOT NULL DEFAULT '',
                tags_json TEXT NOT NULL DEFAULT '[]',
                created_at TEXT NOT NULL
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_forge_bookmarks_nb_created "
            "ON forge_bookmarks(notebook_id, created_at DESC)",
        ),
    ),
    (
        13,
        "0013_notebook_subject_and_exam_date",
        (
            "ALTER TABLE notebooks ADD COLUMN subject_category TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE notebooks ADD COLUMN exam_date TEXT NOT NULL DEFAULT ''",
        ),
    ),
    (
        14,
        "0014_forge_mistake_option_counts",
        ("ALTER TABLE forge_mistakes ADD COLUMN wrong_option_counts_json TEXT",),
    ),
    (
        15,
        "0015_forge_quiz_checkpoints",
        (
            """
            CREATE TABLE forge_quiz_checkpoints (
                notebook_id TEXT NOT NULL REFERENCES notebooks(id) ON DELETE CASCADE,
                request_key TEXT NOT NULL,
                questions_json TEXT NOT NULL,
                title TEXT NOT NULL,
                PRIMARY KEY (notebook_id, request_key)
            )
            """,
        ),
    ),
    (
        16,
        "0016_forge_source_provenance",
        ("ALTER TABLE sources ADD COLUMN forge_provenance_json TEXT",),
    ),
    (
        17,
        "0017_forge_exam_mistake_provenance",
        ("ALTER TABLE forge_mistakes ADD COLUMN exam_origin_json TEXT",),
    ),
    (
        18,
        "0018_forge_study_metadata",
        (
            "ALTER TABLE notebooks ADD COLUMN forge_deck_title TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE forge_mistakes ADD COLUMN reasons_json TEXT NOT NULL DEFAULT '[]'",
            "ALTER TABLE forge_mistakes ADD COLUMN hint TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE forge_mistakes ADD COLUMN saved_as_good INTEGER NOT NULL DEFAULT 0 CHECK (saved_as_good IN (0, 1))",
            "ALTER TABLE forge_mistakes ADD COLUMN wrong_count_offset INTEGER NOT NULL DEFAULT 0 CHECK (wrong_count_offset IN (0, 1))",
            "UPDATE forge_mistakes SET wrong_count_offset = 1 WHERE exam_origin_json IS NOT NULL",
            "ALTER TABLE forge_flashcards ADD COLUMN hint TEXT NOT NULL DEFAULT ''",
        ),
    ),
    (
        19,
        "0019_forge_folders",
        (
            """
            CREATE TABLE forge_folders (
                id TEXT PRIMARY KEY,
                notebook_id TEXT NOT NULL REFERENCES notebooks(id) ON DELETE CASCADE,
                scope TEXT NOT NULL CHECK (scope IN ('mistakes', 'artifacts')),
                name TEXT NOT NULL COLLATE NOCASE,
                UNIQUE (notebook_id, scope, name)
            )
            """,
            "ALTER TABLE forge_mistakes ADD COLUMN folder_id TEXT REFERENCES forge_folders(id) ON DELETE SET NULL",
            "CREATE INDEX idx_forge_mistakes_folder ON forge_mistakes(notebook_id, folder_id, is_removed)",
            """
            CREATE TABLE forge_folder_members (
                folder_id TEXT NOT NULL REFERENCES forge_folders(id) ON DELETE CASCADE,
                artifact_kind TEXT NOT NULL CHECK (artifact_kind IN ('exam_paper', 'report', 'mindmap', 'quiz', 'flashcards')),
                artifact_id TEXT NOT NULL,
                PRIMARY KEY (folder_id, artifact_kind, artifact_id)
            )
            """,
            "CREATE INDEX idx_forge_folder_artifact ON forge_folder_members(artifact_kind, artifact_id, folder_id)",
            """
            CREATE TRIGGER forge_asset_remove_folder_members AFTER DELETE ON forge_assets
            BEGIN DELETE FROM forge_folder_members WHERE artifact_kind = OLD.kind AND artifact_id = OLD.id; END
            """,
            """
            CREATE TRIGGER forge_quiz_remove_folder_members AFTER DELETE ON forge_quiz_sessions
            BEGIN DELETE FROM forge_folder_members WHERE artifact_kind = 'quiz' AND artifact_id = OLD.id; END
            """,
            """
            CREATE TRIGGER forge_flashcards_remove_empty_deck_members AFTER DELETE ON forge_flashcards
            WHEN NOT EXISTS (SELECT 1 FROM forge_flashcards WHERE notebook_id = OLD.notebook_id)
            BEGIN
                DELETE FROM forge_folder_members WHERE artifact_kind = 'flashcards'
                AND folder_id IN (SELECT id FROM forge_folders WHERE notebook_id = OLD.notebook_id);
            END
            """,
        ),
    ),
    (
        20,
        "0020_forge_mistake_tag_history",
        (
            """CREATE TABLE forge_mistake_tag_history (
                used_order INTEGER PRIMARY KEY AUTOINCREMENT,
                notebook_id TEXT NOT NULL REFERENCES notebooks(id) ON DELETE CASCADE,
                tag TEXT NOT NULL,
                UNIQUE (notebook_id, tag)
            )""",
            "CREATE INDEX idx_forge_mistake_tag_recent ON forge_mistake_tag_history(notebook_id, used_order DESC)",
            """INSERT INTO forge_mistake_tag_history(notebook_id, tag)
                SELECT m.notebook_id, j.value FROM forge_mistakes m, json_each(m.tags_json) j
                WHERE j.type = 'text' AND j.value <> ''
                GROUP BY m.notebook_id, j.value ORDER BY max(m.updated_at), j.value""",
            """CREATE TRIGGER forge_mistake_tags_insert AFTER INSERT ON forge_mistakes BEGIN
                INSERT OR REPLACE INTO forge_mistake_tag_history(notebook_id, tag)
                SELECT NEW.notebook_id, value FROM json_each(NEW.tags_json) WHERE type = 'text' AND value <> '' ORDER BY key;
            END""",
            """CREATE TRIGGER forge_mistake_tags_update AFTER UPDATE OF tags_json ON forge_mistakes BEGIN
                INSERT OR REPLACE INTO forge_mistake_tag_history(notebook_id, tag)
                SELECT NEW.notebook_id, value FROM json_each(NEW.tags_json)
                WHERE type = 'text' AND value <> '' AND value NOT IN (SELECT value FROM json_each(OLD.tags_json))
                ORDER BY key;
            END""",
            """UPDATE forge_mistakes SET reasons_json = (
                SELECT json_group_array(reason) FROM (
                    SELECT CASE value
                        WHEN '条件理解错误' THEN '条件误读'
                        WHEN '公式或定理误用' THEN '公式误用'
                        WHEN '推理跳步或逻辑混乱' THEN '推理失误'
                        WHEN '方法选择不当' THEN '方法不当'
                        WHEN '单位或符号出错' THEN '单位符号'
                        WHEN '图表读错' THEN '读图失误'
                        WHEN '粗心' THEN '粗心大意'
                        WHEN '时间分配不当' THEN '时间不足'
                        WHEN '知识点遗忘' THEN '知识遗忘'
                        ELSE value END AS reason
                    FROM json_each(reasons_json)
                    GROUP BY reason ORDER BY min(key)
                )
            ) WHERE reasons_json <> '[]'""",
        ),
    ),
    (
        21,
        "0021_conversation_question_images",
        (
            """CREATE TABLE conversation_question_images (
                message_id TEXT NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
                position INTEGER NOT NULL CHECK(position > 0),
                mime TEXT NOT NULL,
                content BLOB NOT NULL,
                PRIMARY KEY(message_id, position)
            )""",
        ),
    ),
    (
        22,
        "0022_source_annotations_and_indexability",
        (
            """CREATE TABLE IF NOT EXISTS source_page_annotations (
                id TEXT PRIMARY KEY,
                notebook_id TEXT NOT NULL REFERENCES notebooks(id) ON DELETE CASCADE,
                source_id TEXT NOT NULL,
                source_version INTEGER NOT NULL CHECK (source_version >= 1),
                page_number INTEGER NOT NULL CHECK (page_number >= 1),
                annotations_json TEXT NOT NULL DEFAULT '[]',
                updated_at TEXT NOT NULL,
                FOREIGN KEY (source_id, notebook_id)
                    REFERENCES sources(id, notebook_id) ON DELETE CASCADE,
                UNIQUE (source_id, source_version, page_number)
            )""",
            "CREATE INDEX IF NOT EXISTS idx_source_page_annotations_lookup "
            "ON source_page_annotations(notebook_id, source_id, source_version, page_number ASC)",
            """UPDATE sources
               SET index_status = 'not_indexed'
               WHERE index_status = 'unsupported'
                 AND kind IN ('document', 'presentation')""",
        ),
    ),
    (
        23,
        "0023_v24_conv_meta_message_ui_state_and_outline_toc",
        (
            "ALTER TABLE messages ADD COLUMN ui_state_json TEXT",
            "ALTER TABLE conversations ADD COLUMN is_primary INTEGER NOT NULL DEFAULT 0 CHECK (is_primary IN (0, 1))",
            "ALTER TABLE conversations ADD COLUMN pinned INTEGER NOT NULL DEFAULT 0 CHECK (pinned IN (0, 1))",
            "ALTER TABLE conversations ADD COLUMN parent_conversation_id TEXT",
            "ALTER TABLE conversations ADD COLUMN branched_from_message_id TEXT",
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_conversations_single_primary "
            "ON conversations(notebook_id) WHERE is_primary = 1",
            "CREATE INDEX IF NOT EXISTS idx_conversations_notebook_primary_pinned "
            "ON conversations(notebook_id, is_primary DESC, pinned DESC, updated_at DESC, id ASC)",
            "ALTER TABLE source_outlines ADD COLUMN toc_source TEXT NOT NULL DEFAULT 'heuristic'",
            "ALTER TABLE source_outlines ADD COLUMN node_count INTEGER NOT NULL DEFAULT 0",
        ),
    ),
    (
        24,
        "0024_backup_slot_chat_attachments_and_mistake_images",
        (
            "CREATE TEMP TABLE _v24_saved_slots AS SELECT slot, provider_id, model_id, config_json, updated_at FROM capability_slots",
            "DROP TABLE capability_slots",
            """
            CREATE TABLE capability_slots (
                slot TEXT PRIMARY KEY CHECK (
                    slot IN (
                        'chat',
                        'chat_backup',
                        'reasoning',
                        'vision',
                        'embedding',
                        'tts',
                        'stt',
                        'image_gen',
                        'web_search'
                    )
                ),
                provider_id TEXT REFERENCES provider_configs(id) ON DELETE SET NULL,
                model_id TEXT NOT NULL DEFAULT '',
                config_json TEXT NOT NULL DEFAULT '{}',
                updated_at TEXT NOT NULL
            )
            """,
            "INSERT INTO capability_slots (slot, provider_id, model_id, config_json, updated_at) "
            "SELECT slot, provider_id, model_id, config_json, updated_at FROM _v24_saved_slots",
            "DROP TABLE _v24_saved_slots",
            """
            CREATE TABLE IF NOT EXISTS chat_attachments (
                id TEXT PRIMARY KEY,
                notebook_id TEXT NOT NULL REFERENCES notebooks(id) ON DELETE CASCADE,
                conversation_id TEXT REFERENCES conversations(id) ON DELETE CASCADE,
                message_id TEXT REFERENCES messages(id) ON DELETE CASCADE,
                kind TEXT NOT NULL CHECK (kind IN ('image', 'document')),
                filename TEXT NOT NULL,
                mime TEXT NOT NULL,
                byte_size INTEGER NOT NULL CHECK (byte_size >= 0),
                width INTEGER,
                height INTEGER,
                sha256 TEXT NOT NULL,
                content_blob BLOB,
                extracted_text TEXT,
                saved_source_id TEXT,
                created_at TEXT NOT NULL
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_chat_attachments_nb_conv "
            "ON chat_attachments(notebook_id, conversation_id, created_at ASC)",
            "CREATE INDEX IF NOT EXISTS idx_chat_attachments_message "
            "ON chat_attachments(message_id, created_at ASC)",
            """
            CREATE TABLE IF NOT EXISTS forge_mistake_images (
                id TEXT PRIMARY KEY,
                notebook_id TEXT NOT NULL REFERENCES notebooks(id) ON DELETE CASCADE,
                mistake_id TEXT NOT NULL REFERENCES forge_mistakes(id) ON DELETE CASCADE,
                position INTEGER NOT NULL CHECK (position >= 1),
                filename TEXT NOT NULL,
                mime TEXT NOT NULL,
                width INTEGER,
                height INTEGER,
                content_blob BLOB NOT NULL,
                created_at TEXT NOT NULL
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_forge_mistake_images_lookup "
            "ON forge_mistake_images(mistake_id, position ASC)",
        ),
    ),
    (
        25,
        "0025_note_assets_independent_images",
        (
            """
            CREATE TABLE IF NOT EXISTS note_assets (
                id TEXT PRIMARY KEY,
                notebook_id TEXT NOT NULL REFERENCES notebooks(id) ON DELETE CASCADE,
                note_id TEXT NOT NULL REFERENCES notes(id) ON DELETE CASCADE,
                filename TEXT NOT NULL,
                mime TEXT NOT NULL,
                byte_size INTEGER NOT NULL CHECK (byte_size >= 0),
                width INTEGER,
                height INTEGER,
                sha256 TEXT NOT NULL,
                content_blob BLOB NOT NULL,
                created_at TEXT NOT NULL
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_note_assets_lookup "
            "ON note_assets(notebook_id, note_id, created_at ASC)",
        ),
    ),
    (
        26,
        "0026_skills_system",
        (
            """
            CREATE TABLE IF NOT EXISTS workspace_skills (
                id TEXT PRIMARY KEY,
                slug TEXT NOT NULL UNIQUE,
                name TEXT NOT NULL,
                category TEXT NOT NULL CHECK (category IN ('discipline', 'style', 'task')),
                description TEXT NOT NULL DEFAULT '',
                markdown TEXT NOT NULL,
                aliases_json TEXT NOT NULL DEFAULT '[]',
                scopes_json TEXT NOT NULL DEFAULT '["chat","exam","quiz","report"]',
                source_kind TEXT NOT NULL DEFAULT 'custom' CHECK (source_kind IN ('custom', 'imported', 'forked')),
                source_ref TEXT,
                base_builtin_id TEXT,
                warnings_json TEXT NOT NULL DEFAULT '[]',
                char_count INTEGER NOT NULL DEFAULT 0 CHECK (char_count >= 0),
                enabled_global INTEGER NOT NULL DEFAULT 0 CHECK (enabled_global IN (0, 1)),
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_workspace_skills_category "
            "ON workspace_skills(category, updated_at DESC)",
            """
            CREATE TABLE IF NOT EXISTS notebook_skill_bindings (
                notebook_id TEXT PRIMARY KEY REFERENCES notebooks(id) ON DELETE CASCADE,
                discipline_enabled INTEGER NOT NULL DEFAULT 0 CHECK (discipline_enabled IN (0, 1)),
                primary_skill_id TEXT,
                secondary_skill_id TEXT,
                extra_skill_ids_json TEXT NOT NULL DEFAULT '[]',
                user_overridden INTEGER NOT NULL DEFAULT 0 CHECK (user_overridden IN (0, 1)),
                auto_matched_reason TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL
            )
            """,
        ),
    ),
    (
        27,
        "0027_v25_adaptive_memory_concept_graph_and_paths",
        (
            "CREATE TEMP TABLE _v27_saved_slots AS SELECT slot, provider_id, model_id, config_json, updated_at FROM capability_slots",
            "DROP TABLE capability_slots",
            """
            CREATE TABLE capability_slots (
                slot TEXT PRIMARY KEY CHECK (
                    slot IN (
                        'chat',
                        'chat_backup',
                        'memory',
                        'reasoning',
                        'vision',
                        'embedding',
                        'tts',
                        'stt',
                        'image_gen',
                        'web_search'
                    )
                ),
                provider_id TEXT REFERENCES provider_configs(id) ON DELETE SET NULL,
                model_id TEXT NOT NULL DEFAULT '',
                config_json TEXT NOT NULL DEFAULT '{}',
                updated_at TEXT NOT NULL
            )
            """,
            "INSERT INTO capability_slots (slot, provider_id, model_id, config_json, updated_at) "
            "SELECT slot, provider_id, model_id, config_json, updated_at FROM _v27_saved_slots",
            "DROP TABLE _v27_saved_slots",
            """
            CREATE TABLE IF NOT EXISTS course_concept_nodes (
                id TEXT PRIMARY KEY,
                notebook_id TEXT NOT NULL REFERENCES notebooks(id) ON DELETE CASCADE,
                title TEXT NOT NULL,
                node_type TEXT NOT NULL DEFAULT 'concept' CHECK (node_type IN ('memory', 'concept', 'procedure', 'design')),
                summary TEXT NOT NULL DEFAULT '',
                applicability_notes TEXT NOT NULL DEFAULT '',
                exam_weight REAL NOT NULL DEFAULT 1.0 CHECK (exam_weight >= 0.1 AND exam_weight <= 5.0),
                source_refs_json TEXT NOT NULL DEFAULT '[]',
                aliases_json TEXT NOT NULL DEFAULT '[]',
                sort_order INTEGER NOT NULL DEFAULT 0,
                status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'mastered', 'skipped')),
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_course_concept_nodes_notebook "
            "ON course_concept_nodes(notebook_id, sort_order ASC, created_at ASC)",
            """
            CREATE TABLE IF NOT EXISTS course_concept_edges (
                id TEXT PRIMARY KEY,
                notebook_id TEXT NOT NULL REFERENCES notebooks(id) ON DELETE CASCADE,
                from_node_id TEXT NOT NULL REFERENCES course_concept_nodes(id) ON DELETE CASCADE,
                to_node_id TEXT NOT NULL REFERENCES course_concept_nodes(id) ON DELETE CASCADE,
                relation TEXT NOT NULL CHECK (relation IN ('depends_on', 'contrasts_with', 'extends')),
                note TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                UNIQUE(notebook_id, from_node_id, to_node_id, relation)
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_course_concept_edges_notebook "
            "ON course_concept_edges(notebook_id, from_node_id, to_node_id)",
            """
            CREATE TABLE IF NOT EXISTS course_memory_facts (
                id TEXT PRIMARY KEY,
                notebook_id TEXT NOT NULL REFERENCES notebooks(id) ON DELETE CASCADE,
                topic TEXT NOT NULL,
                fact_text TEXT NOT NULL,
                fact_kind TEXT NOT NULL DEFAULT 'blind_spot' CHECK (fact_kind IN ('blind_spot', 'misconception', 'boundary_gap', 'strength')),
                status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('pinned', 'active', 'resolved')),
                confidence REAL NOT NULL DEFAULT 0.6 CHECK (confidence >= 0.0 AND confidence <= 1.0),
                evidence_count INTEGER NOT NULL DEFAULT 1 CHECK (evidence_count >= 1),
                refs_json TEXT NOT NULL DEFAULT '[]',
                concept_node_id TEXT REFERENCES course_concept_nodes(id) ON DELETE SET NULL,
                user_edited INTEGER NOT NULL DEFAULT 0 CHECK (user_edited IN (0, 1)),
                last_reinforced_at TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_course_memory_facts_notebook "
            "ON course_memory_facts(notebook_id, status, updated_at DESC)",
            """
            CREATE TABLE IF NOT EXISTS course_profile_summaries (
                notebook_id TEXT PRIMARY KEY REFERENCES notebooks(id) ON DELETE CASCADE,
                summary_markdown TEXT NOT NULL DEFAULT '',
                user_locked INTEGER NOT NULL DEFAULT 0 CHECK (user_locked IN (0, 1)),
                last_extracted_at TEXT,
                last_extracted_message_created_at TEXT,
                last_extracted_turn_count INTEGER NOT NULL DEFAULT 0,
                updated_at TEXT NOT NULL
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS course_study_paths (
                notebook_id TEXT PRIMARY KEY REFERENCES notebooks(id) ON DELETE CASCADE,
                mode TEXT NOT NULL DEFAULT 'sprint' CHECK (mode IN ('sprint', 'mastery')),
                pace TEXT NOT NULL DEFAULT 'probe_first' CHECK (pace IN ('probe_first', 'teach_first')),
                daily_target_nodes INTEGER NOT NULL DEFAULT 3 CHECK (daily_target_nodes BETWEEN 1 AND 12),
                skipped_node_ids_json TEXT NOT NULL DEFAULT '[]',
                completed_node_ids_json TEXT NOT NULL DEFAULT '[]',
                deferred_node_ids_json TEXT NOT NULL DEFAULT '[]',
                updated_at TEXT NOT NULL
            )
            """,
        ),
    ),
    (
        28,
        "0028_v25_1_graph_chapters_and_quadrants",
        (
            "ALTER TABLE course_concept_nodes ADD COLUMN chapter_label TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE course_concept_nodes ADD COLUMN chapter_order INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE course_concept_nodes ADD COLUMN priority_tier TEXT NOT NULL DEFAULT 'auto' "
            "CHECK (priority_tier IN ('auto', 'red', 'yellow', 'blue', 'green', 'gray'))",
            "CREATE TEMP TABLE _v28_saved_paths AS "
            "SELECT notebook_id, mode, pace, daily_target_nodes, skipped_node_ids_json, "
            "       completed_node_ids_json, deferred_node_ids_json, updated_at "
            "FROM course_study_paths",
            "DROP TABLE course_study_paths",
            """
            CREATE TABLE course_study_paths (
                notebook_id TEXT PRIMARY KEY REFERENCES notebooks(id) ON DELETE CASCADE,
                mode TEXT NOT NULL DEFAULT 'sprint' CHECK (mode IN ('chapter', 'sprint', 'mastery')),
                pace TEXT NOT NULL DEFAULT 'probe_first' CHECK (pace IN ('probe_first', 'teach_first')),
                view_layout TEXT NOT NULL DEFAULT 'list' CHECK (view_layout IN ('list', 'quadrant', 'chapter')),
                daily_target_nodes INTEGER NOT NULL DEFAULT 3 CHECK (daily_target_nodes BETWEEN 1 AND 12),
                skipped_node_ids_json TEXT NOT NULL DEFAULT '[]',
                completed_node_ids_json TEXT NOT NULL DEFAULT '[]',
                deferred_node_ids_json TEXT NOT NULL DEFAULT '[]',
                updated_at TEXT NOT NULL
            )
            """,
            "INSERT INTO course_study_paths "
            "  (notebook_id, mode, pace, view_layout, daily_target_nodes, skipped_node_ids_json, "
            "   completed_node_ids_json, deferred_node_ids_json, updated_at) "
            "SELECT notebook_id, mode, pace, 'list', daily_target_nodes, skipped_node_ids_json, "
            "       completed_node_ids_json, deferred_node_ids_json, updated_at "
            "FROM _v28_saved_paths",
            "DROP TABLE _v28_saved_paths",
        ),
    ),
    (
        29,
        "0029_v25_3_radar_self_assessment",
        (
            "ALTER TABLE course_concept_nodes ADD COLUMN self_assessment TEXT NOT NULL DEFAULT 'unknown' "
            "CHECK (self_assessment IN ('unknown', 'weak', 'fuzzy', 'confident'))",
        ),
    ),
    (
        30,
        "0030_v26a_forge_interactive_html",
        (
            """
            CREATE TABLE IF NOT EXISTS forge_html_artifacts (
                id TEXT PRIMARY KEY,
                notebook_id TEXT NOT NULL REFERENCES notebooks(id) ON DELETE CASCADE,
                title TEXT NOT NULL,
                page_type TEXT NOT NULL DEFAULT 'auto'
                    CHECK (page_type IN ('auto', 'explainer', 'simulator', 'data_report', 'interactive_quiz')),
                depth TEXT NOT NULL DEFAULT 'detailed'
                    CHECK (depth IN ('concise', 'detailed', 'deep')),
                prompt TEXT NOT NULL DEFAULT '',
                source_ids_json TEXT NOT NULL DEFAULT '[]',
                conversation_ids_json TEXT NOT NULL DEFAULT '[]',
                config_json TEXT NOT NULL DEFAULT '{}',
                current_revision INTEGER NOT NULL DEFAULT 1,
                current_html TEXT NOT NULL DEFAULT '',
                meta_json TEXT NOT NULL DEFAULT '{}',
                verification_json TEXT NOT NULL DEFAULT '{}',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_forge_html_artifacts_nb_updated "
            "ON forge_html_artifacts(notebook_id, updated_at DESC, id ASC)",
            """
            CREATE TABLE IF NOT EXISTS forge_html_versions (
                id TEXT PRIMARY KEY,
                artifact_id TEXT NOT NULL REFERENCES forge_html_artifacts(id) ON DELETE CASCADE,
                notebook_id TEXT NOT NULL REFERENCES notebooks(id) ON DELETE CASCADE,
                revision INTEGER NOT NULL,
                instruction TEXT NOT NULL DEFAULT '',
                html_content TEXT NOT NULL,
                provider TEXT NOT NULL DEFAULT '',
                model TEXT NOT NULL DEFAULT '',
                verification_json TEXT NOT NULL DEFAULT '{}',
                created_at TEXT NOT NULL,
                UNIQUE(artifact_id, revision)
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_forge_html_versions_artifact_rev "
            "ON forge_html_versions(artifact_id, revision DESC)",
            "CREATE TEMP TABLE _v30_saved_folder_members AS "
            "SELECT folder_id, artifact_kind, artifact_id FROM forge_folder_members",
            "DROP TABLE forge_folder_members",
            """
            CREATE TABLE forge_folder_members (
                folder_id TEXT NOT NULL REFERENCES forge_folders(id) ON DELETE CASCADE,
                artifact_kind TEXT NOT NULL
                    CHECK (artifact_kind IN ('exam_paper', 'report', 'mindmap', 'quiz', 'flashcards', 'interactive_html')),
                artifact_id TEXT NOT NULL,
                PRIMARY KEY (folder_id, artifact_kind, artifact_id)
            )
            """,
            "INSERT INTO forge_folder_members (folder_id, artifact_kind, artifact_id) "
            "SELECT folder_id, artifact_kind, artifact_id FROM _v30_saved_folder_members",
            "DROP TABLE _v30_saved_folder_members",
            "CREATE INDEX idx_forge_folder_artifact ON forge_folder_members(artifact_kind, artifact_id, folder_id)",
            """
            CREATE TRIGGER IF NOT EXISTS forge_html_remove_folder_members AFTER DELETE ON forge_html_artifacts
            BEGIN DELETE FROM forge_folder_members WHERE artifact_kind = 'interactive_html' AND artifact_id = OLD.id; END
            """,
        ),
    ),
    (
        31,
        "0031_v26c_critic_capability_slot",
        (
            "CREATE TEMP TABLE _v31_saved_slots AS SELECT slot, provider_id, model_id, config_json, updated_at FROM capability_slots",
            "DROP TABLE capability_slots",
            """
            CREATE TABLE capability_slots (
                slot TEXT PRIMARY KEY CHECK (
                    slot IN (
                        'chat',
                        'chat_backup',
                        'memory',
                        'reasoning',
                        'critic',
                        'vision',
                        'embedding',
                        'tts',
                        'stt',
                        'image_gen',
                        'web_search'
                    )
                ),
                provider_id TEXT REFERENCES provider_configs(id) ON DELETE SET NULL,
                model_id TEXT NOT NULL DEFAULT '',
                config_json TEXT NOT NULL DEFAULT '{}',
                updated_at TEXT NOT NULL
            )
            """,
            "INSERT INTO capability_slots (slot, provider_id, model_id, config_json, updated_at) "
            "SELECT slot, provider_id, model_id, config_json, updated_at FROM _v31_saved_slots",
            "DROP TABLE _v31_saved_slots",
        ),
    ),
    (
        32,
        "0032_v26d_ppt_and_audio_overviews",
        (
            """
            CREATE TABLE IF NOT EXISTS forge_presentations (
                id TEXT PRIMARY KEY,
                notebook_id TEXT NOT NULL REFERENCES notebooks(id) ON DELETE CASCADE,
                title TEXT NOT NULL,
                theme TEXT NOT NULL DEFAULT 'academic_blue',
                difficulty TEXT NOT NULL DEFAULT 'default',
                config_json TEXT NOT NULL DEFAULT '{}',
                slides_json TEXT NOT NULL DEFAULT '[]',
                slide_count INTEGER NOT NULL DEFAULT 0,
                meta_json TEXT NOT NULL DEFAULT '{}',
                source_ids_json TEXT NOT NULL DEFAULT '[]',
                conversation_ids_json TEXT NOT NULL DEFAULT '[]',
                revision INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_forge_presentations_nb_updated "
            "ON forge_presentations(notebook_id, updated_at DESC, id ASC)",
            """
            CREATE TABLE IF NOT EXISTS forge_audio_overviews (
                id TEXT PRIMARY KEY,
                notebook_id TEXT NOT NULL REFERENCES notebooks(id) ON DELETE CASCADE,
                title TEXT NOT NULL,
                format_mode TEXT NOT NULL DEFAULT 'duo_podcast'
                    CHECK (format_mode IN ('solo_lecture', 'duo_podcast')),
                status TEXT NOT NULL DEFAULT 'ready'
                    CHECK (status IN ('script_draft', 'synthesizing', 'ready', 'failed')),
                script_json TEXT NOT NULL DEFAULT '[]',
                audio_storage_key TEXT NOT NULL DEFAULT '',
                audio_mime TEXT NOT NULL DEFAULT 'audio/mpeg',
                duration_seconds REAL NOT NULL DEFAULT 0.0,
                tts_config_json TEXT NOT NULL DEFAULT '{}',
                config_json TEXT NOT NULL DEFAULT '{}',
                meta_json TEXT NOT NULL DEFAULT '{}',
                source_ids_json TEXT NOT NULL DEFAULT '[]',
                conversation_ids_json TEXT NOT NULL DEFAULT '[]',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_forge_audio_overviews_nb_updated "
            "ON forge_audio_overviews(notebook_id, updated_at DESC, id ASC)",
            "CREATE TEMP TABLE _v32_saved_folder_members AS "
            "SELECT folder_id, artifact_kind, artifact_id FROM forge_folder_members",
            "DROP TABLE forge_folder_members",
            """
            CREATE TABLE forge_folder_members (
                folder_id TEXT NOT NULL REFERENCES forge_folders(id) ON DELETE CASCADE,
                artifact_kind TEXT NOT NULL
                    CHECK (artifact_kind IN (
                        'exam_paper', 'report', 'mindmap', 'quiz', 'flashcards',
                        'interactive_html', 'presentation', 'audio_overview'
                    )),
                artifact_id TEXT NOT NULL,
                PRIMARY KEY (folder_id, artifact_kind, artifact_id)
            )
            """,
            "INSERT INTO forge_folder_members (folder_id, artifact_kind, artifact_id) "
            "SELECT folder_id, artifact_kind, artifact_id FROM _v32_saved_folder_members",
            "DROP TABLE _v32_saved_folder_members",
            "CREATE INDEX idx_forge_folder_artifact ON forge_folder_members(artifact_kind, artifact_id, folder_id)",
            """
            CREATE TRIGGER IF NOT EXISTS forge_presentation_remove_folder_members AFTER DELETE ON forge_presentations
            BEGIN DELETE FROM forge_folder_members WHERE artifact_kind = 'presentation' AND artifact_id = OLD.id; END
            """,
            """
            CREATE TRIGGER IF NOT EXISTS forge_audio_remove_folder_members AFTER DELETE ON forge_audio_overviews
            BEGIN DELETE FROM forge_folder_members WHERE artifact_kind = 'audio_overview' AND artifact_id = OLD.id; END
            """,
        ),
    ),
    (
        33,
        "0033_v26b_interactive_study_books",
        (
            """
            CREATE TABLE IF NOT EXISTS forge_books (
                id TEXT PRIMARY KEY,
                notebook_id TEXT NOT NULL REFERENCES notebooks(id) ON DELETE CASCADE,
                title TEXT NOT NULL,
                subtitle TEXT NOT NULL DEFAULT '',
                depth_preset TEXT NOT NULL DEFAULT 'standard'
                    CHECK (depth_preset IN ('exam_sprint', 'standard', 'deep')),
                status TEXT NOT NULL DEFAULT 'outline_draft'
                    CHECK (status IN ('outline_draft', 'active', 'compiling', 'paused_error', 'completed')),
                config_json TEXT NOT NULL DEFAULT '{}',
                meta_json TEXT NOT NULL DEFAULT '{}',
                source_ids_json TEXT NOT NULL DEFAULT '[]',
                conversation_ids_json TEXT NOT NULL DEFAULT '[]',
                revision INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_forge_books_nb_updated "
            "ON forge_books(notebook_id, updated_at DESC, id ASC)",
            """
            CREATE TABLE IF NOT EXISTS forge_book_chapters (
                id TEXT PRIMARY KEY,
                book_id TEXT NOT NULL REFERENCES forge_books(id) ON DELETE CASCADE,
                notebook_id TEXT NOT NULL REFERENCES notebooks(id) ON DELETE CASCADE,
                chapter_index INTEGER NOT NULL,
                title TEXT NOT NULL,
                goal TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'pending'
                    CHECK (status IN ('pending', 'skipped', 'compiling', 'ready', 'failed')),
                priority_flag TEXT NOT NULL DEFAULT 'normal'
                    CHECK (priority_flag IN ('normal', 'focus')),
                estimated_minutes INTEGER NOT NULL DEFAULT 10,
                key_concepts_json TEXT NOT NULL DEFAULT '[]',
                error_message TEXT NOT NULL DEFAULT '',
                compiled_model TEXT NOT NULL DEFAULT '',
                revision INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_forge_book_chapters_book_order "
            "ON forge_book_chapters(book_id, chapter_index ASC, id ASC)",
            """
            CREATE TABLE IF NOT EXISTS forge_book_blocks (
                id TEXT PRIMARY KEY,
                chapter_id TEXT NOT NULL REFERENCES forge_book_chapters(id) ON DELETE CASCADE,
                book_id TEXT NOT NULL REFERENCES forge_books(id) ON DELETE CASCADE,
                notebook_id TEXT NOT NULL REFERENCES notebooks(id) ON DELETE CASCADE,
                block_index INTEGER NOT NULL,
                block_type TEXT NOT NULL
                    CHECK (block_type IN (
                        'intro', 'concept', 'worked_example', 'checkpoint_quiz', 'flashcards', 'looseleaf_ref'
                    )),
                title TEXT NOT NULL DEFAULT '',
                content_json TEXT NOT NULL DEFAULT '{}',
                source_refs_json TEXT NOT NULL DEFAULT '[]',
                revision INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_forge_book_blocks_chapter_order "
            "ON forge_book_blocks(chapter_id, block_index ASC, id ASC)",
            """
            CREATE TABLE IF NOT EXISTS forge_book_reader_state (
                book_id TEXT PRIMARY KEY REFERENCES forge_books(id) ON DELETE CASCADE,
                notebook_id TEXT NOT NULL REFERENCES notebooks(id) ON DELETE CASCADE,
                last_chapter_id TEXT,
                completed_chapters_json TEXT NOT NULL DEFAULT '[]',
                quiz_answers_json TEXT NOT NULL DEFAULT '{}',
                block_notes_json TEXT NOT NULL DEFAULT '{}',
                saved_mistakes_json TEXT NOT NULL DEFAULT '[]',
                saved_flashcards_json TEXT NOT NULL DEFAULT '[]',
                updated_at TEXT NOT NULL
            )
            """,
            "CREATE TEMP TABLE _v33_saved_folder_members AS "
            "SELECT folder_id, artifact_kind, artifact_id FROM forge_folder_members",
            "DROP TABLE forge_folder_members",
            """
            CREATE TABLE forge_folder_members (
                folder_id TEXT NOT NULL REFERENCES forge_folders(id) ON DELETE CASCADE,
                artifact_kind TEXT NOT NULL
                    CHECK (artifact_kind IN (
                        'exam_paper', 'report', 'mindmap', 'quiz', 'flashcards',
                        'interactive_html', 'presentation', 'audio_overview', 'study_book'
                    )),
                artifact_id TEXT NOT NULL,
                PRIMARY KEY (folder_id, artifact_kind, artifact_id)
            )
            """,
            "INSERT INTO forge_folder_members (folder_id, artifact_kind, artifact_id) "
            "SELECT folder_id, artifact_kind, artifact_id FROM _v33_saved_folder_members",
            "DROP TABLE _v33_saved_folder_members",
            "CREATE INDEX idx_forge_folder_artifact ON forge_folder_members(artifact_kind, artifact_id, folder_id)",
            """
            CREATE TRIGGER IF NOT EXISTS forge_book_remove_folder_members AFTER DELETE ON forge_books
            BEGIN DELETE FROM forge_folder_members WHERE artifact_kind = 'study_book' AND artifact_id = OLD.id; END
            """,
        ),
    ),
    (
        34,
        "0034_v27a_obsidian_integration",
        (
            """
            CREATE TABLE IF NOT EXISTS obsidian_vaults (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                root_path TEXT NOT NULL UNIQUE,
                default_sync_subdir TEXT NOT NULL DEFAULT 'ExamNotebook',
                enabled INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS obsidian_course_bindings (
                notebook_id TEXT PRIMARY KEY REFERENCES notebooks(id) ON DELETE CASCADE,
                vault_id TEXT NOT NULL REFERENCES obsidian_vaults(id) ON DELETE CASCADE,
                mount_mode TEXT NOT NULL DEFAULT 'folder'
                    CHECK (mount_mode IN ('folder', 'tag', 'moc')),
                mount_value TEXT NOT NULL DEFAULT '',
                mount_enabled INTEGER NOT NULL DEFAULT 0 CHECK (mount_enabled IN (0, 1)),
                sync_target_subdir TEXT NOT NULL DEFAULT '',
                auto_sync INTEGER NOT NULL DEFAULT 0 CHECK (auto_sync IN (0, 1)),
                copy_originals INTEGER NOT NULL DEFAULT 0 CHECK (copy_originals IN (0, 1)),
                mistake_granularity TEXT NOT NULL DEFAULT 'per_item'
                    CHECK (mistake_granularity IN ('per_item', 'by_topic')),
                sync_modules_json TEXT NOT NULL DEFAULT '{}',
                last_mount_scan_at TEXT,
                last_sync_at TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_obsidian_bindings_vault "
            "ON obsidian_course_bindings(vault_id)",
            """
            CREATE TABLE IF NOT EXISTS obsidian_live_links (
                id TEXT PRIMARY KEY,
                notebook_id TEXT NOT NULL REFERENCES notebooks(id) ON DELETE CASCADE,
                vault_id TEXT NOT NULL REFERENCES obsidian_vaults(id) ON DELETE CASCADE,
                source_id TEXT NOT NULL UNIQUE REFERENCES sources(id) ON DELETE CASCADE,
                rel_path TEXT NOT NULL,
                file_mtime_ns INTEGER NOT NULL DEFAULT 0,
                content_sha256 TEXT NOT NULL DEFAULT '',
                frontmatter_json TEXT NOT NULL DEFAULT '{}',
                tags_json TEXT NOT NULL DEFAULT '[]',
                wikilinks_json TEXT NOT NULL DEFAULT '[]',
                embeds_json TEXT NOT NULL DEFAULT '[]',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                UNIQUE (notebook_id, vault_id, rel_path)
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_obsidian_live_links_nb "
            "ON obsidian_live_links(notebook_id, vault_id)",
            """
            CREATE TABLE IF NOT EXISTS obsidian_sync_records (
                id TEXT PRIMARY KEY,
                notebook_id TEXT NOT NULL REFERENCES notebooks(id) ON DELETE CASCADE,
                vault_id TEXT NOT NULL REFERENCES obsidian_vaults(id) ON DELETE CASCADE,
                module_kind TEXT NOT NULL,
                artifact_key TEXT NOT NULL,
                rel_path TEXT NOT NULL,
                managed_hash TEXT NOT NULL,
                source_revision INTEGER NOT NULL DEFAULT 1,
                synced_at TEXT NOT NULL,
                UNIQUE (notebook_id, vault_id, artifact_key)
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_obsidian_sync_records_nb "
            "ON obsidian_sync_records(notebook_id, vault_id, module_kind)",
        ),
    ),
    (
        35,
        "0035_superseded_source_files",
        (
            "CREATE TABLE IF NOT EXISTS superseded_source_files (storage_key TEXT PRIMARY KEY)",
        ),
    ),
    (
        36,
        "0036_note_save_receipts",
        (
            """
            CREATE TABLE IF NOT EXISTS note_save_receipts (
                notebook_id TEXT NOT NULL REFERENCES notebooks(id) ON DELETE CASCADE,
                request_id TEXT NOT NULL,
                payload_hash TEXT NOT NULL,
                note_id TEXT REFERENCES notes(id) ON DELETE SET NULL,
                copied_images INTEGER NOT NULL,
                archived_sources INTEGER NOT NULL,
                PRIMARY KEY (notebook_id, request_id)
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_note_save_receipts_note ON note_save_receipts(note_id)",
        ),
    ),
    (
        37,
        "0037_message_answer_versions",
        (
            "ALTER TABLE messages ADD COLUMN active_version_index INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE answer_turns ADD COLUMN request_meta_json TEXT",
            """
            CREATE TABLE IF NOT EXISTS message_versions (
                id TEXT PRIMARY KEY,
                message_id TEXT NOT NULL,
                conversation_id TEXT NOT NULL,
                version_index INTEGER NOT NULL CHECK (version_index >= 0),
                style TEXT NOT NULL DEFAULT 'original' CHECK (
                    style IN ('original', 'retry', 'shorter', 'detailed', 'simpler', 'rigorous')
                ),
                run_id TEXT,
                content_json TEXT NOT NULL,
                ui_state_json TEXT,
                created_at TEXT NOT NULL,
                FOREIGN KEY (message_id, conversation_id)
                    REFERENCES messages(id, conversation_id) ON DELETE CASCADE,
                UNIQUE (message_id, version_index)
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_message_versions_conv_msg "
            "ON message_versions(conversation_id, message_id, version_index ASC)",
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_message_versions_run "
            "ON message_versions(conversation_id, run_id) WHERE run_id IS NOT NULL",
        ),
    ),
    (
        38,
        "0038_forge_batch_queue",
        (
            """
            CREATE TABLE IF NOT EXISTS forge_batch_jobs (
                id TEXT PRIMARY KEY,
                notebook_id TEXT NOT NULL REFERENCES notebooks(id) ON DELETE CASCADE,
                kind TEXT NOT NULL CHECK (kind IN ('quiz', 'flashcards', 'report', 'exam_paper')),
                title TEXT NOT NULL,
                split_mode TEXT NOT NULL CHECK (split_mode IN ('per_source', 'per_scope')),
                shared_payload_json TEXT NOT NULL DEFAULT '{}',
                status TEXT NOT NULL DEFAULT 'queued' CHECK (
                    status IN ('queued', 'running', 'completed', 'partial_failed', 'paused_error', 'cancelled')
                ),
                total_items INTEGER NOT NULL DEFAULT 0 CHECK (total_items >= 0),
                completed_items INTEGER NOT NULL DEFAULT 0 CHECK (completed_items >= 0),
                failed_items INTEGER NOT NULL DEFAULT 0 CHECK (failed_items >= 0),
                concurrency INTEGER NOT NULL DEFAULT 1 CHECK (concurrency >= 1),
                error_message TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                finished_at TEXT
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_forge_batch_jobs_nb_created "
            "ON forge_batch_jobs(notebook_id, created_at DESC, id ASC)",
            "CREATE INDEX IF NOT EXISTS idx_forge_batch_jobs_status "
            "ON forge_batch_jobs(status, updated_at DESC)",
            """
            CREATE TABLE IF NOT EXISTS forge_batch_items (
                id TEXT PRIMARY KEY,
                batch_id TEXT NOT NULL REFERENCES forge_batch_jobs(id) ON DELETE CASCADE,
                item_index INTEGER NOT NULL CHECK (item_index >= 0),
                label TEXT NOT NULL,
                payload_json TEXT NOT NULL DEFAULT '{}',
                status TEXT NOT NULL DEFAULT 'queued' CHECK (
                    status IN ('queued', 'running', 'completed', 'failed', 'cancelled')
                ),
                result_id TEXT,
                result_kind TEXT,
                result_title TEXT,
                result_count INTEGER,
                error_message TEXT NOT NULL DEFAULT '',
                attempts INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                UNIQUE (batch_id, item_index)
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_forge_batch_items_batch_order "
            "ON forge_batch_items(batch_id, item_index ASC)",
        ),
    ),
)


def migrate_learning_payload_v22_to_v24(
    raw: dict[str, Any], *, is_override: bool
) -> dict[str, Any]:
    """Deterministically upgrade a v22 learning-settings JSON dict to V2-4 fields without losing old values."""
    out = dict(raw)
    valid_guidance = ("step_by_step", "direct", "socratic")
    valid_boundary = ("moderate", "proactive", "off")
    valid_ui = ("auto", "proactive", "text_first")

    if out.get("guidance_mode") not in valid_guidance:
        t_style = out.get("teaching_style")
        c_depth = out.get("calc_depth")
        if t_style == "socratic":
            out["guidance_mode"] = "socratic"
        elif c_depth == "key_equations":
            out["guidance_mode"] = "direct"
        elif is_override and c_depth is None:
            out.setdefault("guidance_mode", None)
        else:
            out["guidance_mode"] = "step_by_step"

    if out.get("boundary_remind") not in valid_boundary:
        pr = out.get("pitfall_reminders")
        if pr in valid_boundary:
            out["boundary_remind"] = pr
        elif is_override:
            out.setdefault("boundary_remind", None)
        else:
            out["boundary_remind"] = "moderate"

    if out.get("ui_preference") not in valid_ui:
        vis = out.get("visual_preference")
        inter = out.get("interactive_preference")
        fc = out.get("flashcards_preference")
        qz = out.get("quiz_preference")
        comp_vals = [v for v in (vis, inter, fc, qz) if v is not None]
        if "proactive" in comp_vals:
            out["ui_preference"] = "proactive"
        elif vis == "text_first" or (
            comp_vals and all(v in ("text_first", "off", "manual") for v in comp_vals)
        ):
            out["ui_preference"] = "text_first"
        elif is_override and not comp_vals:
            out.setdefault("ui_preference", None)
        else:
            out["ui_preference"] = "auto"

    return out


def _backfill_v24_preferences(conn: sqlite3.Connection) -> None:
    """Idempotently migrate persisted global and per-course v22 learning settings during Migration 23."""
    row = conn.execute(
        "SELECT value_json FROM workspace_settings WHERE key = 'learning_profile_v1'"
    ).fetchone()
    if row and row[0]:
        try:
            parsed = json.loads(row[0])
            if isinstance(parsed, dict):
                migrated = migrate_learning_payload_v22_to_v24(parsed, is_override=False)
                if migrated != parsed:
                    conn.execute(
                        "UPDATE workspace_settings SET value_json = ? WHERE key = 'learning_profile_v1'",
                        (json.dumps(migrated, ensure_ascii=False),),
                    )
        except (TypeError, ValueError):
            pass

    ov_rows = conn.execute(
        "SELECT notebook_id, override_json FROM notebook_learning_overrides"
    ).fetchall()
    for ov_row in ov_rows:
        nb_id, raw_ov = ov_row[0], ov_row[1]
        if not raw_ov:
            continue
        try:
            parsed_ov = json.loads(raw_ov)
            if isinstance(parsed_ov, dict):
                migrated_ov = migrate_learning_payload_v22_to_v24(parsed_ov, is_override=True)
                if migrated_ov != parsed_ov:
                    conn.execute(
                        "UPDATE notebook_learning_overrides SET override_json = ? WHERE notebook_id = ?",
                        (json.dumps(migrated_ov, ensure_ascii=False), nb_id),
                    )
        except (TypeError, ValueError):
            pass

_VERIFIED_TABLES = (
    "schema_migrations",
    "notebooks",
    "source_folders",
    "sources",
    "source_chunks",
    "source_outlines",
    "source_chunk_embeddings",
    "source_evidence_assets",
    "source_index_jobs",
    "source_cleanup_jobs",
    "superseded_source_files",
    "source_parse_meta",
    "source_mineru_pdf_parts",
    "source_page_annotations",
    "notes",
    "conversations",
    "conversation_compactions",
    "messages",
    "message_versions",
    "answer_turns",
    "workspace_settings",
    "notebook_learning_overrides",
    "course_learning_memories",
    "provider_configs",
    "capability_slots",
    "forge_assets",
    "forge_quiz_sessions",
    "forge_quiz_checkpoints",
    "forge_quiz_attempts",
    "forge_mistakes",
    "forge_flashcards",
    "forge_flashcard_reviews",
    "forge_bookmarks",
    "forge_folders",
    "forge_folder_members",
    "forge_mistake_tag_history",
    "conversation_question_images",
    "chat_attachments",
    "forge_mistake_images",
    "note_assets",
    "note_save_receipts",
    "workspace_skills",
    "notebook_skill_bindings",
    "course_concept_nodes",
    "course_concept_edges",
    "course_memory_facts",
    "course_profile_summaries",
    "course_study_paths",
    "forge_html_artifacts",
    "forge_html_versions",
    "forge_presentations",
    "forge_audio_overviews",
    "forge_books",
    "forge_book_chapters",
    "forge_book_blocks",
    "forge_book_reader_state",
    "forge_batch_jobs",
    "forge_batch_items",
)


def _default_config_root() -> Path:
    env_dir = os.environ.get("EXAMNOTEBOOK_CONFIG_DIR", "").strip()
    if env_dir:
        return Path(env_dir)
    local_app_data = os.environ.get("LOCALAPPDATA", "").strip()
    base = Path(local_app_data) if local_app_data else Path.home()
    return base / "ExamNotebook"


def _is_test_runtime() -> bool:
    """Detect whether the process is running under automated tests unless explicitly opted out."""
    if os.environ.get("EXAMNOTEBOOK_ALLOW_LIVE_WORKSPACE", "").strip() == "1":
        return False
    if os.environ.get("PYTEST_CURRENT_TEST", "").strip():
        return True
    if os.environ.get("EXAMNOTEBOOK_TEST_MODE", "").strip() == "1":
        return True
    if os.environ.get("PLAYWRIGHT_TEST", "").strip() == "1":
        return True
    return "pytest" in sys.modules


def _windows_known_folder_path(
    data1: int, data2: int, data3: int, data4: tuple[int, ...]
) -> Path | None:
    """Query a real Windows Known Folder via SHGetKnownFolderPath (immune to env overrides)."""
    if os.name != "nt":
        return None
    try:
        folder_id = _WindowsGuid(data1, data2, data3, (ctypes.c_ubyte * 8)(*data4))
        shell32 = ctypes.windll.shell32
        ole32 = ctypes.windll.ole32
        shell32.SHGetKnownFolderPath.argtypes = [
            ctypes.POINTER(_WindowsGuid),
            ctypes.c_uint32,
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_void_p),
        ]
        shell32.SHGetKnownFolderPath.restype = ctypes.c_long
        ole32.CoTaskMemFree.argtypes = [ctypes.c_void_p]
        ole32.CoTaskMemFree.restype = None

        raw_ptr = ctypes.c_void_p()
        hr = shell32.SHGetKnownFolderPath(
            ctypes.byref(folder_id), 0, None, ctypes.byref(raw_ptr)
        )
        try:
            if hr != 0 or not raw_ptr.value:
                return None
            value = ctypes.wstring_at(raw_ptr.value).strip()
            return Path(value) if value else None
        finally:
            if raw_ptr.value:
                ole32.CoTaskMemFree(raw_ptr)
    except (AttributeError, OSError, ValueError):
        return None


def _windows_known_local_appdata() -> Path | None:
    """Return real OS LocalAppData via FOLDERID_LocalAppData {F1B32785-6FBA-4FCF-9D55-7B8E7F157091}."""
    return _windows_known_folder_path(
        0xF1B32785, 0x6FBA, 0x4FCF, (0x9D, 0x55, 0x7B, 0x8E, 0x7F, 0x15, 0x70, 0x91)
    )


def _windows_known_profile() -> Path | None:
    """Return real OS user profile via FOLDERID_Profile {5E6C858F-0E22-4760-9AFE-EA3317B67173}."""
    return _windows_known_folder_path(
        0x5E6C858F, 0x0E22, 0x4760, (0x9A, 0xFE, 0xEA, 0x33, 0x17, 0xB6, 0x71, 0x73)
    )


def _live_user_config_roots() -> list[Path]:
    """Return real OS-level user config directories independent of overridden env vars."""
    candidates: list[Path] = []
    if os.name == "nt":
        known_local = _windows_known_local_appdata()
        if known_local is not None:
            candidates.append(known_local / "ExamNotebook")
        known_profile = _windows_known_profile()
        if known_profile is not None:
            candidates.append(known_profile / "AppData" / "Local" / "ExamNotebook")
            candidates.append(known_profile / "ExamNotebook")
        if _INITIAL_LOCALAPPDATA:
            candidates.append(Path(_INITIAL_LOCALAPPDATA) / "ExamNotebook")

    homes: list[Path] = []
    try:
        homes.append(Path.home())
    except RuntimeError:
        pass
    if os.name == "nt":
        userprofile = os.environ.get("USERPROFILE", "").strip()
        if userprofile:
            homes.append(Path(userprofile))
        homedrive = os.environ.get("HOMEDRIVE", "").strip()
        homepath = os.environ.get("HOMEPATH", "").strip()
        if homedrive and homepath:
            homes.append(Path(f"{homedrive}{homepath}"))

    seen_homes: set[Path] = set()
    for home in homes:
        try:
            resolved_home = _resolve_path(home)
        except WorkspaceError:
            continue
        if resolved_home in seen_homes:
            continue
        seen_homes.add(resolved_home)
        if os.name == "nt":
            candidates.append(resolved_home / "AppData" / "Local" / "ExamNotebook")
            candidates.append(resolved_home / "ExamNotebook")
        else:
            candidates.append(resolved_home / ".config" / "ExamNotebook")
            candidates.append(resolved_home / "ExamNotebook")

    result: list[Path] = []
    seen: set[Path] = set()
    for candidate in candidates:
        try:
            resolved = _resolve_path(candidate)
        except WorkspaceError:
            continue
        if resolved not in seen:
            seen.add(resolved)
            result.append(resolved)
    return result


def _live_user_data_roots(live_config_roots: Sequence[Path]) -> list[Path]:
    """Return protected live data roots derived from real user config directories."""
    roots: list[Path] = []
    seen: set[Path] = set()

    def _add(path: Path) -> None:
        try:
            resolved = _resolve_path(path)
        except WorkspaceError:
            return
        if resolved not in seen:
            seen.add(resolved)
            roots.append(resolved)

    for cfg in live_config_roots:
        _add(cfg / "workspace")
        loc_file = cfg / "workspace-location.json"
        if not loc_file.is_file():
            continue
        try:
            payload = json.loads(loc_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(payload, dict):
            raw_path = payload.get("path")
            if isinstance(raw_path, str):
                raw_path = raw_path.strip()
                if raw_path and "\x00" not in raw_path and Path(raw_path).is_absolute():
                    _add(Path(raw_path))
    return roots


def _parse_max_upload_bytes() -> int | None:
    raw = os.environ.get("EXAMNOTEBOOK_MAX_UPLOAD_MIB", "").strip()
    if not raw:
        return DEFAULT_MAX_UPLOAD_MIB * 1024 * 1024
    try:
        mib = int(raw)
    except ValueError as exc:
        raise WorkspaceError(
            500, "invalid_config", "EXAMNOTEBOOK_MAX_UPLOAD_MIB 必须为非负整数。"
        ) from exc
    if mib < 0:
        raise WorkspaceError(
            500, "invalid_config", "EXAMNOTEBOOK_MAX_UPLOAD_MIB 不能为负数。"
        )
    return None if mib == 0 else mib * 1024 * 1024


def _strip_win_extended_drive_prefix(path: Path) -> Path:
    """Strip Windows extended drive prefix `\\\\?\\X:\\...` while preserving `\\\\?\\UNC\\...`."""
    if os.name != "nt":
        return path
    raw = str(path)
    if (
        len(raw) >= 7
        and raw.startswith("\\\\?\\")
        and raw[4].isalpha()
        and raw[5] == ":"
        and raw[6] in ("\\", "/")
    ):
        return Path(raw[4:])
    return path


def _resolve_path(path: Path) -> Path:
    try:
        normalized = _strip_win_extended_drive_prefix(path)
        resolved = normalized.resolve(strict=False)
        return _strip_win_extended_drive_prefix(resolved)
    except (OSError, RuntimeError, ValueError) as exc:
        raise WorkspaceError(422, "invalid_path", "提供的存储路径无效。") from exc


def _overlaps(a: Path, b: Path) -> bool:
    a_norm = _strip_win_extended_drive_prefix(a)
    b_norm = _strip_win_extended_drive_prefix(b)
    return a_norm == b_norm or a_norm.is_relative_to(b_norm) or b_norm.is_relative_to(a_norm)


def _is_unc_or_device_path(raw: str) -> bool:
    return raw.startswith("\\\\") or raw.startswith("//")


def _parse_target_path(target: Path | str) -> Path:
    if isinstance(target, (str, Path)):
        raw = str(target).strip()
        if not raw or "\x00" in raw:
            raise WorkspaceError(422, "invalid_path", "目标路径不能为空或包含非法字符。")
    else:
        raise WorkspaceError(422, "invalid_path", "目标路径格式无效。")

    if _is_unc_or_device_path(raw):
        raise WorkspaceError(
            422, "invalid_path", "暂不支持网络共享或设备路径，请选择本机磁盘目录。"
        )

    candidate = Path(raw)
    if not candidate.is_absolute():
        raise WorkspaceError(422, "invalid_path", "目标路径必须为绝对路径。")

    resolved = _resolve_path(candidate)
    if _is_unc_or_device_path(str(resolved)):
        raise WorkspaceError(
            422, "invalid_path", "暂不支持网络共享或设备路径，请选择本机磁盘目录。"
        )
    return resolved


def _is_readonly_windows_volume(anchor: Path) -> bool:
    if os.name != "nt":
        return False
    root = anchor.anchor
    if not root:
        return False
    try:
        flags = ctypes.c_uint32(0)
        ok = ctypes.windll.kernel32.GetVolumeInformationW(
            ctypes.c_wchar_p(root),
            None,
            0,
            None,
            None,
            ctypes.byref(flags),
            None,
            0,
        )
        if not ok:
            return False
        return bool(flags.value & _FILE_READ_ONLY_VOLUME)
    except (AttributeError, OSError):
        return False


def _check_directory_access(anchor: Path) -> None:
    """Verify known read/write preconditions without writing to the user's directory."""
    try:
        next(anchor.iterdir(), None)
    except PermissionError as exc:
        raise WorkspaceError(
            403, "permission_denied", "没有权限访问目标目录，请更换目录或检查权限。"
        ) from exc
    except OSError as exc:
        raise WorkspaceError(422, "invalid_path", "无法读取目标目录。") from exc

    if os.name == "nt":
        if _is_readonly_windows_volume(anchor):
            raise WorkspaceError(
                403, "permission_denied", "目标磁盘为只读卷，无法写入工作区数据。"
            )
    elif not os.access(anchor, os.R_OK | os.W_OK | os.X_OK):
        raise WorkspaceError(
            403, "permission_denied", "目标目录没有写入权限，请更换目录或检查权限。"
        )


def _sha256_file(path: Path) -> tuple[str, int]:
    digest = hashlib.sha256()
    total = 0
    with path.open("rb") as handle:
        while chunk := handle.read(COPY_CHUNK_BYTES):
            digest.update(chunk)
            total += len(chunk)
    return digest.hexdigest(), total


class WorkspaceStore:
    """Provides paths and SQLite transactions for an initialized workspace root."""

    def __init__(self, root: Path, max_upload_bytes: int | None = None) -> None:
        self.root: Path = _resolve_path(root)
        self.originals: Path = self.root / "originals"
        self.previews: Path = self.root / "previews"
        self.staging: Path = self.root / "staging"
        self.db_path: Path = self.root / "workspace.sqlite3"
        self.max_upload_bytes: int | None = max_upload_bytes

    def initialize(self, *, create: bool = True) -> None:
        """Create workspace directories and apply pending numbered SQLite migrations."""
        self.root.mkdir(parents=True, exist_ok=True)
        self.originals.mkdir(parents=True, exist_ok=True)
        self.previews.mkdir(parents=True, exist_ok=True)
        self.staging.mkdir(parents=True, exist_ok=True)

        conn = sqlite3.connect(
            self.db_path.as_uri() + ("?mode=rwc" if create else "?mode=rw"),
            uri=True, timeout=30.0, isolation_level=None, check_same_thread=False
        )
        try:
            conn.execute("PRAGMA foreign_keys = ON")
            conn.execute("PRAGMA busy_timeout = 30000")
            conn.execute("PRAGMA journal_mode = WAL")
            conn.execute("PRAGMA synchronous = NORMAL")
            conn.execute("BEGIN IMMEDIATE")
            try:
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS schema_migrations (
                        version INTEGER PRIMARY KEY,
                        name TEXT NOT NULL,
                        applied_at TEXT NOT NULL
                    )
                    """
                )
                applied = {
                    row[0]
                    for row in conn.execute(
                        "SELECT version FROM schema_migrations"
                    ).fetchall()
                }
                latest = 0
                for version, name, statements in sorted(MIGRATIONS, key=lambda m: m[0]):
                    latest = max(latest, version)
                    if version in applied:
                        continue
                    for sql in statements:
                        conn.execute(sql)
                    if version == 23:
                        _backfill_v24_preferences(conn)
                    conn.execute(
                        "INSERT INTO schema_migrations (version, name, applied_at) "
                        "VALUES (?, ?, ?)",
                        (version, name, utc_now()),
                    )
                current_user_version = conn.execute("PRAGMA user_version").fetchone()[0]
                if current_user_version < latest:
                    conn.execute(f"PRAGMA user_version = {latest}")
                conn.commit()
            except Exception:
                if conn.in_transaction:
                    conn.rollback()
                raise
        finally:
            conn.close()

    def usable_free_bytes(self) -> int:
        """Return usable free bytes on the filesystem hosting this workspace root."""
        return shutil.disk_usage(self.root).free

    @contextmanager
    def transaction(self, *, write: bool = False) -> Iterator[sqlite3.Connection]:
        """Yield a configured SQLite connection inside a read or immediate write transaction."""
        conn = sqlite3.connect(
            self.db_path, timeout=30.0, isolation_level=None, check_same_thread=False
        )
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA foreign_keys = ON")
            conn.execute("PRAGMA busy_timeout = 30000")
            if write:
                conn.execute("BEGIN IMMEDIATE")
                from ..cloud import policy
                if policy.CLOUD:
                    before = policy.pages(conn)
            else:
                conn.execute("PRAGMA query_only = ON")
                conn.execute("BEGIN")
            try:
                yield conn
                if write and conn.in_transaction:
                    if policy.CLOUD:
                        policy.check_commit(conn, before)
                    conn.commit()
                elif conn.in_transaction:
                    conn.rollback()
            except Exception:
                if conn.in_transaction:
                    conn.rollback()
                raise
        finally:
            conn.close()


class WorkspaceManager:
    """Manages active workspace root configuration, leases, and atomic storage migration."""

    def __init__(
        self, config_root: Path | None = None, data_root: Path | None = None, *, serving: bool = False
    ) -> None:
        self._explicit_config_root: bool = config_root is not None
        raw_config = Path(config_root) if config_root is not None else _default_config_root()
        self.config_root: Path = _resolve_path(raw_config)
        self.location_file: Path = self.config_root / "workspace-location.json"
        self._repo_root: Path = _resolve_path(REPO_ROOT)

        default_candidate = (
            Path(data_root)
            if data_root is not None
            else (self.config_root / "workspace")
        )
        self.default_root: Path = _resolve_path(default_candidate)
        self._max_upload_bytes: int | None = _parse_max_upload_bytes()

        from .existing import instance_lock

        self._config_lock = None
        self._root_lock = None
        self._pending_file = self.config_root / "workspace-next.json"
        self._pending_path: Path | None = None
        self._previous_path: Path | None = None
        self._switch_error = ""
        try:
            # Enforce live config-root guard before taking any locks or reading config files.
            self._enforce_test_isolation_guard(None)
            self._config_lock = instance_lock(self.config_root) if serving else None
            self._start(data_root)
        except Exception:
            self.close()
            raise

    def close(self) -> None:
        for lock in (self._root_lock, self._config_lock):
            if lock:
                lock.release()

    def _enforce_test_isolation_guard(self, active_root: Path | None) -> None:
        """Hard circuit-breaker preventing test runs from opening real user config/data roots."""
        if not _is_test_runtime():
            return
        live_configs = _live_user_config_roots()
        for live_cfg in live_configs:
            if _overlaps(self.config_root, live_cfg):
                raise _TestIsolationError(
                    f"Refusing to open live user workspace in test mode (config_root={self.config_root})"
                )
        if active_root is None:
            return
        live_datas = _live_user_data_roots(live_configs)
        for live_data in live_datas:
            if _overlaps(active_root, live_data):
                raise _TestIsolationError(
                    f"Refusing to open live user workspace in test mode (active_root={active_root})"
                )
            if _overlaps(self.default_root, live_data):
                raise _TestIsolationError(
                    f"Refusing to open live user workspace in test mode (default_root={self.default_root})"
                )

    def _start(self, data_root: Path | None) -> None:
        from .existing import instance_lock, is_new_workspace

        active_root = self._resolve_initial_root(data_root)
        self._enforce_test_isolation_guard(active_root)
        if data_root is not None:
            self._validate_workspace_root(self.default_root)
        self._validate_workspace_root(active_root)

        self._cond = threading.Condition()
        self._active_leases = 0
        self._migrating = False
        self._migration_waiters = 0

        configured = self.location_file.exists()
        if configured:
            db_file = active_root / "workspace.sqlite3"
            if not active_root.is_dir() or not db_file.is_file():
                raise WorkspaceError(
                    503,
                    "workspace_missing",
                    "已配置的工作区目录或数据库文件缺失，请检查存储位置。",
                )

        if self._config_lock:
            self._root_lock = instance_lock(active_root)
        if self._config_lock and os.environ.get("EXAMNOTEBOOK_CLOUD") == "1" and os.environ.get("EXAM_CLOUD_PROFILE") == "personal":
            from ..cloud.personal import check_pair, directories
            from .providers.crypto import pin_personal_key

            if directories() != (self.config_root, active_root):
                raise RuntimeError("personal workspace path mismatch")
            pin_personal_key(check_pair(self.config_root, active_root))
        self._store = WorkspaceStore(active_root, max_upload_bytes=self._max_upload_bytes)
        if self._pending_file.exists():
            self.new_workspace = False
            if self._resume_switch():
                return
            if not self._store.db_path.is_file():
                raise WorkspaceError(503, "workspace_missing", "原工作区已不可用，请先恢复原目录。")
        self.new_workspace = is_new_workspace(self._store, configured=configured)
        self._store.initialize(create=self.new_workspace)
        if self.new_workspace:
            # Opt into sending images separately from binding a chat/vision model.
            # Existing workspaces (including legacy implicit defaults) are untouched.
            from .knowledge.parsers.base import PARSER_RETRIEVAL_SETTINGS_KEY, ParserRetrievalSettings
            initial = ParserRetrievalSettings(image_parser="local_ocr", image_vision_enabled=False)
            with self._store.transaction(write=True) as conn:
                conn.execute(
                    "INSERT OR IGNORE INTO workspace_settings(key,value_json,updated_at) VALUES(?,?,?)",
                    (PARSER_RETRIEVAL_SETTINGS_KEY, initial.model_dump_json(), utc_now()),
                )

    def _uses_env_data_dir(self) -> bool:
        """Whether EXAMNOTEBOOK_DATA_DIR applies to this WorkspaceManager instance."""
        return not self._explicit_config_root

    def _resolve_initial_root(self, data_root: Path | None) -> Path:
        env_data = os.environ.get("EXAMNOTEBOOK_DATA_DIR", "").strip()
        env_path: Path | None = None
        if data_root is None and env_data and self._uses_env_data_dir():
            raw_env_path = Path(env_data)
            if not raw_env_path.is_absolute():
                raise WorkspaceError(
                    500, "invalid_config", "EXAMNOTEBOOK_DATA_DIR 必须为绝对路径。"
                )
            env_path = _resolve_path(raw_env_path)

        if self.location_file.exists():
            try:
                payload = json.loads(self.location_file.read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                raise WorkspaceError(
                    500, "invalid_config", "工作区位置配置文件无法读取或格式无效。"
                ) from exc
            if not isinstance(payload, dict) or not isinstance(payload.get("path"), str):
                raise WorkspaceError(
                    500, "invalid_config", "工作区位置配置文件缺少有效的 path 字段。"
                )
            previous = payload.get("previous_path")
            resolved_previous: Path | None = None
            if isinstance(previous, str) and Path(previous).is_absolute():
                self._previous_path = Path(previous)
                resolved_previous = _resolve_path(self._previous_path)
            raw_path = payload["path"].strip()
            if not raw_path or "\x00" in raw_path or not Path(raw_path).is_absolute():
                raise WorkspaceError(
                    500, "invalid_config", "工作区位置配置文件中的路径无效。"
                )
            configured_path = _resolve_path(Path(raw_path))

            if data_root is not None:
                explicit_root = self.default_root
                if explicit_root != configured_path and (
                    resolved_previous is None or explicit_root != resolved_previous
                ):
                    raise WorkspaceError(
                        500,
                        "workspace_config_conflict",
                        f"显式指定的 data_root ({explicit_root}) 与配置目录中的 workspace-location.json ({configured_path}) 不一致，拒绝静默覆盖。",
                    )
            explicit_config_env = bool(os.environ.get("EXAMNOTEBOOK_CONFIG_DIR", "").strip())
            if env_path is not None and env_path != configured_path:
                if not (
                    explicit_config_env
                    and resolved_previous is not None
                    and env_path == resolved_previous
                ):
                    raise WorkspaceError(
                        500,
                        "workspace_config_conflict",
                        f"EXAMNOTEBOOK_DATA_DIR ({env_path}) 与配置目录中的 workspace-location.json ({configured_path}) 不一致，拒绝静默覆盖。",
                    )
            return configured_path

        if data_root is not None:
            return self.default_root
        if env_path is not None:
            return env_path
        return self.default_root

    def _validate_workspace_root(self, candidate: Path) -> None:
        if _overlaps(candidate, self._repo_root):
            raise WorkspaceError(
                422, "invalid_path", "工作区数据目录不能位于项目仓库内或包含项目仓库。"
            )
        phase0_root = _resolve_path(self.config_root / "phase0")
        if _overlaps(candidate, phase0_root):
            raise WorkspaceError(
                422, "invalid_path", "工作区目录不能与 Phase 0 数据目录重叠。"
            )
        default_workspace = _resolve_path(self.config_root / "workspace")
        if candidate != default_workspace and _overlaps(candidate, self.config_root):
            raise WorkspaceError(
                422, "invalid_path", "工作区目录不能与配置目录重叠。"
            )

    def settings(self) -> dict[str, str | int | None]:
        """Return the current storage root, default path, and upload size limit."""
        with self._cond:
            current_root = self._store.root
        return {
            "path": str(current_root),
            "default_path": str(self.default_root),
            "max_upload_bytes": self._max_upload_bytes,
            **({"previous_path": str(self._previous_path)} if self._previous_path else {}),
            **({"pending_path": str(self._pending_path)} if self._pending_path else {}),
            **({"switch_error": self._switch_error} if self._switch_error else {}),
        }

    @contextmanager
    def lease(self) -> Iterator[WorkspaceStore]:
        """Acquire a shared workspace lease, failing with 409 while migration is active."""
        with self._cond:
            if self._migrating or self._migration_waiters > 0:
                raise WorkspaceError(
                    409,
                    "migration_in_progress",
                    "工作区正在迁移存储目录，请稍后重试。",
                )
            self._active_leases += 1
            store = self._store
        try:
            yield store
        finally:
            with self._cond:
                self._active_leases -= 1
                if self._active_leases == 0:
                    self._cond.notify_all()

    def migrate(
        self, target: Path, *, expected_current_path: Path | None = None
    ) -> WorkspaceStore:
        """Atomically migrate SQLite data and originals to an empty validated target."""
        from .existing import reserved_database

        with self._exclusive(), reserved_database(self._store.db_path) as conn:
            return self._perform_migrate(target, conn, expected_current_path=expected_current_path)

    @contextmanager
    def _exclusive(self, *, cancel: bool = False):
        with self._cond:
            if self._pending_path and not cancel:
                raise WorkspaceError(409, "switch_pending", "已有待重启的切换，请先撤销或重启。")
            if self._migrating or self._migration_waiters > 0:
                raise WorkspaceError(
                    409,
                    "migration_in_progress",
                    "已有存储目录迁移正在进行，请稍后重试。",
                )
            self._migration_waiters += 1
            deadline = time.monotonic() + LEASE_WAIT_TIMEOUT_SECONDS
            try:
                while self._active_leases > 0:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise WorkspaceError(
                            409,
                            "workspace_busy",
                            "工作区正被其他请求占用，请稍后再试迁移。",
                        )
                    self._cond.wait(timeout=remaining)
                self._migrating = True
            finally:
                self._migration_waiters -= 1
        try:
            yield
        finally:
            with self._cond:
                self._migrating = False
                self._cond.notify_all()

    def existing(self, source: str, target: str | None, confirmation: str | None = None) -> dict:
        """Preview or schedule a verified workspace. Never hot-swap unrelated data."""
        from .existing import inspect_workspace, reserved_database

        try:
            with self._exclusive() if confirmation else self.lease():
                with inspect_workspace(self, source, target) as (store, destination, summary, _, manifest):
                    if confirmation is None:
                        return summary
                    if confirmation != summary["confirmation"]:
                        raise WorkspaceError(409, "storage_root_changed", "工作区或确认内容已变化，请重新检查。")
                    with reserved_database(self._store.db_path) as conn:
                        if target is None:
                            self._schedule_switch(destination)
                        else:
                            self._perform_migrate(destination, conn, source=(store, manifest))
                    return self.settings()
        except (OSError, ValueError, RuntimeError, sqlite3.Error):
            raise WorkspaceError(500, "switch_failed", "操作失败，请检查目录权限和空间。仍使用原工作区。") from None

    def _schedule_switch(self, destination: Path) -> None:
        from .existing import identity

        self._write_json(self._pending_file, {
            "path": str(destination), "from": str(self._store.root),
            "identity": identity(destination / "workspace.sqlite3"),
        })
        self._pending_path = destination

    def cancel_switch(self, expected: str) -> dict:
        with self._exclusive(cancel=True):
            if not self._pending_path or str(self._pending_path) != expected:
                raise WorkspaceError(409, "storage_root_changed", "待切换目录已改变，请重新读取。")
            try:
                self._pending_file.unlink()
            except OSError:
                raise WorkspaceError(500, "cancel_failed", "撤销失败，请检查配置目录权限。") from None
            self._pending_path = None
            return self.settings()

    def _resume_switch(self) -> bool:
        from .existing import identity, inspect_workspace

        # Only change the durable location after revalidation. An interrupted
        # activation can leave a stale request but cannot select an empty database.
        try:
            request = json.loads(self._pending_file.read_text("utf-8"))
            if not isinstance(request, dict) or request.get("from") != str(self._store.root):
                raise ValueError()
            raw_target = request.get("path")
            if isinstance(raw_target, str) and raw_target.strip():
                self._enforce_test_isolation_guard(_resolve_path(Path(raw_target)))
            with inspect_workspace(self, raw_target, None) as (store, path, _, lock, _):
                self._enforce_test_isolation_guard(path)
                if str(path) != raw_target or identity(store.db_path) != request.get("identity"):
                    raise ValueError()
                for directory in (store.previews, store.staging):
                    directory.mkdir(exist_ok=True)
                self._write_location_atomically(path)
                self._store = store
                if self._root_lock:
                    self._root_lock.release()
                    self._root_lock = lock
            return True
        except _TestIsolationError:
            raise
        except (WorkspaceError, OSError, ValueError, RuntimeError, sqlite3.Error):
            self._switch_error = "上次切换未完成，仍使用原工作区。请检查目标是否完整、可写且未被占用。"
            return False
        finally:
            try:
                self._pending_file.unlink(missing_ok=True)
            except OSError:
                self._switch_error = "请检查配置目录权限，重启前确认待切换记录。"

    def preview_target(
        self, target: Path | str, *, use_subdirectory: bool | None = None
    ) -> dict[str, str | bool]:
        """Validate a migration target without creating directories or holding the migration lock."""
        with self.lease() as store:
            requested = _parse_target_path(target)
            if use_subdirectory is True:
                if requested.exists() or requested.is_symlink():
                    if not requested.is_dir():
                        raise WorkspaceError(422, "invalid_path", "目标路径已存在且不是目录。")
                    try:
                        next(requested.iterdir(), None)
                    except PermissionError as exc:
                        raise WorkspaceError(
                            403,
                            "permission_denied",
                            "没有权限访问目标目录，请更换目录或检查权限。",
                        ) from exc
                    except OSError as exc:
                        raise WorkspaceError(422, "invalid_path", "无法读取目标目录。") from exc
                    if requested != store.root and (requested / "workspace.sqlite3").exists():
                        raise WorkspaceError(
                            409,
                            "target_not_empty",
                            "所选目录已包含既有工作区数据，不能直接覆盖或嵌套迁移。请另选空目录或编辑目标路径。",
                        )
                final_target = _resolve_path(requested / DEFAULT_SUBDIRECTORY_NAME)
                resolved_use_subdir = True
                reason = "explicit_subdirectory"
            elif use_subdirectory is False:
                final_target = requested
                resolved_use_subdir = False
                reason = "direct_empty" if requested.exists() else "direct_new"
            else:
                if requested == store.root:
                    raise WorkspaceError(409, "same_path", "目标目录与当前工作区目录相同。")
                if requested.parent == requested:
                    final_target = _resolve_path(requested / DEFAULT_SUBDIRECTORY_NAME)
                    resolved_use_subdir = True
                    reason = "drive_root"
                elif requested.exists() or requested.is_symlink():
                    if not requested.is_dir():
                        raise WorkspaceError(422, "invalid_path", "目标路径已存在且不是目录。")
                    try:
                        has_entries = next(requested.iterdir(), None) is not None
                    except PermissionError as exc:
                        raise WorkspaceError(
                            403,
                            "permission_denied",
                            "没有权限访问目标目录，请更换目录或检查权限。",
                        ) from exc
                    except OSError as exc:
                        raise WorkspaceError(422, "invalid_path", "无法读取目标目录。") from exc
                    if not has_entries:
                        final_target = requested
                        resolved_use_subdir = False
                        reason = "direct_empty"
                    else:
                        if (requested / "workspace.sqlite3").exists():
                            raise WorkspaceError(
                                409,
                                "target_not_empty",
                                "所选目录已包含既有工作区数据，不能直接覆盖或嵌套迁移。请另选空目录或编辑目标路径。",
                            )
                        final_target = _resolve_path(requested / DEFAULT_SUBDIRECTORY_NAME)
                        resolved_use_subdir = True
                        reason = "parent_non_empty"
                else:
                    final_target = requested
                    resolved_use_subdir = False
                    reason = "direct_new"

            target_resolved, space_anchor = self._validate_target(
                final_target,
                current_root=store.root,
                is_subdirectory=resolved_use_subdir,
            )
            self._check_free_space(space_anchor, store=store)
            return {
                "path": str(target_resolved),
                "use_subdirectory": resolved_use_subdir,
                "current_path": str(store.root),
                "requested_path": str(requested),
                "reason": reason,
            }

    def _validate_target(
        self,
        target: Path,
        *,
        current_root: Path | None = None,
        is_subdirectory: bool = False,
    ) -> tuple[Path, Path]:
        resolved = _parse_target_path(target)
        if resolved.parent == resolved:
            raise WorkspaceError(422, "invalid_path", "不能将磁盘根目录作为工作区目录。")

        self._validate_workspace_root(resolved)

        current = current_root if current_root is not None else self._store.root
        if resolved == current:
            raise WorkspaceError(409, "same_path", "目标目录与当前工作区目录相同。")
        if _overlaps(resolved, current):
            raise WorkspaceError(
                422, "overlapping_path", "目标目录不能与当前工作区目录相互包含。"
            )

        if any((parent / "workspace.sqlite3").exists() for parent in resolved.parents):
            raise WorkspaceError(422, "overlapping_path", "目标不能位于其他工作区内。")
        if resolved.exists() or resolved.is_symlink():
            if not resolved.is_dir():
                message = (
                    f"所选目录下的 {DEFAULT_SUBDIRECTORY_NAME} 已存在且不是目录，请编辑目标路径或更换目录名称。"
                    if is_subdirectory
                    else "目标路径已存在且不是目录。"
                )
                raise WorkspaceError(422, "invalid_path", message)
            try:
                has_entries = next(resolved.iterdir(), None) is not None
            except PermissionError as exc:
                raise WorkspaceError(
                    403, "permission_denied", "没有权限访问目标目录，请更换目录或检查权限。"
                ) from exc
            except OSError as exc:
                raise WorkspaceError(422, "invalid_path", "无法读取目标目录。") from exc
            if has_entries:
                message = (
                    f"所选目录下的 {DEFAULT_SUBDIRECTORY_NAME} 子目录已有内容，不会覆盖原有文件。请编辑目标路径、新建目录或改用其他名称。"
                    if is_subdirectory
                    else "目标目录非空，请选择空目录或新建目录。"
                )
                raise WorkspaceError(409, "target_not_empty", message)
            _check_directory_access(resolved)
            return resolved, resolved

        ancestor = resolved.parent
        while ancestor != ancestor.parent and not ancestor.exists():
            ancestor = ancestor.parent
        if not ancestor.exists():
            raise WorkspaceError(422, "invalid_path", "目标路径所在磁盘或父目录不存在。")
        if not ancestor.is_dir():
            raise WorkspaceError(422, "invalid_path", "目标路径的上级路径不是目录。")
        _check_directory_access(ancestor)
        return resolved, ancestor

    def _required_migration_bytes(self, store: WorkspaceStore | None = None) -> int:
        active = store if store is not None else self._store
        total = 0
        for db_candidate in (
            active.db_path,
            Path(f"{active.db_path}-wal"),
        ):
            try:
                total += db_candidate.stat().st_size
            except FileNotFoundError:
                continue
        for directory in (active.root / name for name in DATA_FOLDERS):
            if directory.exists():
                for item in directory.rglob("*"):
                    try:
                        if item.is_file() and not item.is_symlink():
                            total += item.stat().st_size
                    except FileNotFoundError:
                        continue
        return total

    def _check_free_space(
        self, space_anchor: Path, *, store: WorkspaceStore | None = None
    ) -> None:
        required = self._required_migration_bytes(store)
        try:
            usable_free = shutil.disk_usage(space_anchor).free
        except PermissionError as exc:
            raise WorkspaceError(
                403, "permission_denied", "没有权限检查目标目录磁盘空间，请更换目录或检查权限。"
            ) from exc
        except OSError as exc:
            raise WorkspaceError(422, "invalid_path", "无法检查目标路径可用磁盘空间。") from exc
        if usable_free < required + MIGRATION_SAFETY_MARGIN_BYTES:
            raise WorkspaceError(
                409, "insufficient_space", "目标磁盘可用空间不足，无法完成迁移。"
            )

    def _backup_and_verify_sqlite(self, src_db: Path, dst_db: Path) -> None:
        src_conn = sqlite3.connect(src_db.as_uri() + "?mode=ro", uri=True, timeout=30.0)
        dst_conn = sqlite3.connect(dst_db, timeout=30.0, check_same_thread=False)
        try:
            src_conn.backup(dst_conn)
        finally:
            dst_conn.close()
            src_conn.close()

        verify_src = sqlite3.connect(src_db.as_uri() + "?mode=ro", uri=True, timeout=30.0)
        verify_dst = sqlite3.connect(dst_db, timeout=30.0, check_same_thread=False)
        try:
            verify_dst.execute("PRAGMA foreign_keys = ON")
            integrity = verify_dst.execute("PRAGMA integrity_check").fetchone()
            if integrity is None or integrity[0] != "ok":
                raise WorkspaceError(
                    500, "migration_failed", "迁移后的数据库完整性校验失败。"
                )
            fk_violations = verify_dst.execute("PRAGMA foreign_key_check").fetchall()
            if fk_violations:
                raise WorkspaceError(
                    500, "migration_failed", "迁移后的数据库外键完整性校验失败。"
                )
            from .existing import expected_columns
            version = verify_src.execute("PRAGMA user_version").fetchone()[0]
            tables = _VERIFIED_TABLES if version == MIGRATIONS[-1][0] else ("schema_migrations", *expected_columns(version))
            for table in tables:
                src_count = verify_src.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                dst_count = verify_dst.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                if src_count != dst_count:
                    raise WorkspaceError(
                        500,
                        "migration_failed",
                        f"迁移后的表 {table} 记录数不一致。",
                    )
        finally:
            verify_dst.close()
            verify_src.close()

    def _copy_originals(self, src_originals: Path, dst_originals: Path) -> list[Path]:
        return self._copy_filtered_directory(src_originals, dst_originals)

    def _copy_filtered_directory(
        self,
        src_originals: Path,
        dst_originals: Path,
        *,
        skip_files: set[Path] | None = None,
    ) -> list[Path]:
        created_files: list[Path] = []
        if src_originals.resolve() != src_originals:
            raise WorkspaceError(403, "storage_redirected", "工作区目录已重定向，无法安全迁移。")
        if not src_originals.exists():
            return created_files
        skipped = {p.resolve(strict=False) for p in (skip_files or ())}
        for src_file in sorted(src_originals.rglob("*")):
            if src_file.resolve() != src_file:
                raise WorkspaceError(403, "storage_redirected", "工作区包含重定向的文件或目录，无法安全迁移。")
            if src_file.is_dir():
                rel_dir = src_file.relative_to(src_originals)
                (dst_originals / rel_dir).mkdir(parents=True, exist_ok=True)
                continue
            if not src_file.is_file():
                continue
            if skipped and src_file.resolve(strict=False) in skipped:
                continue
            rel = src_file.relative_to(src_originals)
            dst_file = dst_originals / rel
            dst_file.parent.mkdir(parents=True, exist_ok=True)

            src_digest = hashlib.sha256()
            src_size = 0
            with src_file.open("rb") as reader, dst_file.open("wb") as writer:
                while chunk := reader.read(COPY_CHUNK_BYTES):
                    src_digest.update(chunk)
                    writer.write(chunk)
                    src_size += len(chunk)
                writer.flush()
                os.fsync(writer.fileno())
            created_files.append(dst_file)

            dst_sha, dst_size = _sha256_file(dst_file)
            if dst_size != src_size or dst_sha != src_digest.hexdigest():
                raise WorkspaceError(
                    500, "migration_failed", "原件校验失败，未切换目录。"
                )
        return created_files

    def _write_location_atomically(self, target: Path) -> None:
        self._write_json(self.location_file, {
            "path": str(target), "previous_path": str(self._store.root), "updated_at": utc_now(),
        })
        self._previous_path = self._store.root

    def _write_json(self, destination: Path, data: dict) -> None:
        self.config_root.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(
            data,
            ensure_ascii=False,
            indent=2,
        ).encode("utf-8")
        tmp_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                dir=self.config_root,
                prefix="workspace-location-",
                suffix=".tmp",
                delete=False,
            ) as handle:
                tmp_path = Path(handle.name)
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            tmp_path.replace(destination)
            tmp_path = None
        finally:
            if tmp_path is not None:
                tmp_path.unlink(missing_ok=True)

    def _ensure_missing_parents(
        self, parent: Path, created_dirs: list[Path]
    ) -> None:
        missing_chain: list[Path] = []
        cursor = parent
        while not cursor.exists() and cursor != cursor.parent:
            missing_chain.append(cursor)
            cursor = cursor.parent
        for directory in reversed(missing_chain):
            try:
                directory.mkdir(exist_ok=False)
            except FileExistsError:
                if not directory.is_dir():
                    raise WorkspaceError(
                        422, "invalid_path", "目标路径的上级路径不是目录。"
                    )
            else:
                created_dirs.append(directory)

    def _publish_file_exclusively(
        self, src_file: Path, dst_file: Path, created_files: list[Path]
    ) -> None:
        try:
            os.link(src_file, dst_file)
        except FileExistsError as exc:
            raise WorkspaceError(
                409,
                "target_not_empty",
                "目标目录在迁移过程中出现外部文件，已中止并保留原目录。",
            ) from exc
        except OSError:
            try:
                with dst_file.open("xb") as writer:
                    created_files.append(dst_file)
                    with src_file.open("rb") as reader:
                        while chunk := reader.read(COPY_CHUNK_BYTES):
                            writer.write(chunk)
                    writer.flush()
                    os.fsync(writer.fileno())
                return
            except FileExistsError as exc:
                raise WorkspaceError(
                    409,
                    "target_not_empty",
                    "目标目录在迁移过程中出现外部文件，已中止并保留原目录。",
                ) from exc
        else:
            created_files.append(dst_file)

    def _publish_staged_workspace(
        self,
        staging_root: Path,
        target_resolved: Path,
        created_dirs: list[Path],
        created_files: list[Path],
    ) -> None:
        if not target_resolved.is_dir() or next(target_resolved.iterdir(), None) is not None:
            raise WorkspaceError(
                409, "target_not_empty", "目标目录非空，请选择空目录或新建目录。"
            )

        directories = ["originals", "previews", "staging"]
        directories.extend(name for name in DATA_FOLDERS[1:] if (staging_root / name).is_dir())
        for name in directories:
            sub = target_resolved / name
            try:
                sub.mkdir(exist_ok=False)
            except FileExistsError as exc:
                raise WorkspaceError(
                    409,
                    "target_not_empty",
                    "目标目录在迁移过程中出现外部目录，已中止并保留原目录。",
                ) from exc
            created_dirs.append(sub)

        for name in DATA_FOLDERS:
            if name not in directories:
                continue
            staged_originals = staging_root / name
            target_originals = target_resolved / name
            known_subdirs: set[Path] = {target_originals}
            for item in sorted(staged_originals.rglob("*")):
                rel = item.relative_to(staged_originals)
                dst_item = target_originals / rel
                if item.is_dir():
                    try:
                        dst_item.mkdir(exist_ok=False)
                    except FileExistsError as exc:
                        raise WorkspaceError(
                            409,
                            "target_not_empty",
                            "目标目录在迁移过程中出现外部目录，已中止并保留原目录。",
                        ) from exc
                    created_dirs.append(dst_item)
                    known_subdirs.add(dst_item)
                elif item.is_file():
                    if dst_item.parent not in known_subdirs:
                        try:
                            dst_item.parent.mkdir(exist_ok=False)
                        except FileExistsError as exc:
                            raise WorkspaceError(
                                409,
                                "target_not_empty",
                                "目标目录在迁移过程中出现外部目录，已中止并保留原目录。",
                            ) from exc
                        created_dirs.append(dst_item.parent)
                        known_subdirs.add(dst_item.parent)
                    self._publish_file_exclusively(item, dst_item, created_files)

        # Publish the database last. Incomplete copies cannot be opened as workspaces.
        self._publish_file_exclusively(
            staging_root / "workspace.sqlite3",
            target_resolved / "workspace.sqlite3",
            created_files,
        )

    def _cleanup_created_artifacts(
        self, created_files: list[Path], created_dirs: list[Path]
    ) -> None:
        for file_path in reversed(created_files):
            try:
                file_path.unlink(missing_ok=True)
            except OSError:
                pass
        for directory in reversed(created_dirs):
            try:
                directory.rmdir()
            except OSError:
                pass

    def _perform_migrate(
        self, target: Path, current_db: sqlite3.Connection, *,
        expected_current_path: Path | None = None, source: tuple[WorkspaceStore, str] | None = None,
    ) -> WorkspaceStore:
        from .existing import instance_lock, reserved_database, validate_originals, validate_schema

        if source is None:
            origin = self._store
        else:
            # Keep the manifest captured under the same reservation as the backup.
            origin, manifest = source
        if expected_current_path is not None:
            expected_resolved = _parse_target_path(expected_current_path)
            if expected_resolved != self._store.root:
                raise WorkspaceError(
                    409,
                    "storage_root_changed",
                    "当前工作区目录已发生变化，请刷新状态并重新确认后再迁移。",
                )
        target_resolved, space_anchor = self._validate_target(target)
        if source and _overlaps(target_resolved, origin.root):
            raise WorkspaceError(422, "overlapping_path", "副本与来源不能相互包含。")
        self._check_free_space(space_anchor, store=origin)
        # A missing parent must not be created by FileLock before staging succeeds.
        target_lock = instance_lock(target_resolved) if target_resolved.parent.exists() else None

        staging_parent = space_anchor.parent if space_anchor == target_resolved else space_anchor
        staging_root: Path | None = None
        created_dirs: list[Path] = []
        created_files: list[Path] = []

        try:
            if source is None:
                version = validate_schema(current_db, allow_upgrade=False, full=False)
                manifest = validate_originals(current_db, origin, version)
            staging_root = Path(
                tempfile.mkdtemp(dir=staging_parent, prefix=".examnotebook-migrate-")
            )
            staged_db = staging_root / "workspace.sqlite3"
            self._backup_and_verify_sqlite(origin.db_path, staged_db)
            from .forge.audio_service import find_unreferenced_audio_files

            unreferenced_audio: set[Path] = set()
            with closing(sqlite3.connect(staged_db.as_uri() + "?mode=ro", uri=True)) as snap_conn:
                snap_version = int(snap_conn.execute("PRAGMA user_version").fetchone()[0])
                unreferenced_audio = set(
                    find_unreferenced_audio_files(snap_conn, origin.root, snap_version)
                )
            (staging_root / "previews").mkdir()
            (staging_root / "staging").mkdir()
            for name in DATA_FOLDERS:
                directory = origin.root / name
                if name == "originals" or directory.exists() or directory.is_symlink():
                    (staging_root / name).mkdir()
                    if name == "forge_audio" and unreferenced_audio:
                        self._copy_filtered_directory(
                            directory,
                            staging_root / name,
                            skip_files=unreferenced_audio,
                        )
                    else:
                        self._copy_originals(directory, staging_root / name)

            staged_store = WorkspaceStore(
                staging_root, max_upload_bytes=self._max_upload_bytes
            )
            staged_store.initialize(create=False)
            # Ensure WAL frames are folded into the single database file before publishing.
            conn = sqlite3.connect(staged_db, timeout=30.0, check_same_thread=False)
            try:
                if source:
                    validate_schema(conn, allow_upgrade=False)
                if conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]:
                    raise WorkspaceError(409, "workspace_busy", "副本数据库仍在使用，请重试。")
            finally:
                conn.close()
            for sidecar_suffix in ("-wal", "-shm"):
                Path(f"{staged_db}{sidecar_suffix}").unlink(missing_ok=True)

            if target_resolved.resolve() != target_resolved:
                raise WorkspaceError(409, "storage_redirected", "目标路径已改变，请重新检查。")
            if target_lock is None:
                self._ensure_missing_parents(target_resolved.parent, created_dirs)
                target_lock = instance_lock(target_resolved)
                self._validate_target(target_resolved)
            self._ensure_missing_parents(target_resolved, created_dirs)
            self._publish_staged_workspace(
                staging_root, target_resolved, created_dirs, created_files
            )

            new_store = WorkspaceStore(
                target_resolved, max_upload_bytes=self._max_upload_bytes
            )
            # Publication may omit or change a file even after staging verified it.
            # Reopen the actual destination before committing either location file.
            with reserved_database(new_store.db_path) as conn:
                version = validate_schema(conn, allow_upgrade=False, full=False)
                published = validate_originals(conn, new_store, version)
                if published != manifest:
                    raise WorkspaceError(422, "damaged_original", "目标原件清单与源库不符，未切换目录。")
            if source:
                self._schedule_switch(target_resolved)
            else:
                self._write_location_atomically(target_resolved)
                self._store = new_store
                if self._root_lock:
                    self._root_lock.release()
                    self._root_lock, target_lock = target_lock, None
            return new_store
        except WorkspaceError:
            self._cleanup_created_artifacts(created_files, created_dirs)
            raise
        except PermissionError as exc:
            self._cleanup_created_artifacts(created_files, created_dirs)
            raise WorkspaceError(
                403, "permission_denied", "目标目录没有写入权限，原目录保持不变。"
            ) from exc
        except (OSError, sqlite3.Error) as exc:
            self._cleanup_created_artifacts(created_files, created_dirs)
            raise WorkspaceError(
                500, "migration_failed", "存储目录迁移失败，仍使用原目录。"
            ) from exc
        finally:
            if target_lock:
                target_lock.release()
            if staging_root is not None:
                shutil.rmtree(staging_root, ignore_errors=True)
