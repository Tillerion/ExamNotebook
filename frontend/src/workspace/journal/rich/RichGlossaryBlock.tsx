import { useId, useState } from "react"
import { SafeMarkdownContent } from "../SafeMarkdownContent"
import type { GlossaryRichBlock } from "./types"

export interface RichGlossaryBlockProps {
  block: GlossaryRichBlock
  renderCitations?: (citationIds: readonly string[], keySuffix: string) => React.ReactNode
}

export function RichGlossaryBlock({
  block,
  renderCitations,
}: RichGlossaryBlockProps) {
  const idPrefix = useId()
  const [activeIdx, setActiveIdx] = useState<number | null>(null)
  const [pinnedIdx, setPinnedIdx] = useState<number | null>(null)

  const openIdx = pinnedIdx ?? activeIdx
  const activeTerm = openIdx !== null ? block.terms[openIdx] ?? null : null

  return (
    <section
      className="sn-learning-block sn-rich-glossary"
      data-rich-kind="glossary"
      aria-label={`术语速释：${block.title}`}
      onKeyDown={(e) => {
        if (e.key === "Escape") {
          setPinnedIdx(null)
          setActiveIdx(null)
        }
      }}
    >
      <div className="sn-glossary-head">
        <span className="sn-glossary-heading">{block.title}</span>
        <span className="sn-glossary-hint">悬停、点按或聚焦术语查看释义</span>
      </div>

      <div className="sn-glossary-chips">
        {block.terms.map((item, idx) => {
          const isOpen = openIdx === idx
          return (
            <button
              key={`gt-${idx}`}
              type="button"
              aria-expanded={isOpen}
              aria-controls={`${idPrefix}-def`}
              className={`sn-glossary-chip${isOpen ? " is-active" : ""}`}
              onMouseEnter={() => setActiveIdx(idx)}
              onMouseLeave={() => setActiveIdx((cur) => (cur === idx ? null : cur))}
              onFocus={() => setActiveIdx(idx)}
              onBlur={() => setActiveIdx((cur) => (cur === idx ? null : cur))}
              onClick={() => {
                if (pinnedIdx === idx) {
                  setPinnedIdx(null)
                  setActiveIdx(null)
                } else {
                  setPinnedIdx(idx)
                }
              }}
            >
              <span>{item.term}</span>
            </button>
          )
        })}
      </div>

      {activeTerm && openIdx !== null && (
        <div
          id={`${idPrefix}-def`}
          className="sn-glossary-popover"
          role="region"
          aria-live="polite"
          aria-label={`${activeTerm.term} 释义`}
        >
          <div className="sn-glossary-pop-head">
            <strong className="sn-glossary-pop-term">{activeTerm.term}</strong>
            {pinnedIdx !== null && (
              <button
                type="button"
                className="sn-rich-action-btn"
                onClick={() => {
                  setPinnedIdx(null)
                  setActiveIdx(null)
                }}
              >
                收起
              </button>
            )}
          </div>
          <p className="sn-glossary-pop-short">{activeTerm.short_def}</p>
          {activeTerm.detail && (
            <div className="sn-glossary-pop-detail">
              <SafeMarkdownContent content={activeTerm.detail} />
            </div>
          )}
          {activeTerm.formula && (
            <div className="sn-glossary-pop-formula">
              <SafeMarkdownContent content={activeTerm.formula} />
            </div>
          )}
          {renderCitations &&
            renderCitations(
              activeTerm.citation_ids.length > 0
                ? activeTerm.citation_ids
                : block.citation_ids,
              `gl-${openIdx}`,
            )}
        </div>
      )}
    </section>
  )
}
