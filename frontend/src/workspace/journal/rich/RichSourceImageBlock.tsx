import { useState } from "react"
import { formatCitationLocator } from "../api"
import type { CitationSnapshot } from "../types"
import type { SourceImageRichBlock } from "./types"

export interface RichSourceImageBlockProps {
  notebookId: string
  block: SourceImageRichBlock
  citation?: CitationSnapshot
  onOpenCitation?: (snapshot: CitationSnapshot) => void
  onFollowUp?: (summary: string) => void
}

export function RichSourceImageBlock({
  notebookId,
  block,
  citation,
  onOpenCitation,
  onFollowUp,
}: RichSourceImageBlockProps) {
  const [zoomed, setZoomed] = useState(false)
  const [failed, setFailed] = useState(false)

  const assetId =
    citation &&
    (citation.locator.kind === "slide" || citation.locator.kind === "docx") &&
    citation.locator.object_kind === "image"
      ? citation.locator.asset_id
      : null

  if (!citation || !assetId) {
    return (
      <section className="sn-learning-block sn-rich-degraded" data-rich-kind="source_image">
        <p className="sn-learning-caption">
          关联的课程原图（{block.citation_id}）当前不可用。
        </p>
      </section>
    )
  }

  const imageUrl = `/api/v1/notebooks/${encodeURIComponent(notebookId)}/sources/${encodeURIComponent(
    citation.source_id,
  )}/assets/${encodeURIComponent(assetId)}?version=${encodeURIComponent(String(citation.source_version))}`
  const locLabel = formatCitationLocator(citation.locator)

  return (
    <section
      className="sn-learning-block sn-rich-source-image"
      data-rich-kind="source_image"
      aria-label={block.title || `课程原图：${citation.filename}`}
    >
      <div className="sn-learning-head">
        <div className="sn-learning-title-row">
          <h4 className="sn-learning-title">
            {block.title || `${citation.filename} · 原图`}
          </h4>
          <span className="sn-learning-origin-tag is-course">资料原文</span>
        </div>
        <div className="sn-rich-head-tools">
          <button
            type="button"
            className="sn-rich-action-btn"
            onClick={() => onOpenCitation?.(citation)}
          >
            定位 {citation.citation_id}（{locLabel}）
          </button>
          {!failed && (
            <button
              type="button"
              className="sn-rich-action-btn"
              onClick={() => setZoomed(true)}
            >
              放大查看
            </button>
          )}
          {onFollowUp && (
            <button
              type="button"
              className="sn-rich-action-btn"
              onClick={() =>
                onFollowUp(`关于课程原图「${block.title || citation.filename}」(${citation.citation_id})：`)
              }
            >
              追问此图
            </button>
          )}
        </div>
      </div>

      {failed ? (
        <p className="sn-learning-caption">原图加载失败，可点击上方按钮回到原件查看。</p>
      ) : (
        <button
          type="button"
          className="sn-rich-image-trigger"
          aria-label="放大查看课程原图"
          onClick={() => setZoomed(true)}
        >
          <img
            src={imageUrl}
            alt={block.title || block.caption || `${citation.filename} ${locLabel}`}
            className="sn-rich-image-img"
            onError={() => setFailed(true)}
          />
        </button>
      )}

      {block.caption && <p className="sn-learning-caption">{block.caption}</p>}

      {zoomed && (
        <div
          className="sn-rich-lightbox"
          role="dialog"
          aria-modal="true"
          aria-label="放大查看课程原图"
          onClick={() => setZoomed(false)}
          onKeyDown={(e) => {
            if (e.key === "Escape") setZoomed(false)
          }}
        >
          <div className="sn-rich-lightbox-inner" onClick={(e) => e.stopPropagation()}>
            <div className="sn-rich-lightbox-head">
              <span>
                {block.title || citation.filename} · {locLabel}
              </span>
              <button
                type="button"
                className="sn-journal-btn"
                onClick={() => setZoomed(false)}
              >
                关闭
              </button>
            </div>
            <img
              src={imageUrl}
              alt={block.title || citation.filename}
              className="sn-rich-lightbox-img"
            />
          </div>
        </div>
      )}
    </section>
  )
}
