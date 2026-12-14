import { memo, useMemo } from "react"
import {
  SafeMarkdownContent,
  type MarkdownCitationRange,
} from "../../markdown/SafeMarkdownContent"
import { hasV4RichBlocks } from "./streamSegmenter"
import { V4MessageView } from "./V4MessageView"

export interface RichMarkdownDocumentProps {
  content: string
  className?: string
  citationRange?: MarkdownCitationRange
  allowLocalNoteImages?: boolean
  onOpenSourceLink?: (sourceId: string) => void
  documentKey?: string
}

/**
 * Unified read-only rich Markdown renderer shared by Notes preview and Markdown Source reader.
 * Renders full v4 rich blocks (`chart`/`echarts`/`vis-chart`, `mermaid`, `spec`, `widget`) when
 * present, while keeping zero overhead on plain Markdown documents.
 */
export const RichMarkdownDocument = memo(function RichMarkdownDocument({
  content,
  className,
  citationRange,
  allowLocalNoteImages = false,
  onOpenSourceLink,
  documentKey,
}: RichMarkdownDocumentProps) {
  const hasRich = useMemo(() => hasV4RichBlocks(content), [content])

  if (!hasRich) {
    return (
      <SafeMarkdownContent
        content={content}
        className={className}
        citationRange={citationRange}
        allowLocalNoteImages={allowLocalNoteImages}
        onOpenSourceLink={onOpenSourceLink}
      />
    )
  }

  return (
    <V4MessageView
      rawText={content}
      messageId={documentKey}
      className={className}
      citationRange={citationRange}
      allowLocalNoteImages={allowLocalNoteImages}
      onOpenSourceLink={onOpenSourceLink}
    />
  )
})
