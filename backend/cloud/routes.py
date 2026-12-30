"""Reviewed route and verb allowlists. New FastAPI routes are denied by default."""

import re


def _compile(table):
    result = []
    for line in table.strip().splitlines():
        methods, path = line.split()
        pattern = (
            re.escape("/api/v1" + path)
            .replace(
                ":skill_id",
                r"(?!.*\.\.)(?!\.+(?:/|$))[A-Za-z0-9_.:-]+(?:/(?!\.+(?:/|$))[A-Za-z0-9_.:-]+)*",
            )
            .replace(":id", "[A-Za-z0-9_-]+")
            .replace(":kind", "[a-z_-]+")
        )
        result.append((methods.split(","), re.compile(pattern)))
    return result


COMMON_ROUTES = _compile("""
POST /conversations/cleanup-empty
GET /health
GET /notebooks/:id/conversations/:id/messages/:id/question-images/:id
GET,HEAD /notebooks/:id/sources/:id/assets/:id
PUT /notebooks/:id/sources/:id/annotations/:id
PUT /knowledge/parsers/settings
GET /knowledge/provider
GET,POST /notebooks
GET,PATCH /notebooks/:id
POST /notebooks/:id/chat-attachments
DELETE /notebooks/:id/chat-attachments/:id
GET /notebooks/:id/chat-attachments/:id/content
POST /notebooks/:id/chat-attachments/:id/save-to-sources
GET,PUT /notebooks/:id/composer-defaults
GET,POST /notebooks/:id/conversations
DELETE,PATCH /notebooks/:id/conversations/:id
POST /notebooks/:id/conversations/:id/branch
POST /notebooks/:id/conversations/:id/compact
GET /notebooks/:id/conversations/:id/context
POST /notebooks/:id/conversations/:id/export-markdown
GET /notebooks/:id/conversations/:id/messages
PATCH /notebooks/:id/conversations/:id/messages/:id/active-version
POST /notebooks/:id/conversations/:id/messages/:id/regenerate
PATCH /notebooks/:id/conversations/:id/messages/:id/ui-state
GET /notebooks/:id/conversations/:id/pending-attachments
POST /notebooks/:id/conversations/:id/set-primary
POST /notebooks/:id/conversations/:id/turns
POST /notebooks/:id/conversations/:id/turns/:id/cancel
DELETE,GET,PUT /notebooks/:id/learning-settings
PUT /notebooks/:id/learning-settings/sharing
DELETE,GET /notebooks/:id/memories
DELETE /notebooks/:id/memories/:id
GET /notebooks/:id/note-assets/:id/content
GET,POST /notebooks/:id/notes
GET,PATCH /notebooks/:id/notes/:id
POST /notebooks/:id/notes/from-chat-turn
POST /notebooks/:id/notes/from-chat-turns
POST /notebooks/:id/overview/generate
GET,POST /notebooks/:id/source-folders
DELETE,PATCH /notebooks/:id/source-folders/:id
GET,POST /notebooks/:id/sources
DELETE,PATCH /notebooks/:id/sources/:id
DELETE,GET /notebooks/:id/sources/:id/annotations
GET /notebooks/:id/sources/:id/cells
PUT /notebooks/:id/sources/:id/content
GET /notebooks/:id/sources/:id/epub-chapters
GET,HEAD /notebooks/:id/sources/:id/file
POST /notebooks/:id/sources/:id/index
GET,HEAD /notebooks/:id/sources/:id/preview
GET,HEAD /notebooks/:id/sources/:id/preview.pdf
GET /notebooks/:id/sources/:id/properties
GET /notebooks/:id/sources/:id/sheets
POST /notebooks/:id/sources/move
GET,POST /providers
DELETE,PATCH /providers/:id
GET /providers/:id/models
POST /providers/:id/models/auto-select
POST /providers/:id/test
GET /providers/presets
GET,PUT /providers/slots
DELETE,PUT /providers/web-search/config
POST /providers/web-search/test
GET,PUT /settings/code-palette
GET,PUT /settings/learning
""")

