"""Pluggable retriever layer including PageIndex hierarchical outline-tree reader."""

from __future__ import annotations

from .pageindex import (
    PageIndexNode,
    PageIndexResult,
    build_outline_tree_nodes,
    format_pageindex_tree_for_prompt,
    retrieve_pageindex,
)

__all__ = [
    "PageIndexNode",
    "PageIndexResult",
    "build_outline_tree_nodes",
    "format_pageindex_tree_for_prompt",
    "retrieve_pageindex",
]
