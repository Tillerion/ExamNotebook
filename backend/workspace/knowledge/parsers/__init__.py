"""Pluggable document parser registry, settings, and cross-platform adapters."""

from __future__ import annotations

from .base import (
    PARSER_RETRIEVAL_SETTINGS_KEY,
    DocumentParser,
    ParserAvailability,
    ParserRetrievalSettings,
    ParserRetrievalSettingsResponse,
    ParserRetrievalSettingsUpdate,
    load_parser_retrieval_settings,
    save_parser_retrieval_settings,
)
from .registry import (
    list_parser_availabilities,
    parse_source_with_plugins,
)
from .routes import router

__all__ = [
    "DocumentParser",
    "PARSER_RETRIEVAL_SETTINGS_KEY",
    "ParserAvailability",
    "ParserRetrievalSettings",
    "ParserRetrievalSettingsResponse",
    "ParserRetrievalSettingsUpdate",
    "list_parser_availabilities",
    "load_parser_retrieval_settings",
    "parse_source_with_plugins",
    "router",
    "save_parser_retrieval_settings",
]
