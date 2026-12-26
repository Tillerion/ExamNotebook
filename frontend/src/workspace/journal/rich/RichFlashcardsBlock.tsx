import { useState } from "react"
import { hasActiveTextSelection, useSwipePager } from "../../useSwipePager"
import { SafeMarkdownContent } from "../SafeMarkdownContent"
import type { FlashcardsRichBlock } from "./types"

function originLabel(origin: FlashcardsRichBlock["data_origin"]): string {
  if (origin === "course") return "资料原文"
  if (origin === "derived") return "基于资料计算"
  return "教学示例"
}

export interface RichFlashcardsBlockProps {
  block: FlashcardsRichBlock
  renderCitations?: (citationIds: readonly string[], keySuffix: string) => React.ReactNode
}

export function RichFlashcardsBlock({
  block,
  renderCitations,
}: RichFlashcardsBlockProps) {
  const [index, setIndex] = useState(0)
  const [flipped, setFlipped] = useState(false)
  const [showHint, setShowHint] = useState(false)
  const [mastered, setMastered] = useState<ReadonlySet<number>>(() => new Set())

  const total = block.cards.length
  const safeIndex = Math.max(0, Math.min(total - 1, index))

  const goTo = (nextIdx: number) => {
    if (total <= 0) return
    const clamped = (nextIdx + total) % total
    setIndex(clamped)
    setFlipped(false)
    setShowHint(false)
  }

  const cardSwipe = useSwipePager({
    enabled: total > 1,
    canPrev: total > 1,
    canNext: total > 1,
    allowMouseDrag: false,
    allowInteractiveSelector: ".sn-flashcard-stage",
    getDragTarget: (el) => el.querySelector<HTMLElement>(".sn-flashcard-slide"),
    maxDragOffset: 90,
    dragFade: 0,
    onTurn: (delta) => goTo(safeIndex + delta),
  })

  const card = block.cards[safeIndex]
  if (!card) return null

  const isMastered = mastered.has(safeIndex)

  const toggleMastered = () => {
    setMastered((prev) => {
      const next = new Set(prev)
      if (next.has(safeIndex)) next.delete(safeIndex)
      else next.add(safeIndex)
      return next
    })
  }

  return (
    <section
      className="sn-learning-block sn-rich-flashcards"
      data-rich-kind="flashcards"
      aria-label={`知识闪卡：${block.title}`}
    >
      <div className="sn-learning-head">
        <div className="sn-learning-title-row">
          <h4 className="sn-learning-title">{block.title}</h4>
          <span
            className={`sn-learning-origin-tag is-${
              block.data_origin === "example" ? "example" : "course"
            }`}
          >
            {originLabel(block.data_origin)}
          </span>
          <span className="sn-learning-type-tag">
            闪卡 {safeIndex + 1} / {total} · 已掌握 {mastered.size}
          </span>
        </div>
      </div>

      <div
        ref={cardSwipe.ref}
        className={`sn-flashcard-stage${flipped ? " is-flipped" : ""}${isMastered ? " is-mastered" : ""}`}
        role="button"
        tabIndex={0}
        aria-pressed={flipped}
        aria-label={flipped ? "闪卡背面，点击翻回正面" : "闪卡正面，点击查看答案"}
        onClick={() => {
          if (cardSwipe.isClickSuppressed() || hasActiveTextSelection()) return
          setFlipped((prev) => !prev)
        }}
        onKeyDown={(e) => {
          if (e.key === " " || e.key === "Enter") {
            e.preventDefault()
            setFlipped((prev) => !prev)
          } else if (e.key === "ArrowLeft") {
            e.preventDefault()
            goTo(safeIndex - 1)
          } else if (e.key === "ArrowRight") {
            e.preventDefault()
            goTo(safeIndex + 1)
          }
        }}
      >
        <div className="sn-flashcard-slide">
          <div className="sn-flashcard-leaf" data-flipped={flipped}>
            <div className="sn-flashcard-side is-front" aria-hidden={flipped} inert={flipped}>
              <div className="sn-flashcard-meta">
                <span className="sn-flashcard-side-badge">正面 · 主动回忆</span>
                {card.tag && <span className="sn-flashcard-tag">{card.tag}</span>}
              </div>
              <div className="sn-flashcard-body">
                <SafeMarkdownContent content={card.front} />
              </div>
              {card.hint && showHint && (
                <div
                  className="sn-flashcard-hint"
                  onClick={(e) => e.stopPropagation()}
                >
                  提示：{card.hint}
                </div>
              )}
              <div className="sn-flashcard-tap-cue">点击或按空格翻面查看答案</div>
            </div>
            <div className="sn-flashcard-side is-back" aria-hidden={!flipped} inert={!flipped}>
              <div className="sn-flashcard-meta">
                <span className="sn-flashcard-side-badge">背面 · 要点解析</span>
                {card.tag && <span className="sn-flashcard-tag">{card.tag}</span>}
              </div>
              <div className="sn-flashcard-body">
                <SafeMarkdownContent content={card.back} />
              </div>
              <div className="sn-flashcard-tap-cue">点击或按空格翻回正面</div>
            </div>
          </div>
        </div>
      </div>

      <div className="sn-flashcard-actions">
        <div className="sn-flashcard-nav">
          <button
            type="button"
            className="sn-rich-action-btn"
            onClick={() => goTo(safeIndex - 1)}
          >
            上一张
          </button>
          <button
            type="button"
            className="sn-rich-action-btn"
            onClick={() => setFlipped((prev) => !prev)}
          >
            {flipped ? "看正面" : "翻面"}
          </button>
          <button
            type="button"
            className="sn-rich-action-btn"
            onClick={() => goTo(safeIndex + 1)}
          >
            下一张
          </button>
        </div>
        <div className="sn-flashcard-nav">
          {!flipped && card.hint && (
            <button
              type="button"
              className="sn-rich-action-btn"
              onClick={() => setShowHint((prev) => !prev)}
            >
              {showHint ? "隐藏提示" : "看提示"}
            </button>
          )}
          <button
            type="button"
            className={`sn-rich-action-btn${isMastered ? " is-active" : ""}`}
            onClick={toggleMastered}
          >
            {isMastered ? "✓ 已掌握" : "标记已掌握"}
          </button>
        </div>
      </div>

      {renderCitations &&
        renderCitations(
          card.citation_ids.length > 0 ? card.citation_ids : block.citation_ids,
          `fc-${safeIndex}`,
        )}
      {block.caption && <p className="sn-learning-caption">{block.caption}</p>}
    </section>
  )
}
