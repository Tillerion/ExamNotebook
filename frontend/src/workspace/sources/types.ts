export type SourceKind =
  | "pdf"
  | "markdown"
  | "text"
  | "image"
  | "document"
  | "presentation"
  | "spreadsheet"

export type IndexStatus =
  | "not_indexed"
  | "indexing"
  | "ready"
  | "no_text"
  | "unsupported"
  | "failed"

export type SourceIndexDisplayStatus = IndexStatus

export type SlideObjectKind = "text" | "table" | "chart" | "image"
export type DocxObjectKind = "paragraph" | "table" | "image" | "chart"

export type SourceLocator =
  | {
      kind: "parsed"
      parser_id: "mineru" | "builtin"
      page?: number | null
    }
  | {
      kind: "pdf"
      page: number
    }
  | {
      kind: "text"
      line_start: number
      line_end: number
    }
  | {
      kind: "slide"
      slide: number
      object_kind: SlideObjectKind
      object_label?: string | null
      asset_id?: string | null
    }
  | {
      kind: "docx"
      block_index: number
      object_kind: DocxObjectKind
      object_label?: string | null
      asset_id?: string | null
    }
  | {
      kind: "image"
      label?: string | null
      parser_id?: string | null
    }
  | {
      kind: "spreadsheet"
      sheet: string
      sheet_index?: number
      row_start: number
      row_end: number
      col_start?: number
      col_end?: number
    }

export interface CitationNavigationTarget {
  sourceId: string
  sourceVersion: number
  locator: SourceLocator
  navigationId: number
  filename: string
  excerpt: string
  citationId: string
  matchTerms?: readonly string[]
}

export interface CitationUnavailableDetail {
  sourceId: string
  sourceVersion: number
  locator: SourceLocator
  reason: string
}

export interface SourceFolder {
  id: string
  notebook_id: string
  name: string
  system_kind: "notes" | "supplementary" | null
  sort_order: number
  created_at: string
  updated_at: string
}

export interface SourceItem {
  id: string
  notebook_id: string
  filename: string
  mime: string
  size: number
  sha256: string
  created_at: string
  version: number
  index_status: IndexStatus | string
  index_parser?: string | null
  index_fallback?: boolean | null
  index_image_method?: string | null
  index_pdf_progress?: { processed_pages: number; total_pages: number } | null
  kind: SourceKind
  forge_provenance?: {
    schema_version: number
    kind: string
    asset_id?: string
    revision?: number
    source_ids?: string[]
    card_ids?: string[]
    scope?: string
  }
  obsidian_link?: {
    vault_id: string
    vault_name: string
    rel_path: string
    obsidian_uri: string
  }
  folder_id?: string | null
  note_id?: string | null
}

export interface SourcePropertiesResponse {
  id: string
  notebook_id: string
  notebook_title: string
  filename: string
  extension: string
  kind: SourceKind
  mime: string
  size: number
  sha256: string
  version: number
  folder_id: string | null
  folder_name: string | null
  note_id: string | null
  created_at: string
  modified_at: string | null
  indexed_at: string | null
  storage_relative_path: string
  file_exists: boolean
  index_status: IndexStatus | string
  index_version: number | null
  index_parser: string | null
  index_fallback: boolean
  index_fallback_reason: string | null
  index_image_method: string | null
  index_pdf_progress: { processed_pages: number; total_pages: number } | null
  chunk_count: number
  total_chars: number
  direct_read_eligible: boolean
  direct_read_max_chars: number
  coverage_label: string | null
  embedding_count: number
  embedding_model: string | null
  embedding_dim: number | null
  outline_node_count: number
  evidence_asset_count: number
}

export interface SheetInfo {
  name: string
}

export interface SheetsResponse {
  sheets: SheetInfo[]
}

export type CellValue = string | number | boolean | null

export interface CellsResponse {
  rows: CellValue[][]
  has_more_rows: boolean
  has_more_columns: boolean
}

export interface SourcesPanelProps {
  notebookId: string
  selectedId: string | null
  refreshVersion?: number
  onSelect: (id: string) => void
  onDoubleClick?: (id: string) => void
  confirmSourceDeletion?: (ids: string[]) => boolean
  onSourceDeleted?: (id: string) => void
  onNotes?: () => void
  organizing?: boolean
  onOpenNote?: (noteId: string) => void
  onOpenObsidianMount?: () => void
}

export interface SourceReaderProps {
  notebookId: string
  sourceId: string | null
  citationNavigation?: CitationNavigationTarget | null
  onDirtyChange?: (dirty: boolean) => void
  onCitationUnavailable?: (detail: CitationUnavailableDetail) => void
}
