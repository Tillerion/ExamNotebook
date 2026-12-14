"""V2-7a Local Obsidian Vault integration (zero-plugin, single source of truth)."""

from __future__ import annotations

from .vault_fs import (
    ParsedObsidianNote,
    VaultFileInfo,
    build_obsidian_open_uri,
    list_vault_structure,
    normalize_rel_path,
    parse_obsidian_markdown,
    read_vault_markdown_tolerant,
    resolve_vault_path,
    scan_vault_for_mount,
    validate_vault_root,
    write_vault_bytes_atomic,
    write_vault_text_atomic,
)

__all__ = [
    "ParsedObsidianNote",
    "VaultFileInfo",
    "build_obsidian_open_uri",
    "list_vault_structure",
    "normalize_rel_path",
    "parse_obsidian_markdown",
    "read_vault_markdown_tolerant",
    "resolve_vault_path",
    "scan_vault_for_mount",
    "validate_vault_root",
    "write_vault_bytes_atomic",
    "write_vault_text_atomic",
]
