import { useLayoutEffect, useRef, useState } from "react"
import {
  BLOCKED_MARKDOWN_ELEMENTS,
  type MarkdownCitationRange,
} from "../markdown/SafeMarkdownContent"
import { RichMarkdownDocument } from "../journal/v4/RichMarkdownDocument"

export { BLOCKED_MARKDOWN_ELEMENTS }

export function MarkdownViewer({
  content,
  citation,
  navigation,
  allowLocalNoteImages = false,
  onOpenSourceLink,
}: {
  content: string
  citation?: MarkdownCitationRange
  navigation?: number
  allowLocalNoteImages?: boolean
  onOpenSourceLink?: (sourceId: string) => void
}) {
  const root = useRef<HTMLDivElement>(null)
  const [hasTarget, setHasTarget] = useState(true)
  useLayoutEffect(() => {
    const target = citation && root.current?.querySelector('[data-markdown-citation="true"]')
    setHasTarget(!citation || Boolean(target))
    target && target.scrollIntoView({ block: "center", behavior: "instant" })
  }, [citation, content, navigation])
  return (
    <div ref={root} className="sn-reader-markdown-root">
      {citation && !hasTarget && <p className="sn-reader-state">引用位置没有可排版的正文，可切换到「原文行」。</p>}
      <RichMarkdownDocument
        content={content}
        className="sn-reader-markdown"
        citationRange={citation}
        allowLocalNoteImages={allowLocalNoteImages}
        onOpenSourceLink={onOpenSourceLink}
      />
    </div>
  )
}