PERSONAL_ROUTES = _compile("""
GET /system/check-update
GET /forge/models
GET /forge/tts/options
POST /forge/tts/preview
GET /knowledge/models
GET /notebooks/:id/concept-graph
POST /notebooks/:id/concept-graph/edges
DELETE /notebooks/:id/concept-graph/edges/:id
POST /notebooks/:id/concept-graph/enrich-nodes
POST /notebooks/:id/concept-graph/generate
POST /notebooks/:id/concept-graph/nodes
DELETE,PATCH /notebooks/:id/concept-graph/nodes/:id
GET /notebooks/:id/forge/analytics
GET,PATCH /notebooks/:id/forge/artifacts/:kind/:id/folders
PATCH /notebooks/:id/forge/artifacts/:kind/:id/title
GET,POST /notebooks/:id/forge/audio-overviews
DELETE,GET /notebooks/:id/forge/audio-overviews/:id
GET /notebooks/:id/forge/audio-overviews/:id/stream
POST /notebooks/:id/forge/audio-overviews/script
GET /notebooks/:id/forge/batch-scope-suggestions
GET,POST /notebooks/:id/forge/batches
GET /notebooks/:id/forge/batches/:id
POST /notebooks/:id/forge/batches/:id/cancel
POST /notebooks/:id/forge/batches/:id/retry
GET,POST /notebooks/:id/forge/bookmarks
DELETE /notebooks/:id/forge/bookmarks/:id
GET /notebooks/:id/forge/books
DELETE,GET /notebooks/:id/forge/books/:id
POST /notebooks/:id/forge/books/:id/blocks/:id/save-flashcard
POST /notebooks/:id/forge/books/:id/blocks/:id/save-mistake
POST /notebooks/:id/forge/books/:id/chapters/:id/ask
DELETE,PATCH /notebooks/:id/forge/books/:id/chapters/:id/blocks/:id
POST /notebooks/:id/forge/books/:id/chapters/:id/blocks/:id/rewrite
POST /notebooks/:id/forge/books/:id/chapters/:id/blocks/:id/widgets/:id/generate
POST /notebooks/:id/forge/books/:id/chapters/:id/compile
POST /notebooks/:id/forge/books/:id/chapters/:id/looseleaf
POST /notebooks/:id/forge/books/:id/chapters/:id/preview
POST /notebooks/:id/forge/books/:id/chapters/:id/style-version
POST /notebooks/:id/forge/books/:id/compile-all
PATCH /notebooks/:id/forge/books/:id/config
POST /notebooks/:id/forge/books/:id/confirm
GET /notebooks/:id/forge/books/:id/export
PATCH /notebooks/:id/forge/books/:id/outline
POST /notebooks/:id/forge/books/:id/outline/suggest-chapters
PATCH /notebooks/:id/forge/books/:id/reader-state
POST /notebooks/:id/forge/books/outline
GET /notebooks/:id/forge/exam-references
POST /notebooks/:id/forge/evidence-coverage
GET,POST /notebooks/:id/forge/exams
DELETE,GET /notebooks/:id/forge/exams/:id
GET /notebooks/:id/forge/exams/:id/pdf
GET /notebooks/:id/forge/exams/:id/preview-stream
GET /notebooks/:id/forge/exams/:id/questions
POST /notebooks/:id/forge/exams/:id/refine
GET /notebooks/:id/forge/exams/:id/student-content
POST /notebooks/:id/forge/exams/blueprint
GET /notebooks/:id/forge/feed
GET,POST /notebooks/:id/forge/flashcards
DELETE,PATCH /notebooks/:id/forge/flashcards/:id
POST /notebooks/:id/forge/flashcards/:id/review
POST /notebooks/:id/forge/flashcards/generate
POST /notebooks/:id/forge/flashcards/plan
GET,POST /notebooks/:id/forge/folders/:kind
DELETE,PATCH /notebooks/:id/forge/folders/:kind/:id
GET,POST /notebooks/:id/forge/html-artifacts
DELETE,GET /notebooks/:id/forge/html-artifacts/:id
GET /notebooks/:id/forge/html-artifacts/:id/export
GET /notebooks/:id/forge/html-artifacts/:id/preview
POST /notebooks/:id/forge/html-artifacts/:id/refine
POST /notebooks/:id/forge/html-artifacts/:id/restore
POST /notebooks/:id/forge/html-artifacts/:id/verify
GET,POST /notebooks/:id/forge/jobs
DELETE /notebooks/:id/forge/jobs/:id
POST /notebooks/:id/forge/jobs/:id/cancel
POST /notebooks/:id/forge/jobs/:id/retry
GET /notebooks/:id/forge/library
GET,POST /notebooks/:id/forge/mindmaps
DELETE /notebooks/:id/forge/mindmaps/:id
POST /notebooks/:id/forge/mindmaps/:id/refine
GET /notebooks/:id/forge/mistakes
PATCH /notebooks/:id/forge/mistakes/:id
GET /notebooks/:id/forge/mistakes/:id/images/:id
POST /notebooks/:id/forge/mistakes/:id/remove
POST /notebooks/:id/forge/mistakes/:id/restore
POST /notebooks/:id/forge/mistakes/browse
POST /notebooks/:id/forge/mistakes/extract-from-turn
POST /notebooks/:id/forge/mistakes/import-exam
POST /notebooks/:id/forge/mistakes/move
POST /notebooks/:id/forge/mistakes/save-from-chat
GET /notebooks/:id/forge/mistakes/tag-history
GET,POST /notebooks/:id/forge/presentations
DELETE,GET /notebooks/:id/forge/presentations/:id
POST /notebooks/:id/forge/presentations/:id/convert
GET /notebooks/:id/forge/presentations/:id/export
PATCH /notebooks/:id/forge/presentations/:id/outline
POST /notebooks/:id/forge/presentations/:id/refine
POST /notebooks/:id/forge/presentations/:id/slides/:id/visual/generate
PATCH /notebooks/:id/forge/presentations/:id/theme
POST /notebooks/:id/forge/presentations/outline
GET,POST /notebooks/:id/forge/quizzes
DELETE /notebooks/:id/forge/quizzes/:id
POST /notebooks/:id/forge/quizzes/:id/answer
POST /notebooks/:id/forge/quizzes/:id/collect
POST /notebooks/:id/forge/quizzes/:id/reference
POST /notebooks/:id/forge/quizzes/:id/submit
POST /notebooks/:id/forge/quizzes/blueprint
GET,POST /notebooks/:id/forge/reports
DELETE /notebooks/:id/forge/reports/:id
GET /notebooks/:id/forge/reports/:id/export
POST /notebooks/:id/forge/reports/:id/refine
POST /notebooks/:id/forge/sources
GET /notebooks/:id/forge/summary
GET /notebooks/:id/learning-profile
POST /notebooks/:id/learning-profile/extract
POST /notebooks/:id/learning-profile/extract/preview
POST /notebooks/:id/learning-profile/facts
DELETE,PATCH /notebooks/:id/learning-profile/facts/:id
PUT /notebooks/:id/learning-profile/summary
GET,PUT /notebooks/:id/skills
GET,PUT /notebooks/:id/study-path
GET,PUT /settings/desktop-preferences
GET,PUT /settings/forge-tools
GET,PUT /settings/welcome
GET /knowledge/parsers
GET /providers/local-cli/agy_cli/usage
GET,POST /skills
PATCH,DELETE /skills/:skill_id
POST /skills/import-upload
POST /skills/import-url
""")

_PERSONAL_PROVIDER_MODELS = re.compile(r"/api/v1/providers/[A-Za-z0-9_-]+/models")


def permitted(method, path, personal):
    # Personal clients consume the host catalogue (read providers, refresh saved
    # provider models, switch capability slots) but cannot mutate credentials,
    # base_urls, web-search config, Codex OAuth, or local CLIs. Only strict tenants own BYOK.
    if personal and path.startswith("/api/v1/providers"):
        allow_personal_provider = (
            (method == "GET" and (
                path in {
                    "/api/v1/providers",
                    "/api/v1/providers/slots",
                    "/api/v1/providers/presets",
                    "/api/v1/providers/local-cli/agy_cli/usage",
                }
                or bool(_PERSONAL_PROVIDER_MODELS.fullmatch(path))
            ))
            or (method == "PUT" and path == "/api/v1/providers/slots")
        )
        if not allow_personal_provider:
            return False
    for methods, regex in COMMON_ROUTES + (PERSONAL_ROUTES if personal else []):
        if method in methods and regex.fullmatch(path):
            return True
    return False
