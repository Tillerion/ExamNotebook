import { documentPinch } from "../documentPinch"
import { AutoGrowTextarea } from "../components/AutoGrowTextarea"
import { CustomOptions } from "./CustomOptions"
import { LayoutTemplate, Settings2 } from "lucide-react"
import {ReaderSlot, ReaderSubpage, useTouchWorkspace} from "../ReaderBar"
import { hasActiveTextSelection, useSwipePager } from "../useSwipePager"
import { useTabWork } from "../tabs/tabProtection"
import { usePaneActive } from "./paneActive"
import { SelectDropdown, SettingSwitch } from "../components"
import { CreationPlan, PlanSummary } from "./CreationPlan"
import { useCallback, useEffect, useMemo, useRef, useState } from "react"
import { usePreviewDraft } from "./usePreviewDraft"
import {
  Check,
  CheckCircle2,
  ChevronLeft,
  ChevronRight,
  Copy,
  Download,
  Edit3,
  Eye,
  FileCode2,
  FileText,
  Layers,
  ListChecks,
  Loader2,
  Maximize2,
  Minimize2,
  Play,
  Plus,
  Presentation,
  RefreshCw,
  Save,
  Send,
  Sparkles,
  StickyNote,
  Trash2,
  Wand2,
} from "lucide-react"
import { Badge } from "../../components/ui/badge"
import { Button } from "../../components/ui/button"
import { RichMarkdownDocument } from "../journal/v4/RichMarkdownDocument"
import { SafeMarkdownContent } from "../markdown"
import { DraftCardSkeleton, NotchSlider, SplitActionButton } from "../motion"
import type { ForgeDifficulty } from "../settings/learningPersonalizationApi"
import { ForgeActionDialog } from "./ForgeActionDialog"
import { useForgeSelection } from "./ForgeSelection"
import { ForgeModelPicker, type ForgeModelPickerMeta } from "./ForgeModelPicker"
import { ForgeSourcePicker, useForgeSourceSelection } from "./ForgeSourcePicker"
import { NumberStepper } from "./NumberStepper"
import {
  convertPresentationOutline,
  createPresentation,
  deletePresentation,
  downloadForgeFileBlob,
  generatePresentationSlideVisual,
  isActiveForgeJob,
  listPresentations,
  PPT_DENSITY_OPTIONS,
  PPT_LENGTH_OPTIONS,
  PPT_PURPOSE_OPTIONS,
  PPT_THEME_OPTIONS,
  presentationExportUrl,
  previewPresentationOutline,
  refinePresentation,
  updatePresentationOutline,
  updatePresentationTheme,
  type ForgeJob,
  type ForgeJobKind,
  type ForgeModelSelection,
  type PptDensity,
  type PptLengthPreset,
  type PptOutputMode,
  type PptPurpose,
  type PptSvgVisualMode,
  type PptTheme,
  type PresentationItem,
  type PresentationOutlineItem,
  type SlideCard,
  type SlideItem,
} from "./forgeApi"
import { ForgeNoticeBanner, ForgeNoticeStack } from "./ForgeNoticeBanner"
import "./forge.css"

const presCache = new Map<string, PresentationItem[]>()
const LOGICAL_W = 1280
const LOGICAL_H = 720

export interface PresentationViewProps {
  notebookId: string
  notebookTitle: string
  defaultDifficulty?: ForgeDifficulty
  refreshNonce?: number
  focusMode?: "create" | "view"
  focusAssetId?: string | null
  focusNonce?: number
  onTargetTitle?: (title: string) => void
  onOpenCreate?: () => void
  onOpenItemInTab?: (id: string, title?: string) => void
  onForgeDataChanged?: () => void
  forgeJobs?: readonly ForgeJob[]
  onStartForgeJob?: (
    kind: ForgeJobKind,
    title: string,
    payload: Record<string, unknown>,
  ) => Promise<void>
}

function deriveCards(slide: SlideItem): SlideCard[] {
  if (slide.cards && slide.cards.length > 0) return slide.cards.slice(0, 4)
  return (slide.bullets || []).slice(0, 4).map((raw, i) => {
    const clean = raw.trim()
    const m = /^(?:\*\*)?([^：:]{2,26})(?:\*\*)?[：:]\s*(?:\*\*)?\s*(.+)$/.exec(clean)
    if (m) {
      const cleanTitle = m[1].replace(/\*\*/g, "").trim()
      const cleanBody = m[2].replace(/^\*\*\s*/, "").trim()
      return { tag: `0${i + 1}`, title: cleanTitle || `核心要点 0${i + 1}`, body: cleanBody, points: [], highlight: "" }
    }
    return { tag: `0${i + 1}`, title: `核心要点 0${i + 1}`, body: clean, points: [], highlight: "" }
  })
}

function cardsAreRich(cards: SlideCard[]): boolean {
  return cards.some(
    (c) => (c.points && c.points.length > 0) || Boolean(c.highlight?.trim()) || (c.body?.trim().length ?? 0) >= 58,
  )
}

/** Detect wide panoramic horizontal flowcharts (e.g. flowchart LR with 3+ arrows) so we switch to top-wide layout! */
function isWidePanoramicVisual(slide: SlideItem): boolean {
  if (slide.visual_kind !== "mermaid") return false
  const src = (slide.visual_code || "").trim()
  if (/^\s*(?:flowchart|graph)\s+(?:LR|RL)\b/im.test(src)) {
    const edges = (src.match(/-->|==>|-.->|---/g) || []).length
    return edges >= 3
  }
  return false
}

/** Count how many reveal steps a slide has for stepwise animation mode. */
function countRevealSteps(slide: SlideItem): number {
  if (slide.layout === "cover" || slide.layout === "section_divider") {
    return slide.subtitle ? 1 : 0
  }
  if (slide.layout === "quiz_check" && slide.quiz?.question) {
    const optSteps = Math.min(4, slide.quiz.options?.length ?? 0)
    return optSteps + 1
  }
  if (slide.layout === "process_steps" && (slide.steps?.length ?? 0) > 0) {
    return Math.min(5, slide.steps!.length)
  }
  if (slide.layout === "two_column" && (slide.left_column || slide.right_column)) {
    return (slide.left_column ? 1 : 0) + (slide.right_column ? 1 : 0)
  }
  if (slide.layout === "formula_spotlight" && slide.formula_latex.trim()) {
    return 1 + Math.min(3, deriveCards(slide).length)
  }
  if (slide.layout === "metric_cards" && slide.metrics.length > 0) {
    return Math.min(4, slide.metrics.length) + (slide.bullets.length > 0 ? 1 : 0)
  }
  if (slide.layout === "table_compare" && slide.table) {
    return 1
  }
  if (slide.visual_kind !== "none" && slide.visual_code.trim()) {
    return isWidePanoramicVisual(slide) ? 1 + Math.min(4, deriveCards(slide).length) : 2
  }
  const cards = deriveCards(slide)
  return cards.length >= 2 ? Math.min(4, cards.length) : Math.max(1, slide.bullets.length)
}

function isDecoupledSvgPlaceholder(slide: SlideItem): boolean {
  return (
    slide.visual_kind === "svg" &&
    !slide.visual_code.trim() &&
    slide.visual_status !== "ready" &&
    (slide.visual_status === "placeholder" ||
      slide.visual_status === "failed" ||
      Boolean(slide.visual_brief?.trim()) ||
      Boolean(slide.visual_id?.trim()))
  )
}

function SlideVisualRenderer({
  slide,
  theme,
  generatingSvg = false,
  onGenerateSvg,
}: {
  slide: SlideItem
  theme: PptTheme
  generatingSvg?: boolean
  onGenerateSvg?: () => void
}) {
  if (isDecoupledSvgPlaceholder(slide)) {
    return (
      <div
        className={`sn-ppt-svg-placeholder theme-${theme}${slide.visual_status === "failed" ? " is-failed" : ""}`}
        data-testid={`ppt-svg-placeholder-${slide.index}`}
        onClick={(e) => e.stopPropagation()}
      >
        <span className="sn-ppt-svg-placeholder-tag">
          {slide.visual_status === "failed" ? "SVG 图示生成未完成" : "独立 SVG 矢量图示占位"}
        </span>
        <p className="sn-ppt-svg-placeholder-brief">
          {slide.visual_brief?.trim() || `为「${slide.title}」绘制 16:9 教学矢量图`}
        </p>
        {slide.visual_status === "failed" && slide.visual_error && (
          <small className="sn-ppt-svg-placeholder-err">{slide.visual_error}</small>
        )}
        {onGenerateSvg && (
          <button
            type="button"
            className="sn-ppt-svg-gen-btn"
            disabled={generatingSvg}
            data-testid={`ppt-svg-generate-${slide.index}`}
            onClick={(e) => {
              e.stopPropagation()
              onGenerateSvg()
            }}
          >
            {generatingSvg ? "正在绘制 SVG 图示…" : slide.visual_status === "failed" ? "重新生成 SVG" : "一键补全 SVG 图示"}
          </button>
        )}
      </div>
    )
  }
  if (slide.visual_kind === "none" || !slide.visual_code.trim()) return null
  const fenceLang = slide.visual_kind === "chart" ? "chart" : slide.visual_kind
  const md = `\`\`\`${fenceLang}\n${slide.visual_code.trim()}\n\`\`\``
  const isDark = theme === "dark_tech"
  return (
    <div
      className={`sn-ppt-pure-visual theme-${theme}${isDark ? " is-dark-slide" : ""}`}
      data-theme={isDark ? "dark" : "light"}
    >
      <RichMarkdownDocument content={md} />
    </div>
  )
}

/** Strict 1280x720 (16:9) logical slide canvas with ResizeObserver proportional scaling. */
function ScaledSlideViewport({
  children,
  className = "",
  interactive = false,
  onStageClick,
}: {
  children: React.ReactNode
  className?: string
  interactive?: boolean
  onStageClick?: () => void
}) {
  const hostRef = useRef<HTMLDivElement>(null)
  const [scale, setScale] = useState(0.55)

  useEffect(() => {
    const el = hostRef.current
    if (!el) return
    const update = () => {
      const w = el.clientWidth
      if (w > 20) {
        setScale(w / LOGICAL_W)
      }
    }
    update()
    if (typeof ResizeObserver !== "undefined") {
      const ro = new ResizeObserver(update)
      ro.observe(el)
      return () => ro.disconnect()
    }
    window.addEventListener("resize", update)
    return () => window.removeEventListener("resize", update)
  }, [])

  return (
    <div
      ref={hostRef}
      className={`sn-ppt-scale-host${interactive ? " is-interactive" : ""} ${className}`}
      style={{ height: `${Math.max(48, Math.round(LOGICAL_H * scale))}px` }}
      onClick={event=>{
        if(Number(event.currentTarget.parentElement?.dataset.documentScale)>1)return
        if(hasActiveTextSelection())return
        onStageClick?.()
      }}
    >
      <div
        className="sn-ppt-scale-inner"
        style={{
          width: `${LOGICAL_W}px`,
          height: `${LOGICAL_H}px`,
          transform: `scale(${scale})`,
        }}
      >
        {children}
      </div>
    </div>
  )
}

function HorizontalBannerStack({
  cards,
  animClass,
  stepOffset = 0,
}: {
  cards: SlideCard[]
  animClass: (n: number) => string
  stepOffset?: number
}) {
  return (
    <div className="sn-ppt-h-stack">
      {cards.map((c, ci) => {
        const extra = (c.points || []).slice(0, 2).filter(Boolean).join(" · ")
        const desc = extra && c.body ? `${c.body}  ${extra}` : c.body || extra
        return (
          <div
            key={ci}
            className={`sn-ppt-card sn-ppt-h-banner${ci % 2 === 1 ? " is-alt" : ""} ${animClass(stepOffset + ci + 1)}`}
          >
            <span className="sn-ppt-h-num sn-mono">{String(ci + 1).padStart(2, "0")}</span>
            <div className="sn-ppt-h-main">
              <h3>{c.title}</h3>
              {desc && (
                <div className="sn-ppt-card-desc">
                  <SafeMarkdownContent content={desc} />
                </div>
              )}
            </div>
            {c.highlight?.trim() && (
              <div className="sn-ppt-h-hl">
                <SafeMarkdownContent content={c.highlight.trim()} />
              </div>
            )}
          </div>
        )
      })}
    </div>
  )
}

function RichThreePartCard({
  card,
  index,
  animClassName,
}: {
  card: SlideCard
  index: number
  animClassName: string
}) {
  return (
    <div className={`sn-ppt-card sn-ppt-concept-card${index % 2 === 1 ? " is-alt" : ""} ${animClassName}`}>
      <div className="sn-ppt-card-head-band">
        <span className="sn-ppt-card-tag sn-mono">{card.tag || `0${index + 1}`}</span>
        <h3>{card.title}</h3>
      </div>
      <div className="sn-ppt-card-body-zone">
        {card.body && (
          <div className="sn-ppt-card-desc">
            <SafeMarkdownContent content={card.body} />
          </div>
        )}
        {card.points && card.points.length > 0 && (
          <ul className="sn-ppt-card-points">
            {card.points.slice(0, 3).map((pt, pi) => (
              <li key={pi}>
                <SafeMarkdownContent content={pt} />
              </li>
            ))}
          </ul>
        )}
      </div>
      {card.highlight?.trim() && (
        <div className="sn-ppt-card-hl">
          <SafeMarkdownContent content={card.highlight.trim()} />
        </div>
      )}
    </div>
  )
}

function SlideStageCanvas({
  slide,
  theme,
  deckTitle,
  slideIdx,
  totalSlides,
  stepMode = false,
  revealedSteps = 99,
  quizRevealed = false,
  onToggleQuizReveal,
  thumbnail = false,
  generatingSvg = false,
  onGenerateSvg,
}: {
  slide: SlideItem
  theme: PptTheme
  deckTitle: string
  slideIdx: number
  totalSlides: number
  stepMode?: boolean
  revealedSteps?: number
  quizRevealed?: boolean
  onToggleQuizReveal?: () => void
  thumbnail?: boolean
  generatingSvg?: boolean
  onGenerateSvg?: () => void
}) {
  const hasVisual =
    (slide.visual_kind !== "none" && Boolean(slide.visual_code.trim())) ||
    isDecoupledSvgPlaceholder(slide)
  const hasFormula = Boolean(slide.formula_latex.trim())
  const pct = Math.round(((slideIdx + 1) / Math.max(1, totalSlides)) * 100)

  const animClass = (stepNumber: number) => {
    if (thumbnail || !stepMode) return "sn-ppt-anim-item is-shown"
    return `sn-ppt-anim-item${revealedSteps >= stepNumber ? " is-shown" : " is-hidden"}`
  }

  // 1. COVER SLIDE (AiPPT layered editorial cover)
  if (slide.layout === "cover") {
    return (
      <div className={`sn-ppt-canvas-16x9 is-cover theme-${theme}`} data-testid={thumbnail ? undefined : "ppt-slide-canvas"}>
        <div className="sn-ppt-cover-left-bar" />
        <div className="sn-ppt-cover-right-band" />
        <div className="sn-ppt-cover-right-geo" />
        <div className="sn-ppt-cover-content">
          <span className="sn-ppt-eyebrow is-cover-eye">
            {slide.section_tag?.trim() || "课程精讲与自测"}
          </span>
          <h1 className="sn-ppt-cover-title">{slide.title}</h1>
          {slide.subtitle && (
            <div className={`sn-ppt-cover-sub-box ${animClass(1)}`}>
              <p className="sn-ppt-cover-sub">{slide.subtitle}</p>
            </div>
          )}
        </div>
        <div className="sn-ppt-cover-foot">
          <span>ExamNotebook Forge · 共 {totalSlides} 页教学演示文稿</span>
        </div>
      </div>
    )
  }

  // 2. SECTION DIVIDER SLIDE
  if (slide.layout === "section_divider") {
    return (
      <div className={`sn-ppt-canvas-16x9 is-divider theme-${theme}`} data-testid={thumbnail ? undefined : "ppt-slide-canvas"}>
        <div className="sn-ppt-top-strip" />
        <div className="sn-ppt-divider-side sn-mono">{String(slideIdx + 1).padStart(2, "0")}</div>
        <div className="sn-ppt-divider-inner">
          <div className="sn-ppt-divider-no sn-mono">{slide.section_tag?.trim() || `PART ${String(slideIdx + 1).padStart(2, "0")}`}</div>
          <div className="sn-ppt-divider-bar" />
          <h1 className="sn-ppt-divider-title">{slide.title}</h1>
          {slide.subtitle && (
            <p className={`sn-ppt-cover-sub ${animClass(1)}`}>{slide.subtitle}</p>
          )}
        </div>
        <div className="sn-ppt-divider-foot sn-mono">
          {String(slideIdx + 1).padStart(2, "0")} / {String(totalSlides).padStart(2, "0")}
        </div>
      </div>
    )
  }

  const eyebrow =
    slide.section_tag?.trim() ||
    (slide.layout === "agenda"
      ? "课程路线图"
      : slide.layout === "quiz_check"
        ? "随堂自测"
        : slide.layout === "summary"
          ? "本讲收束"
          : `SECTION ${String(slideIdx + 1).padStart(2, "0")}`)

  const derivedCards = deriveCards(slide)
  const totalSteps = countRevealSteps(slide)
  const answerVisible = thumbnail
    ? true
    : stepMode
      ? revealedSteps >= totalSteps
      : quizRevealed
  const wideVisual = hasVisual && isWidePanoramicVisual(slide)

  return (
    <div className={`sn-ppt-canvas-16x9 theme-${theme}`} data-testid={thumbnail ? undefined : "ppt-slide-canvas"}>
      <div className="sn-ppt-top-strip" />
      <div className="sn-ppt-corner-decor" />

      <header className="sn-ppt-slide-head">
        <span className="sn-ppt-eyebrow">{eyebrow}</span>
        <h2>{slide.title}</h2>
        {slide.subtitle && <p>{slide.subtitle}</p>}
      </header>

      <div className="sn-ppt-slide-body">
        {/* 3. QUIZ CHECK (INTERACTIVE SELF-TEST) */}
        {slide.layout === "quiz_check" && slide.quiz?.question ? (
          <div className="sn-ppt-quiz-wrap">
            <div className="sn-ppt-quiz-question">
              <SafeMarkdownContent content={slide.quiz.question} />
            </div>
            {slide.quiz.options.length > 0 && (
              <div className="sn-ppt-quiz-options">
                {slide.quiz.options.slice(0, 4).map((opt, oi) => (
                  <div key={oi} className={`sn-ppt-quiz-opt ${animClass(oi + 1)}`}>
                    <SafeMarkdownContent content={opt} />
                  </div>
                ))}
              </div>
            )}
            <div className="sn-ppt-quiz-answer-zone">
              {answerVisible ? (
                <div className="sn-ppt-quiz-answer-card sn-ppt-anim-item is-shown" data-testid="ppt-quiz-answer-card">
                  <div className="sn-ppt-quiz-answer-head">
                    <span className="sn-ppt-quiz-ans-badge">
                      <CheckCircle2 size={14} /> 答案与秒解
                    </span>
                    <strong className="sn-ppt-quiz-ans-val">
                      <SafeMarkdownContent content={slide.quiz.answer || "见解析"} />
                    </strong>
                  </div>
                  {slide.quiz.explanation && (
                    <div className="sn-ppt-quiz-ans-exp">
                      <SafeMarkdownContent content={slide.quiz.explanation} />
                    </div>
                  )}
                </div>
              ) : (
                !thumbnail && (
                  <button
                    type="button"
                    className="sn-ppt-quiz-reveal-btn"
                    onClick={(e) => {
                      e.stopPropagation()
                      onToggleQuizReveal?.()
                    }}
                    data-testid="ppt-quiz-reveal-btn"
                  >
                    <Eye size={16} />
                    <span>先自己思考一下，点击揭晓参考答案与一句话解析</span>
                  </button>
                )
              )}
            </div>
          </div>
        ) : /* 4. PROCESS STEPS (HORIZONTAL MILESTONE PIPELINE) */ slide.layout === "process_steps" && (slide.steps?.length ?? 0) > 0 ? (
          <div className="sn-ppt-steps-track-wrap">
            <div className="sn-ppt-steps-axis" aria-hidden="true" />
            <div className="sn-ppt-steps-grid">
              {slide.steps!.slice(0, 5).map((st, si) => (
                <div key={si} className={`sn-ppt-step-col ${animClass(si + 1)}`}>
                  <span className={`sn-ppt-step-node sn-mono${si % 2 === 1 ? " is-alt" : ""}`}>
                    {st.step_no || `0${si + 1}`}
                  </span>
                  <div className={`sn-ppt-card sn-ppt-step-card${si % 2 === 1 ? " is-alt" : ""}`}>
                    <div className="sn-ppt-step-body">
                      <h3>{st.title}</h3>
                      <div className="sn-ppt-card-desc">
                        <SafeMarkdownContent content={st.detail} />
                      </div>
                    </div>
                    {st.tag?.trim() && (
                      <div className="sn-ppt-card-hl">
                        <SafeMarkdownContent content={st.tag.trim()} />
                      </div>
                    )}
                  </div>
                </div>
              ))}
            </div>
          </div>
        ) : /* 5. TWO COLUMN COMPARISON WITH TINTED HEADER + VS BADGE */ slide.layout === "two_column" && (slide.left_column || slide.right_column) ? (
          <div className="sn-ppt-two-col">
            {[slide.left_column, slide.right_column].map((col, ci) =>
              col ? (
                <div key={ci} className={`sn-ppt-card sn-ppt-col-card${ci === 1 ? " is-alt" : ""} ${animClass(ci + 1)}`}>
                  <div className="sn-ppt-card-head-band">
                    <h3>{col.heading || `维度 ${ci + 1}`}</h3>
                  </div>
                  <ul>
                    {col.points.map((pt, pi) => (
                      <li key={pi}>
                        <SafeMarkdownContent content={pt} />
                      </li>
                    ))}
                  </ul>
                </div>
              ) : null,
            )}
            <span className="sn-ppt-vs-badge sn-mono" aria-hidden="true">VS</span>
          </div>
        ) : /* 6. FORMULA SPOTLIGHT */ slide.layout === "formula_spotlight" && hasFormula ? (
          <div className="sn-ppt-formula-layout">
            <div className={`sn-ppt-card sn-ppt-formula-hero ${animClass(1)}`}>
              <SafeMarkdownContent content={`$$\n${slide.formula_latex.trim()}\n$$`} />
            </div>
            {derivedCards.length > 0 && (
              <div className={`sn-ppt-cards-grid cols-${Math.min(3, derivedCards.length)}`}>
                {derivedCards.slice(0, 3).map((c, ci) => (
                  <RichThreePartCard key={ci} card={c} index={ci} animClassName={animClass(ci + 2)} />
                ))}
              </div>
            )}
          </div>
        ) : /* 7. METRIC CARDS */ slide.layout === "metric_cards" && slide.metrics.length > 0 ? (
          <div className="sn-ppt-metrics-wrap">
            <div className="sn-ppt-metrics-grid">
              {slide.metrics.slice(0, 4).map((m, mi) => (
                <div key={mi} className={`sn-ppt-card sn-ppt-metric-card${mi % 2 === 1 ? " is-alt" : ""} ${animClass(mi + 1)}`}>
                  <span className="sn-ppt-metric-label">{m.label}</span>
                  <strong className="sn-ppt-metric-value sn-mono">{m.value}</strong>
                  <span className="sn-ppt-metric-detail">
                    <SafeMarkdownContent content={m.detail} />
                  </span>
                </div>
              ))}
            </div>
            {slide.bullets.length > 0 && (
              <ul className={`sn-ppt-compact-bullets ${animClass(Math.min(4, slide.metrics.length) + 1)}`}>
                {slide.bullets.slice(0, 2).map((b, bi) => (
                  <li key={bi}>
                    <SafeMarkdownContent content={b} />
                  </li>
                ))}
              </ul>
            )}
          </div>
        ) : /* 8. TABLE COMPARE */ slide.layout === "table_compare" && slide.table && (slide.table.headers.length > 0 || slide.table.rows.length > 0) ? (
          <div className={`sn-ppt-table-wrap ${animClass(1)}`}>
            <table className="sn-ppt-table">
              {slide.table.headers.length > 0 && (
                <thead>
                  <tr>
                    {slide.table.headers.map((h, hi) => (
                      <th key={hi}>{h}</th>
                    ))}
                  </tr>
                </thead>
              )}
              <tbody>
                {slide.table.rows.map((r, ri) => (
                  <tr key={ri}>
                    {r.map((cell, ci) => (
                      <td key={ci} className={ci === 0 ? "is-lead-col" : undefined}>
                        <SafeMarkdownContent content={cell} />
                      </td>
                    ))}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : /* 9A. WIDE PANORAMIC VISUAL -> TOP FULL-WIDTH BAND + BOTTOM INSIGHT CARDS */ wideVisual ? (
          <div className="sn-ppt-pano-wrap">
            <div className={`sn-ppt-card sn-ppt-pano-visual-card ${animClass(1)}`}>
              {thumbnail ? (
                <div className="sn-ppt-thumb-vis-placeholder">{slide.visual_kind.toUpperCase()} 全景图解</div>
              ) : (
                <SlideVisualRenderer slide={slide} theme={theme} generatingSvg={generatingSvg} onGenerateSvg={onGenerateSvg} />
              )}
            </div>
            <div className="sn-ppt-pano-ins-row">
              {derivedCards.slice(0, 4).map((c, ci) => (
                <div key={ci} className={`sn-ppt-card sn-ppt-mini-ins${ci % 2 === 1 ? " is-alt" : ""} ${animClass(ci + 2)}`}>
                  <h3>
                    <span className="sn-ppt-mini-ins-no sn-mono">{c.tag || `0${ci + 1}`}</span>
                    {c.title}
                  </h3>
                  <div className="sn-ppt-card-desc">
                    <SafeMarkdownContent content={c.body} />
                  </div>
                </div>
              ))}
            </div>
          </div>
        ) : /* 9B. BALANCED VISUAL SPLIT */ hasVisual ? (
          <div className={`sn-ppt-split${slide.layout === "diagram_focus" ? " is-diagram-first" : ""}`}>
            {slide.layout === "diagram_focus" ? (
              <>
                <div className={`sn-ppt-card sn-ppt-visual-card ${animClass(1)}`}>
                  {thumbnail ? (
                    <div className="sn-ppt-thumb-vis-placeholder">{slide.visual_kind.toUpperCase()} 图示</div>
                  ) : (
                    <SlideVisualRenderer slide={slide} theme={theme} generatingSvg={generatingSvg} onGenerateSvg={onGenerateSvg} />
                  )}
                </div>
                <div className={`sn-ppt-card sn-ppt-insight-card ${animClass(2)}`}>
                  <div className="sn-ppt-card-head-band">
                    <h3>核心图解要点</h3>
                  </div>
                  <ul>
                    {(slide.bullets.length > 0 ? slide.bullets : ["结合图示把握关键路径与边界"]).map((b, bi) => (
                      <li key={bi}>
                        <SafeMarkdownContent content={b} />
                      </li>
                    ))}
                  </ul>
                </div>
              </>
            ) : (
              <>
                <div className={`sn-ppt-card sn-ppt-insight-card ${animClass(1)}`}>
                  <div className="sn-ppt-card-head-band">
                    <h3>核心原理拆解</h3>
                  </div>
                  <ul>
                    {slide.bullets.map((b, bi) => (
                      <li key={bi}>
                        <SafeMarkdownContent content={b} />
                      </li>
                    ))}
                  </ul>
                </div>
                <div className={`sn-ppt-card sn-ppt-visual-card ${animClass(2)}`}>
                  {thumbnail ? (
                    <div className="sn-ppt-thumb-vis-placeholder">{slide.visual_kind.toUpperCase()} 图示</div>
                  ) : (
                    <SlideVisualRenderer slide={slide} theme={theme} generatingSvg={generatingSvg} onGenerateSvg={onGenerateSvg} />
                  )}
                </div>
              </>
            )}
          </div>
        ) : /* 10. AGENDA & SUMMARY -> LEFT HERO ANCHOR + RIGHT HORIZONTAL BANNERS */ (slide.layout === "agenda" || slide.layout === "summary") && derivedCards.length >= 2 ? (
          <div className="sn-ppt-hero-split">
            <div className="sn-ppt-hero-anchor">
              <div className="sn-ppt-hero-code sn-mono">{slide.layout === "agenda" ? "MAP" : "SUM"}</div>
              <h3>{slide.layout === "agenda" ? "本讲核心脉络" : "考前复盘清单"}</h3>
              <p>
                {slide.subtitle ||
                  (slide.layout === "agenda"
                    ? `共拆解 ${derivedCards.length} 大模块，建议按顺序掌握核心机制与考点边界。`
                    : "对照右侧关键行动项逐条自检，巩固高频失分点。")}
              </p>
            </div>
            <HorizontalBannerStack cards={derivedCards} animClass={animClass} />
          </div>
        ) : /* 11. CONCEPT CARDS (ANTI-VOID: 3-PART RICH OR HORIZONTAL BANNERS!) */ derivedCards.length >= 2 ? (
          <div className="sn-ppt-stack is-centered">
            {derivedCards.length !== 4 && !cardsAreRich(derivedCards) ? (
              <HorizontalBannerStack cards={derivedCards} animClass={animClass} />
            ) : (
              <div className={`sn-ppt-cards-grid cols-${derivedCards.length === 3 ? 3 : 2}`}>
                {derivedCards.slice(0, 4).map((c, ci) => (
                  <RichThreePartCard key={ci} card={c} index={ci} animClassName={animClass(ci + 1)} />
                ))}
              </div>
            )}
            {hasFormula && (
              <div className="sn-ppt-card sn-ppt-formula-inline">
                <SafeMarkdownContent content={`$$\n${slide.formula_latex.trim()}\n$$`} />
              </div>
            )}
          </div>
        ) : (
          <div className="sn-ppt-stack is-centered">
            <div className={`sn-ppt-card sn-ppt-main-card ${animClass(1)}`}>
              <ul>
                {slide.bullets.map((b, bi) => (
                  <li key={bi}>
                    <SafeMarkdownContent content={b} />
                  </li>
                ))}
              </ul>
            </div>
            {hasFormula && (
              <div className="sn-ppt-card sn-ppt-formula-inline">
                <SafeMarkdownContent content={`$$\n${slide.formula_latex.trim()}\n$$`} />
              </div>
            )}
          </div>
        )}
      </div>

      {slide.takeaway?.trim() && slide.layout !== "quiz_check" && (
        <div className="sn-ppt-takeaway-strip">
          <strong>核心提示：</strong>
          <span>
            <SafeMarkdownContent content={slide.takeaway.trim()} />
          </span>
        </div>
      )}

      <footer className="sn-ppt-slide-foot">
        <span>{deckTitle}</span>
        <div className="sn-ppt-foot-right">
          <div className="sn-ppt-foot-prog-track">
            <div className="sn-ppt-foot-prog-fill" style={{ width: `${pct}%` }} />
          </div>
          <span className="sn-mono">
            {String(slideIdx + 1).padStart(2, "0")} / {String(totalSlides).padStart(2, "0")}
          </span>
        </div>
      </footer>
    </div>
  )
}

export function PresentationView({
  notebookId,
  notebookTitle,
  refreshNonce = 0,
  focusMode = "view",
  focusAssetId = null,
  focusNonce = 0,
  onTargetTitle,
  onOpenCreate,
  onOpenItemInTab,
  onForgeDataChanged,
  forgeJobs,
  onStartForgeJob,
}: PresentationViewProps) {
  const initialCached = presCache.get(notebookId)
  const [decks, setDecks] = useState<PresentationItem[]>(() => initialCached ?? [])
  const [loading, setLoading] = useState(() => !initialCached)
  const [activeId, setActiveId] = useState<string | null>(
    () => (focusAssetId && initialCached?.some((d) => d.id === focusAssetId) ? focusAssetId : initialCached?.[0]?.id ?? null),
  )
  const [creatingMode, setCreatingMode] = useState(() =>
    focusMode === "create" ? true : initialCached ? initialCached.length === 0 : false,
  )
  const [currentSlideIdx, setCurrentSlideIdx] = useState(0)
  const [stepMode, setStepMode] = useState(true)
  const [revealedSteps, setRevealedSteps] = useState(1)
  const [quizRevealed, setQuizRevealed] = useState(false)
  const [showNotes, setShowNotes] = useState(true)
  const touchReader=useTouchWorkspace()
  const [isFullscreen, setIsFullscreen] = useState(false)
  const [busy, setBusy] = useState(false)
  const [exportingFormat, setExportingFormat] = useState<"pptx" | "pdf" | "md" | null>(null)
  const [copiedMd, setCopiedMd] = useState(false)
  const [loadingOutline, setLoadingOutline] = useState(false)
  const [submittingRefine, setSubmittingRefine] = useState(false)
  const [refineScope, setRefineScope] = useState<"current" | "deck">("current")
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)

  // Outline Review & Edit Studio state
  const [outlineEditorMode, setOutlineEditorMode] = useState<"preview" | "edit">("preview")
  const [outlineEditText, setOutlineEditText] = useState("")
  const [savingOutline, setSavingOutline] = useState(false)
  const [convertingDeck, setConvertingDeck] = useState(false)
  const [convertDialogOpen, setConvertDialogOpen] = useState(false)
  const [deleteTarget, setDeleteTarget] = useState<PresentationItem | null>(null)
  const [convertTheme, setConvertTheme] = useState<PptTheme>("academic_blue")

  const [budgetTier, setBudgetTier] = useState<"standard" | "extended">("standard")
  const [modelSelection, setModelSelection] = useState<ForgeModelSelection>({})
  const [modelMeta, setModelMeta] = useState<ForgeModelPickerMeta>({ available: false, label: "" })
  const modelAvailable = modelMeta.available
  const handleModelChange = useCallback(
    (sel: ForgeModelSelection, meta: ForgeModelPickerMeta) => {
      setModelSelection(sel)
      setModelMeta(meta)
    },
    [],
  )

  const { sources, selectedSourceIds, setSelectedSourceIds } = useForgeSourceSelection(notebookId)
  const selectedReadySources = sources.filter((source) => selectedSourceIds.includes(source.id))

  // Native PPT Builder Form State (NO exam-paper difficulty slider!)
  const [outputMode, setOutputMode] = useState<PptOutputMode>("full_deck")
  const [purpose, setPurpose] = useState<PptPurpose>("lecture")
  const [density, setDensity] = useState<PptDensity>("balanced")
  const [lengthPreset, setLengthPreset] = useState<PptLengthPreset>("auto")
  const [customSlideCount, setCustomSlideCount] = useState(10)
  const [title, setTitle] = useState("")
  const [theme, setTheme] = useState<PptTheme>("academic_blue")
  const [extraPrompt, setExtraPrompt] = useState("")
  const [allowFreeGen, setAllowFreeGen] = useState(false)
  const [focusWeakPoints, setFocusWeakPoints] = useState(false)
  const [confirmOutlineFirst, setConfirmOutlineFirst] = useState(false)
  const [svgVisualMode, setSvgVisualMode] = useState<PptSvgVisualMode>("placeholder")
  const [generatingSvgSlide, setGeneratingSvgSlide] = useState<number | null>(null)
  const [outlineDraft, setOutlineDraft, beginPreview] = usePreviewDraft<PresentationOutlineItem[]>()
  useTabWork(loadingOutline || !!outlineDraft)
  const [refineText, setRefineText] = useState("")

  const stageRef = useRef<HTMLDivElement>(null)
  const loadDecksSeqRef = useRef(0)
  const lastRefreshNonceRef = useRef(refreshNonce)
  const activeNotebookIdRef = useRef(notebookId)
  activeNotebookIdRef.current = notebookId

  const loadDecks = useCallback(
    async (opts?: { silent?: boolean; preferId?: string | null; forceCreate?: boolean }) => {
      const seq = ++loadDecksSeqRef.current
      const targetNb = notebookId
      const cached = presCache.get(targetNb)
      if (!opts?.silent) {
        if (cached) {
          setDecks(cached)
          setLoading(false)
        } else {
          setDecks([])
          setLoading(true)
        }
      }
      setError(null)
      try {
        const list = await listPresentations(targetNb)
        presCache.set(targetNb, list)
        if (seq !== loadDecksSeqRef.current || activeNotebookIdRef.current !== targetNb) return
        setDecks(list)
        if (list.length > 0) {
          if (opts?.forceCreate) {
            setActiveId((prev) => (prev && list.some((d) => d.id === prev) ? prev : list[0].id))
            setCreatingMode(true)
          } else if (opts?.preferId && list.some((d) => d.id === opts.preferId)) {
            setActiveId(opts.preferId)
            setCreatingMode(false)
          } else {
            setActiveId((prev) => (prev && list.some((d) => d.id === prev) ? prev : list[0].id))
            if (!opts?.silent && focusMode !== "create") setCreatingMode(false)
          }
        } else {
          setActiveId(null)
          setCreatingMode(true)
        }
      } catch (err) {
        if (seq !== loadDecksSeqRef.current || activeNotebookIdRef.current !== targetNb) return
        setError(err instanceof Error ? err.message : "加载教学 PPT 失败")
      } finally {
        if (seq === loadDecksSeqRef.current && activeNotebookIdRef.current === targetNb) {
          setLoading(false)
        }
      }
    },
    [notebookId, focusMode],
  )

  useEffect(() => {
    void loadDecks({ preferId: focusAssetId, forceCreate: focusMode === "create" })
    return () => {
      loadDecksSeqRef.current += 1
    }
  }, [loadDecks])

  useEffect(() => {
    if (refreshNonce > 0 && refreshNonce !== lastRefreshNonceRef.current) {
      lastRefreshNonceRef.current = refreshNonce
      void loadDecks({ silent: true, preferId: focusMode === "view" ? focusAssetId : null })
    }
  }, [refreshNonce, focusAssetId, focusMode, loadDecks])

  useEffect(() => {
    if (!focusNonce) return
    if (focusMode === "create") setCreatingMode(true)
    else if (focusMode === "view" && focusAssetId) {
      setActiveId(focusAssetId)
      setCreatingMode(false)
    }
  }, [focusMode, focusNonce, focusAssetId])

  const paneActive = usePaneActive()
  const activeDeck = useMemo(
    () => decks.find((d) => d.id === (focusAssetId ?? activeId)) ?? null,
    [decks, activeId, focusAssetId],
  )

  const isOutlineOnlyDeck = activeDeck?.output_mode === "outline_only" || activeDeck?.config?.output_mode === "outline_only"

  useEffect(() => {
    if (focusAssetId && activeDeck) onTargetTitle?.(activeDeck.title)
  }, [focusAssetId, activeDeck, onTargetTitle])

  useEffect(() => {
    setCurrentSlideIdx(0)
    setOutlineEditorMode("preview")
  }, [activeDeck?.id])

  useEffect(() => {
    setOutlineEditText(activeDeck?.outline_markdown || "")
  }, [activeDeck?.id, activeDeck?.revision, activeDeck?.outline_markdown])

  const activeSlidePosition = Math.min(currentSlideIdx, Math.max(0, (activeDeck?.slides.length ?? 1) - 1))
  const activeSlide = activeDeck?.slides[activeSlidePosition] ?? null
  const activeMaxSteps = activeSlide ? countRevealSteps(activeSlide) : 1

  useEffect(() => {
    setQuizRevealed(false)
    if (!activeSlide) return
    setRevealedSteps(activeSlide.layout === "quiz_check" ? Math.min(4, activeSlide.quiz?.options?.length ?? 0) : 1)
  }, [activeDeck?.id, currentSlideIdx, activeSlide?.layout])

  const [slideDir, setSlideDir] = useState<"next" | "prev" | null>(null)

  useEffect(() => {
    setSlideDir(null)
  }, [activeDeck?.id])

  const handleAdvance = useCallback(() => {
    if (!activeDeck || !activeSlide || isOutlineOnlyDeck) return
    if (stepMode && revealedSteps < activeMaxSteps) {
      setRevealedSteps((s) => Math.min(activeMaxSteps, s + 1))
      return
    }
    if (currentSlideIdx < activeDeck.slides.length - 1) {
      setSlideDir("next")
      setCurrentSlideIdx((i) => i + 1)
    }
  }, [activeDeck, activeSlide, isOutlineOnlyDeck, stepMode, revealedSteps, activeMaxSteps, currentSlideIdx])

  const handleRetreat = useCallback(() => {
    if (!activeDeck || isOutlineOnlyDeck) return
    if (stepMode && revealedSteps > 1 && activeSlide?.layout !== "quiz_check") {
      setRevealedSteps((s) => Math.max(1, s - 1))
      return
    }
    if (currentSlideIdx > 0) {
      setSlideDir("prev")
      setCurrentSlideIdx((i) => i - 1)
    }
  }, [activeDeck, isOutlineOnlyDeck, stepMode, revealedSteps, activeSlide?.layout, currentSlideIdx])

  const canPptPrev = Boolean(
    activeDeck &&
      !isOutlineOnlyDeck &&
      ((stepMode && revealedSteps > 1 && activeSlide?.layout !== "quiz_check") || currentSlideIdx > 0),
  )
  const canPptNext = Boolean(
    activeDeck &&
      activeSlide &&
      !isOutlineOnlyDeck &&
      ((stepMode && revealedSteps < activeMaxSteps) || currentSlideIdx < activeDeck.slides.length - 1),
  )
  const pptSwipe = useSwipePager({
    enabled: Boolean(paneActive && activeDeck && activeSlide && !isOutlineOnlyDeck),
    canPrev: canPptPrev,
    canNext: canPptNext,
    allowMouseDrag: false,
    getDragTarget: (el) => el.querySelector<HTMLElement>(".sn-ppt-slide-transition-frame"),
    maxDragOffset: 110,
    dragFade: 0.14,
    onTurn: (delta) => {
      if (delta > 0) handleAdvance()
      else handleRetreat()
    },
  })

  useEffect(() => {
    if (!paneActive || creatingMode || !activeDeck || isOutlineOnlyDeck) return
    const onKeyDown = (ev: KeyboardEvent) => {
      if (ev.defaultPrevented || ev.isComposing || ev.keyCode === 229) return
      if (ev.key === "Escape" && isFullscreen) {
        ev.preventDefault()
        setIsFullscreen(false)
        return
      }
      if (ev.ctrlKey || ev.metaKey || ev.altKey) return
      const targetEl = ev.target as HTMLElement | null
      const tag = targetEl?.tagName
      if (
        tag === "INPUT" ||
        tag === "TEXTAREA" ||
        tag === "SELECT" ||
        targetEl?.isContentEditable ||
        targetEl?.closest(
          'input, textarea, select, [contenteditable], [role="textbox"], [role="slider"], dialog, [role="dialog"]',
        )
      ) {
        return
      }
      if (
        document.querySelector('dialog[open], [role="dialog"]:not([hidden]):not([aria-hidden="true"])')
      ) {
        return
      }
      const rootEl = stageRef.current
      if (
        rootEl &&
        targetEl &&
        targetEl !== document.body &&
        targetEl !== document.documentElement &&
        !rootEl.contains(targetEl)
      ) {
        return
      }
      if (ev.key === " ") {
        const interactiveTarget = targetEl?.closest("button, a, summary")
        if (interactiveTarget || (window.getSelection()?.toString().trim().length ?? 0) > 0) {
          return
        }
      }
      if (ev.key === "ArrowRight" || ev.key === "PageDown" || ev.key === " ") {
        ev.preventDefault()
        handleAdvance()
      } else if (ev.key === "ArrowLeft" || ev.key === "PageUp") {
        ev.preventDefault()
        handleRetreat()
      }
    }
    window.addEventListener("keydown", onKeyDown)
    return () => window.removeEventListener("keydown", onKeyDown)
  }, [paneActive, creatingMode, activeDeck, isOutlineOnlyDeck, isFullscreen, handleAdvance, handleRetreat])

  const refineJob = forgeJobs?.find((j) => j.target_asset_id === activeDeck?.id && isActiveForgeJob(j))
  const refining = submittingRefine || Boolean(refineJob)

  const buildPayload = (confirmedOutline?: PresentationOutlineItem[] | null) => ({
    title: title.trim() || undefined,
    source_ids: selectedSourceIds,
    output_mode: outputMode,
    purpose,
    density,
    length_preset: confirmedOutline ? ("custom" as PptLengthPreset) : lengthPreset,
    theme,
    slide_count: confirmedOutline
      ? confirmedOutline.length
      : lengthPreset === "custom"
        ? customSlideCount
        : null,
    budget_tier: budgetTier,
    extra_prompt: extraPrompt.trim(),
    allow_free_generation: allowFreeGen,
    focus_weak_points: focusWeakPoints,
    ...(outputMode === "full_deck" && svgVisualMode !== "placeholder" ? { svg_visual_mode: svgVisualMode } : {}),
    outline: confirmedOutline ?? undefined,
    ...modelSelection,
  })

  const needsOutline = outputMode === "full_deck" && confirmOutlineFirst && !outlineDraft
  const selection = useForgeSelection({
    kind: "presentation", notebookId, modelMeta, modelSelection, modelsReady: modelAvailable,
    selectedReadySources, selectedSourceIds, creatingMode, extraPrompt, allowFreeGen,
    rankingHint: [title.trim(), extraPrompt.trim()].filter(Boolean).join(" "),
    busy, setError, setNotice, budgetTier, setBudgetTier, disabled: needsOutline,
    payload: buildPayload(outputMode === "full_deck" ? outlineDraft : null),
  })

  const handlePreviewOutline = async () => {
    if (!modelAvailable) return
    const applyPreview = beginPreview()
    setLoadingOutline(true)
    setError(null)
    setNotice(null)
    try {
      const res = await previewPresentationOutline(notebookId, buildPayload(null))
      if (!applyPreview(res.slides)) {
        setNotice("你已修改或取消草稿，本次生成结果未应用。")
        return
      }
      if (res.title) setTitle(current => current.trim() ? current : res.title)
      setNotice("页序大纲草案已生成，可调整每页标题后点击「确认大纲并生成 PPT」。")
    } catch (err) {
      setError(err instanceof Error ? err.message : "生成 PPT 大纲失败")
    } finally {
      setLoadingOutline(false)
    }
  }

  const handleGenerate = async (confirmedOutline?: PresentationOutlineItem[] | null) => {
    setBusy(true)
    setError(null)
    setNotice(null)
    const isOutline = outputMode === "outline_only"
    try {
      const payload = selection.separate ? await selection.authorize() : buildPayload(confirmedOutline)
      if (!payload) return
      if (onStartForgeJob) {
        const displayTitle = title.trim() || `${notebookTitle} · ${isOutline ? "PPT 深度大纲" : "教学 PPT"}`
        await onStartForgeJob("presentation", displayTitle, payload as unknown as Record<string, unknown>)
        // Queue admission is not a saved deck. Keep the reviewed draft available after failure or cancellation.
        if (!confirmedOutline) setTitle("")
        setNotice(
          isOutline
            ? "已提交至后台深度融合生成 PPT 大纲，完成后可直接审改、复制或导出 .md。"
            : "已提交至后台制作教学 PPT，可在右侧进度栏查看实时状态。",
        )
      } else {
        const created = await createPresentation(notebookId, payload)
        setDecks((prev) => {
          const next = [created, ...prev]
          presCache.set(notebookId, next)
          return next
        })
        setActiveId(created.id)
        setOutlineDraft(null)
        setCreatingMode(false)
        setTitle("")
        onForgeDataChanged?.()
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : isOutline ? "生成深度 PPT 大纲失败" : "生成教学 PPT 失败")
    } finally {
      setBusy(false)
    }
  }

  const handleSwitchTheme = async (nextTheme: PptTheme) => {
    if (!activeDeck || activeDeck.theme === nextTheme) return
    try {
      const updated = await updatePresentationTheme(notebookId, activeDeck.id, nextTheme)
      setDecks((prev) => {
        const next = prev.map((d) => (d.id === updated.id ? updated : d))
        presCache.set(notebookId, next)
        return next
      })
      onForgeDataChanged?.()
    } catch (err) {
      setError(err instanceof Error ? err.message : "切换主题失败")
    }
  }

  const applySavedDeck = (saved: PresentationItem) => {
    setDecks((prev) => {
      const next = prev.map((d) => (d.id === saved.id && d.revision <= saved.revision ? saved : d))
      presCache.set(notebookId, next)
      return next
    })
  }

  const handleSaveOutlineMarkdown = async () => {
    if (!activeDeck || savingOutline) return
    setSavingOutline(true)
    setError(null)
    setNotice(null)
    try {
      const updated = await updatePresentationOutline(notebookId, activeDeck.id, {
        base_revision: activeDeck.revision,
        custom_markdown: outlineEditText,
      })
      applySavedDeck(updated)
      setOutlineEditorMode("preview")
      setNotice("已保存你的大纲修改，导出 .md 与一键复制将原样保留你的修订稿。")
      onForgeDataChanged?.()
    } catch (err) {
      setError(err instanceof Error ? err.message : "保存大纲失败")
    } finally {
      setSavingOutline(false)
    }
  }

  const handleConvertOutlineToDeck = async (chosenTheme: PptTheme) => {
    if (!activeDeck || convertingDeck || !modelAvailable) return
    setConvertDialogOpen(false)
    setConvertingDeck(true)
    setError(null)
    setNotice("正在将大纲转为完整 16:9 可放映教学 PPT…")
    try {
      // Save unsaved edits first if user edited Markdown directly
      let targetRev = activeDeck.revision
      if (outlineEditText.trim() !== (activeDeck.outline_markdown || "").trim()) {
        const saved = await updatePresentationOutline(notebookId, activeDeck.id, {
          base_revision: activeDeck.revision,
          custom_markdown: outlineEditText,
        })
        applySavedDeck(saved)
        targetRev = saved.revision
      }
      const converted = await convertPresentationOutline(notebookId, activeDeck.id, {
        base_revision: targetRev,
        theme: chosenTheme,
        ...modelSelection,
      })
      applySavedDeck(converted)
      setNotice("已成功转为完整教学 PPT，现在可直接放映预览或导出 .pptx / PDF。")
      onForgeDataChanged?.()
    } catch (err) {
      setNotice(null)
      setError(err instanceof Error ? err.message : "转换为完整 PPT 失败")
    } finally {
      setConvertingDeck(false)
    }
  }

  const handleRefine = async () => {
    if (!activeDeck || refining || !modelAvailable || !refineText.trim() || (isOutlineOnlyDeck && (outlineDirty || savingOutline || convertingDeck))) return
    setSubmittingRefine(true)
    setError(null)
    try {
      const payload = {
        instruction: refineText.trim(),
        base_revision: activeDeck.revision,
        ...(!isOutlineOnlyDeck && refineScope === "current" ? { target_slide_index: currentSlideIdx + 1 } : {}),
        ...modelSelection,
      }
      if (onStartForgeJob) {
        await onStartForgeJob("presentation_refine", "", { ...payload, asset_id: activeDeck.id })
        setRefineText((draft) => (draft === refineText ? "" : draft))
        return
      }
      const updated = await refinePresentation(notebookId, activeDeck.id, payload)
      applySavedDeck(updated)
      setRefineText((draft) => (draft === refineText ? "" : draft))
      onForgeDataChanged?.()
    } catch (err) {
      setError(err instanceof Error ? err.message : "修订内容失败")
    } finally {
      setSubmittingRefine(false)
    }
  }

  const handleDelete = async (confirmed: PresentationItem) => {
    setDeleteTarget(null)
    const presId = confirmed.id
    try {
      if (confirmed.notebook_id !== notebookId || confirmed.id !== activeDeck?.id) {
        throw new Error("当前文稿已切换，请刷新后重新确认。")
      }
      await deletePresentation(notebookId, confirmed)
      setDecks((prev) => {
        const next = prev.filter((d) => d.id !== presId)
        presCache.set(notebookId, next)
        if (activeId === presId) {
          setActiveId(next[0]?.id ?? null)
          if (next.length === 0) setCreatingMode(true)
        }
        return next
      })
      onForgeDataChanged?.()
    } catch (err) {
      setError(err instanceof Error ? err.message : "删除失败")
    }
  }

  const triggerDownload = async (format: "pptx" | "pdf" | "md") => {
    if (!activeDeck || exportingFormat) return
    setExportingFormat(format)
    setError(null)
    setNotice(
      format === "md"
        ? "正在导出深度融合 PPT Markdown 大纲…"
        : format === "pptx"
          ? "正在打包原生 16:9 PowerPoint (.pptx)，请稍候…"
          : "正在排版生成 16:9 高清 PDF 讲义…",
    )
    try {
      const fallback =
        format === "md"
          ? `${activeDeck.title || "presentation"}_PPT大纲.md`
          : `${activeDeck.title || "presentation"}.${format}`
      const warning = await downloadForgeFileBlob(presentationExportUrl(notebookId, activeDeck.id, format), fallback)
      if (warning) {
        setNotice(null)
        setError(warning)
        return
      }
      setNotice(
        format === "md"
          ? "已发起保存深度 Markdown 大纲（.md），可直接上传给 AiPPT / Gamma / Kimi 或交给专业 PPT Agent。"
          : format === "pptx"
            ? "已发起保存可编辑 PowerPoint (.pptx)，含页间平滑过渡与逐项渐入动画。"
            : "已发起保存 16:9 高清 PDF 讲义。",
      )
    } catch (err) {
      setNotice(null)
      setError(err instanceof Error ? err.message : "导出失败")
    } finally {
      setExportingFormat(null)
    }
  }

  const handleCopyMarkdown = async () => {
    if (!activeDeck) return
    const text = (outlineEditorMode === "edit" ? outlineEditText : activeDeck.outline_markdown) || ""
    if (!text.trim()) return
    try {
      await navigator.clipboard.writeText(text)
      setCopiedMd(true)
      setNotice("已复制完整 Markdown 大纲，可直接粘贴给专业 PPT Agent / Gamma / Kimi PPT。")
      window.setTimeout(() => setCopiedMd(false), 2200)
    } catch {
      setError("复制失败，请点击「导出 .md」保存文件。")
    }
  }

  const outlineDirty =
    Boolean(activeDeck) && outlineEditText.trim() !== (activeDeck?.outline_markdown || "").trim()

  return (
    <div
      className={`sn-forge-view sn-ppt-view${isFullscreen ? " is-fullscreen" : ""}`}
      data-testid="forge-ppt-view"
      ref={stageRef}
    >
      <ReaderSlot group="manage"><header className="sn-forge-header">
        <div className="sn-forge-header-left">
          <span className="sn-forge-header-icon sn-forge-tone-presentation">
            <Presentation size={16} />
          </span>
          <h2 className="sn-forge-header-title" title={notebookTitle}>教学 PPT</h2>
        </div>
        <div className="sn-forge-header-actions">
          {!focusAssetId && decks.length > 0 && (
            <div className="sn-forge-asset-pills">
              {decks.slice(0, 4).map((d) => {
                const isOl = d.output_mode === "outline_only" || d.config?.output_mode === "outline_only"
                return (
                  <button
                    key={d.id}
                    type="button"
                    className={`sn-forge-pill${!creatingMode && activeId === d.id ? " is-active" : ""}`}
                    onClick={() => {
                      if (onOpenItemInTab) {
                        onOpenItemInTab(d.id, d.title)
                        return
                      }
                      setActiveId(d.id)
                      setCreatingMode(false)
                    }}
                  >
                    <span>{d.title}</span>
                    <span className="sn-mono sn-forge-pill-rev">{isOl ? "大纲" : `${d.slide_count}P`}</span>
                  </button>
                )
              })}
            </div>
          )}
          <ReaderSlot group="new"><Button data-new-only={!activeDeck || undefined}
            type="button"
            size="sm"
            variant={creatingMode ? "secondary" : "default"}
            onClick={() => (focusAssetId && onOpenCreate ? onOpenCreate() : setCreatingMode((v) => !v))}
            data-testid="ppt-new-toggle-btn"
          >
            <Plus size={13} />
            <span>{creatingMode && activeDeck ? "返回当前视图" : "新建 PPT"}</span>
          </Button></ReaderSlot>
        </div>
      </header></ReaderSlot>

      <ForgeNoticeStack>
        {error && (
          <ForgeNoticeBanner
            tone="error"
            message={error}
            onDismiss={() => setError(null)}
          />
        )}
        {notice && (
          <ForgeNoticeBanner
            tone="info"
            message={notice}
            onDismiss={() => setNotice(null)}
          />
        )}
      </ForgeNoticeStack>

      {loading ? (
        <div className="sn-forge-body"><DraftCardSkeleton rows={3} label="正在加载教学 PPT…" /></div>
      ) : creatingMode || !activeDeck ? (
        <div className="sn-forge-body">
          <div className="sn-plan-form sn-forge-form-card">
            <CreationPlan
              kind="slides"
              title={title || notebookTitle}
              summary={lengthPreset === "custom" ? customSlideCount + " 页" : PPT_LENGTH_OPTIONS.find(p => p.value === lengthPreset)?.rangeHint ?? "自动规划"}
              parameters={{
                "输出形态": outputMode === "outline_only" ? "纯内容大纲" : "16:9 完整课件",
                "目标页数": lengthPreset === "custom" ? `${customSlideCount} 页` : (PPT_LENGTH_OPTIONS.find(p => p.value === lengthPreset)?.rangeHint ?? "6–32 页"),
                "复杂 SVG": outputMode === "outline_only" ? "不生成" : svgVisualMode === "auto" ? "独立自动绘制" : "按需一键补全",
                "思考档位": modelSelection.reasoning_effort
                  ? modelSelection.reasoning_effort === "off"
                    ? "已关闭"
                    : modelSelection.reasoning_effort
                  : "跟随模型默认",
                "预计步骤":
                  outputMode === "outline_only"
                    ? "资料融合 → 结构大纲"
                    : svgVisualMode === "auto"
                      ? "规划/逐页正文 → 独立 SVG 绘制"
                      : confirmOutlineFirst
                        ? "预览页序 → 逐页正文"
                        : "直接生成结构化课件",
              }}
            >
              <div className="sn-plan-slide" style={{background:PPT_THEME_OPTIONS.find(p => p.value === theme)?.swatchBg}}>
                <b>{title || notebookTitle}</b><hr/>{PPT_PURPOSE_OPTIONS.find(p => p.value === purpose)?.label}
              </div>
              <p>16:9 · {PPT_THEME_OPTIONS.find(p => p.value === theme)?.label} · {PPT_DENSITY_OPTIONS.find(p => p.value === density)?.label}</p>
              {outlineDraft?.map((slide,i) => <p key={i}>{i+1}. {slide.title}</p>)}
            </CreationPlan>
            <ForgeModelPicker disabled={busy} onChange={handleModelChange} />
            <ForgeSourcePicker compact
                notebookId={notebookId}
                label="内容依据来源"
                sources={sources}
                selectedSourceIds={selectedSourceIds}
                onChange={setSelectedSourceIds}
              />
            {selection.budget}
            <section className="sn-core-option">
            <h3><LayoutTemplate size={17} aria-hidden="true"/>输出模式</h3>
              <div className="sn-ppt-mode-cards" role="radiogroup" aria-label="PPT 输出模式" data-testid="ppt-output-mode-selector">
                <button
                  type="button"
                  role="radio"
                  aria-checked={outputMode === "full_deck"}
                  className={`sn-ppt-mode-card${outputMode === "full_deck" ? " is-active" : ""}`}
                  onClick={() => setOutputMode("full_deck")}
                  data-testid="ppt-mode-full-deck"
                >
                  <div className="sn-ppt-mode-head">
                    <Presentation size={16} />
                    <strong>完整课件</strong>
                  </div>
                  <span>16:9 放映，支持 PPTX、高清 PDF 和 Markdown 导出</span>
                </button>
                <button
                  type="button"
                  role="radio"
                  aria-checked={outputMode === "outline_only"}
                  className={`sn-ppt-mode-card${outputMode === "outline_only" ? " is-active" : ""}`}
                  onClick={() => {
                    setOutputMode("outline_only")
                    setConfirmOutlineFirst(false)
                    setOutlineDraft(null)
                  }}
                  data-testid="ppt-mode-outline-only"
                >
                  <div className="sn-ppt-mode-head">
                    <FileCode2 size={16} />
                    <strong>Markdown 大纲</strong>
                  </div>
                  <span>逐页列出内容、出处与讲稿，不含配色和版式</span>
                </button>
              </div>
            </section>
            <section className="sn-core-option secondary">
            <h3><Settings2 size={17} aria-hidden="true"/>篇幅</h3>
                <div className="sn-forge-field">
                  <span>页数</span>
                  <div className="sn-ppt-length-grid" role="radiogroup" aria-label="篇幅控制">
                    {PPT_LENGTH_OPTIONS.map((opt) => (
                      <button
                        key={opt.value}
                        type="button"
                        role="radio"
                        aria-checked={lengthPreset === opt.value}
                        className={`sn-ppt-length-chip${lengthPreset === opt.value ? " is-active" : ""}`}
                        onClick={() => setLengthPreset(opt.value)}
                        data-testid={`ppt-length-${opt.value}`}
                      >
                        <span>{opt.label}</span>
                        <small className="sn-mono">{opt.rangeHint}</small>
                      </button>
                    ))}
                  </div>
                  {lengthPreset === "custom" && (
                    <div className="sn-ppt-custom-count-row">
                      <NumberStepper
                        value={customSlideCount}
                        onChange={setCustomSlideCount}
                        min={4}
                        max={40}
                        step={1}
                        unit="页"
                        defaultValue={14}
                        ariaLabel="自定义页数"
                      />
                    </div>
                  )}
                </div>
            </section>
            <CustomOptions error={error} preview={outlineDraft} tags={[!!title && "标题",purpose!=="lecture" && "场景",density!=="balanced" && "密度",theme!=="academic_blue" && "配色",allowFreeGen && "自由制作",confirmOutlineFirst && "先看页序",!!extraPrompt && "补充要求",focusWeakPoints && "薄弱点"]}>
              <label className="sn-forge-field">
                <span>演示标题（可选）</span>
                <AutoGrowTextarea
                  className="sn-forge-input"
                  minRows={1}
                  maxRows={2}
                  allowNewlines={false}
                  placeholder={`${notebookTitle} · ${outputMode === "outline_only" ? "PPT 深度大纲" : "核心考点精讲"}`}
                  value={title}
                  onChange={(e) => setTitle(e.target.value)}
                />
              </label>

              <div className="sn-forge-field">
                <span>演示场景</span>
                <div className="sn-ppt-preset-grid" role="radiogroup" aria-label="演示场景">
                  {PPT_PURPOSE_OPTIONS.map((opt) => (
                    <button
                      key={opt.value}
                      type="button"
                      role="radio"
                      aria-checked={purpose === opt.value}
                      className={`sn-ppt-preset-chip${purpose === opt.value ? " is-active" : ""}`}
                      onClick={() => setPurpose(opt.value)}
                      data-testid={`ppt-purpose-${opt.value}`}
                    >
                      <strong>{opt.label}</strong>
                      <small>{opt.hint}</small>
                    </button>
                  ))}
                </div>
              </div>
                <div className="sn-forge-field">
                  <span>信息密度</span>
                  <NotchSlider
                    showHint
                    mode="track"
                    ariaLabel="信息密度"
                    value={density}
                    options={PPT_DENSITY_OPTIONS}
                    onChange={setDensity}
                  />
                </div>
              {outputMode === "full_deck" && (
                <>
                  <div className="sn-forge-field" data-testid="ppt-svg-mode-field">
                    <span>复杂 SVG 图示策略（与正文解耦，独立绘制）</span>
                    <div className="sn-forge-seg" role="radiogroup" aria-label="SVG 图示策略">
                      <button
                        type="button"
                        role="radio"
                        aria-checked={svgVisualMode === "placeholder"}
                        className={svgVisualMode === "placeholder" ? "is-active" : ""}
                        onClick={() => setSvgVisualMode("placeholder")}
                        data-testid="ppt-svg-mode-placeholder"
                      >
                        按需一键补全（推荐 · 更快）
                      </button>
                      <button
                        type="button"
                        role="radio"
                        aria-checked={svgVisualMode === "auto"}
                        className={svgVisualMode === "auto" ? "is-active" : ""}
                        onClick={() => setSvgVisualMode("auto")}
                        data-testid="ppt-svg-mode-auto"
                      >
                        自动独立绘制 SVG
                      </button>
                    </div>
                  </div>
                  <div className="sn-forge-field" data-testid="ppt-theme-picker-field">
                    <span>视觉配色主题</span>
                    <div className="sn-ppt-theme-grid">
                      {PPT_THEME_OPTIONS.map((opt) => (
                        <button
                          key={opt.value}
                          type="button"
                          className={`sn-ppt-theme-chip${theme === opt.value ? " is-active" : ""}`}
                          onClick={() => setTheme(opt.value)}
                          data-testid={`ppt-theme-${opt.value}`}
                        >
                          <span
                            className="sn-ppt-theme-swatch"
                            style={{ background: opt.swatchBg, borderColor: opt.swatchAccent }}
                          />
                          <span>{opt.label}</span>
                        </button>
                      ))}
                    </div>
                  </div>
                </>
              )}
            <div className="sn-forge-form-group">
              <div className="sn-forge-group-head">
                <h3 className="sn-forge-group-title">资料依据与个性化要求</h3>
              </div>

              <label className="sn-forge-switch-row">
                <span className="sn-forge-switch-copy">
                  <strong>自由制作（不限课程资料）</strong>
                  <small>无需课程资料，按主题与要求直接生成演示内容</small>
                </span>
                <SettingSwitch
                  checked={allowFreeGen}
                  onChange={(e) => {
                    const next = e.target.checked
                    setAllowFreeGen(next)
                    if (next) setSelectedSourceIds([])
                  }}
                />
              </label>

              {outputMode === "full_deck" && (
                <label className="sn-forge-switch-row" data-testid="ppt-outline-first-toggle">
                  <span className="sn-forge-switch-copy">
                    <strong>先确认页序草案再展开完整 PPT</strong>
                    <small>先预览每页标题与版式，微调后再正式生成</small>
                  </span>
                  <SettingSwitch
                    checked={confirmOutlineFirst}
                    onChange={(e) => {
                      setConfirmOutlineFirst(e.target.checked)
                      if (!e.target.checked) setOutlineDraft(null)
                    }}
                  />
                </label>
              )}

              {outputMode === "full_deck" && outlineDraft && (
                <div className="sn-forge-blueprint-draft" data-testid="ppt-outline-draft">
                  <div className="sn-forge-blueprint-head">
                    <div className="sn-forge-blueprint-title-wrap">
                      <ListChecks size={15} />
                      <strong>页序草案 · 共 {outlineDraft.length} 页</strong>
                    </div>
                    <button
                      type="button"
                      className="sn-forge-link-btn"
                      onClick={() => void handlePreviewOutline()}
                      disabled={loadingOutline || !modelAvailable}
                    >
                      <RefreshCw size={12} /> 重新规划
                    </button>
                  </div>
                  <div className="sn-forge-blueprint-list">
                    {outlineDraft.map((item, idx) => (
                      <div key={idx} className="sn-forge-blueprint-row is-ppt">
                        <span className="sn-mono sn-forge-blueprint-num">P{item.index}</span>
                        <span className="sn-forge-blueprint-sec">{item.layout}</span>
                        <AutoGrowTextarea
                          className="sn-forge-input sn-forge-blueprint-kp"
                          minRows={1}
                          maxRows={3}
                          allowNewlines={false}
                          aria-label={`第 ${idx + 1} 页标题`}
                          maxLength={120}
                          value={item.title}
                          onChange={(e) =>
                            setOutlineDraft((prev) =>
                              prev
                                ? prev.map((x, i) => (i === idx ? { ...x, title: e.target.value } : x))
                                : prev,
                            )
                          }
                        />
                        <span className="sn-forge-blueprint-verify">{item.visual_kind === "none" ? "版式" : item.visual_kind}</span>
                        <button
                          type="button"
                          className="sn-forge-icon-btn"
                          aria-label={`删除第 ${idx + 1} 页`}
                          disabled={outlineDraft.length <= 4}
                          onClick={() =>
                            setOutlineDraft((prev) =>
                              prev
                                ? prev
                                    .filter((_, i) => i !== idx)
                                    .map((x, i) => ({ ...x, index: i + 1 }))
                                : prev,
                            )
                          }
                        >
                          <Trash2 size={13} />
                        </button>
                      </div>
                    ))}
                  </div>
                </div>
              )}

              <label className="sn-forge-field">
                <span>补充要求（可选）</span>
                <textarea
                  rows={2}
                  className="sn-forge-textarea"
                  placeholder={
                    outputMode === "outline_only"
                      ? "例如：重点融合第 3 章的机制对比与公式推导，穿插 2 道随堂快测，每页标注讲义原件出处…"
                      : "例如：重点讲第 3 章的机制对比，穿插 2 道随堂快测…"
                  }
                  value={extraPrompt}
                  onChange={(e) => setExtraPrompt(e.target.value)}
                />
              </label>
            </div>
              <label className="sn-forge-switch-row">
                <span className="sn-forge-switch-copy">
                  <strong>突出本课薄弱考点与易错盲区</strong>
                  <small>自动加大未掌握知识点的讲授与对比篇幅</small>
                </span>
                <SettingSwitch
                  checked={focusWeakPoints}
                  onChange={(e) => setFocusWeakPoints(e.target.checked)}
                />
              </label>
            </CustomOptions>
            {needsOutline ? <small>页序草案采用本地匹配，确认页序后可另选选材模型。</small> : selection.controls}
            <div className="sn-plan-submit sn-forge-form-footer">
              <PlanSummary count={selectedSourceIds.length} free={allowFreeGen} available={modelAvailable}>{lengthPreset === "custom" ? customSlideCount + " 页" : PPT_LENGTH_OPTIONS.find(p => p.value === lengthPreset)?.rangeHint ?? "自动规划"}</PlanSummary>
              <Button
                type="button"
                variant="default"
                disabled={!selection.canSubmit || busy || loadingOutline || !modelAvailable || Boolean(outlineDraft?.some((item) => !item.title.trim()))}
                onClick={() => {
                  if (outputMode === "full_deck" && confirmOutlineFirst && !outlineDraft) {
                    void handlePreviewOutline()
                  } else {
                    void handleGenerate(outputMode === "full_deck" ? outlineDraft : null)
                  }
                }}
                data-testid="ppt-generate-btn"
              >
                <Sparkles size={14} />
                <span>
                  {loadingOutline
                    ? "正在规划页序…"
                    : busy
                      ? "正在提交任务…"
                      : outputMode === "outline_only"
                        ? "生成深度 PPT 大纲"
                        : confirmOutlineFirst && !outlineDraft
                          ? "先规划页序草案"
                          : outlineDraft
                            ? "确认草案并生成 PPT"
                            : "生成教学 PPT"}
                </span>
              </Button>
            </div>
          </div>
        </div>
      ) : isOutlineOnlyDeck ? (
        /* DEDICATED OUTLINE REVIEW & EDIT STUDIO */
        <div className="sn-forge-body sn-ppt-outline-studio" data-testid="ppt-outline-studio">
          <ReaderSlot group="read"><div className="sn-forge-paper-meta">
            <div className="sn-forge-paper-badges">
              <Badge variant="accent">PPT 深度大纲</Badge>
              <Badge variant="secondary" className="sn-mono">
                {activeDeck.slide_count} 页 · v{activeDeck.revision}
              </Badge>
              {outlineDirty && <Badge variant="outline">有未保存修改</Badge>}
            </div>

            <div className="sn-forge-paper-ops">
              <div className="sn-forge-seg" role="tablist" aria-label="大纲审阅模式">
                <button
                  type="button"
                  role="tab"
                  aria-selected={outlineEditorMode === "preview"}
                  className={`sn-forge-seg-btn${outlineEditorMode === "preview" ? " is-active" : ""}`}
                  onClick={() => setOutlineEditorMode("preview")}
                  data-testid="ppt-outline-tab-preview"
                >
                  <Eye size={13} /> 阅读审阅
                </button>
                <button
                  type="button"
                  role="tab"
                  aria-selected={outlineEditorMode === "edit"}
                  className={`sn-forge-seg-btn${outlineEditorMode === "edit" ? " is-active" : ""}`}
                  onClick={() => setOutlineEditorMode("edit")}
                  data-testid="ppt-outline-tab-edit"
                >
                  <Edit3 size={13} /> Markdown 直编
                </button>
              </div>

              {outlineEditorMode === "edit" && (
                <Button
                  type="button"
                  size="sm"
                  variant="default"
                  disabled={savingOutline || convertingDeck || refining || !outlineDirty}
                  onClick={() => void handleSaveOutlineMarkdown()}
                  data-testid="ppt-outline-save-btn"
                >
                  {savingOutline ? <Loader2 size={13} className="sn-spin" /> : <Save size={13} />}
                  <span>{savingOutline ? "保存中…" : "保存修改"}</span>
                </Button>
              )}

              <Button
                type="button"
                size="sm"
                variant="outline"
                onClick={() => void handleCopyMarkdown()}
                data-testid="ppt-outline-copy-btn"
              >
                {copiedMd ? <Check size={13} /> : <Copy size={13} />}
                <span>{copiedMd ? "已复制" : "一键复制"}</span>
              </Button>

              <Button
                type="button"
                size="sm"
                variant="default"
                disabled={Boolean(exportingFormat)}
                onClick={() => void triggerDownload("md")}
                data-exam-export="md"
                data-testid="ppt-outline-export-md-btn"
              >
                {exportingFormat === "md" ? <Loader2 size={13} className="sn-spin" /> : <Download size={13} />}
                <span>导出 .md</span>
              </Button>

              <Button
                type="button"
                size="sm"
                variant="secondary"
                disabled={convertingDeck || savingOutline || refining || !modelAvailable}
                onClick={() => {
                  setConvertTheme(activeDeck.theme)
                  setConvertDialogOpen(true)
                }}
                title="选择本机配色主题，将当前审定的纯内容大纲转为 16:9 完整教学 PPT"
                data-testid="ppt-outline-convert-btn"
              >
                {convertingDeck ? <Loader2 size={13} className="sn-spin" /> : <Wand2 size={13} />}
                <span>{convertingDeck ? "转换中…" : "转为完整 PPT"}</span>
              </Button>

              <ReaderSlot group="manage"><button
                type="button"
                aria-label="删除大纲"
                className="sn-forge-icon-btn is-danger"
                onClick={() => setDeleteTarget(activeDeck)}
              >
                <Trash2 size={14} />
              </button>
              </ReaderSlot>
            </div>
          </div></ReaderSlot>

          <div className="sn-ppt-outline-surface">
            {outlineEditorMode === "edit" ? (
              <div className="sn-ppt-outline-editor-wrap">
                <textarea
                  className="sn-ppt-outline-textarea sn-mono"
                  readOnly={savingOutline || convertingDeck || refining}
                  value={outlineEditText}
                  onChange={(e) => setOutlineEditText(e.target.value)}
                  aria-label="编辑 PPT Markdown 大纲"
                  data-testid="ppt-outline-textarea"
                />
              </div>
            ) : (
              <div className="sn-ppt-outline-preview-wrap" data-testid="ppt-outline-preview">
                <RichMarkdownDocument content={activeDeck.outline_markdown || ""} />
              </div>
            )}
          </div>

          <ReaderSlot group="edit"><div className="sn-forge-refine-bar">
            <div className="sn-ppt-refine-top">
              <ForgeModelPicker compact disabled={refining} onChange={handleModelChange} />
              <span className="sn-ppt-outline-refine-hint">
                {outlineDirty ? "请先保存大纲修改，再进行 AI 精修。" : "AI 将结合课程原件与当前大纲（含你手动保存的修改）重新融合精修"}
              </span>
            </div>
            <div className="sn-forge-refine-input-row">
              <AutoGrowTextarea
                className="sn-forge-input"
                minRows={1}
                maxRows={4}
                submitOnEnter
                onSubmit={() => {
                  if (!refining && !savingOutline && !convertingDeck && !outlineDirty && modelAvailable && refineText.trim()) {
                    void handleRefine()
                  }
                }}
                placeholder="输入大纲修订指令（如：第 4 页补充讲义里的索引对比表、把公式推导写得更细致、整体精简到 12 页）…"
                value={refineText}
                onChange={(e) => setRefineText(e.target.value)}
              />
              <Button
                type="button"
                size="sm"
                variant="default"
                disabled={refining || savingOutline || convertingDeck || outlineDirty || !modelAvailable || !refineText.trim()}
                onClick={() => void handleRefine()}
              >
                {refining ? <RefreshCw size={13} className="sn-spin" /> : <Send size={13} />}
                <span>{refining ? "精修中…" : "AI 精修大纲"}</span>
              </Button>
            </div>
          </div></ReaderSlot>
        </div>
      ) : (
        /* FULL 16:9 PLAYABLE PRESENTATION STAGE */
        <div className="sn-forge-body sn-ppt-player-body">
          <ReaderSlot group="read"><div className="sn-forge-paper-meta">
            <div className="sn-forge-paper-badges">
              <Badge variant="accent">{activeDeck.title}</Badge>
              <Badge variant="secondary" className="sn-mono">
                {activeDeck.slide_count} 页 · v{activeDeck.revision}
              </Badge>
              <SelectDropdown<PptTheme>
                ariaLabel="切换 PPT 配色主题"
                size="compact"
                width="auto"
                className="sn-ppt-theme-select"
                options={PPT_THEME_OPTIONS.map((t) => ({
                  value: t.value,
                  label: `主题：${t.label}`,
                }))}
                value={activeDeck.theme}
                onChange={(val) => void handleSwitchTheme(val)}
              />
            </div>

            <div className="sn-forge-paper-ops">
              <Button
                type="button"
                size="sm"
                variant={stepMode ? "secondary" : "outline"}
                onClick={() => {
                  setStepMode((v) => {
                    const next = !v
                    if (next && activeSlide) {
                      setRevealedSteps(activeSlide.layout === "quiz_check" ? Math.min(4, activeSlide.quiz?.options?.length ?? 0) : 1)
                    }
                    return next
                  })
                }}
                title="切换逐步渐入放映动画 / 一次全显浏览"
                data-testid="ppt-step-mode-toggle"
              >
                {stepMode ? <Play size={13} /> : <Layers size={13} />}
                <span>{stepMode ? "逐步动画" : "全显浏览"}</span>
              </Button>
              <Button
                type="button"
                size="sm"
                variant="outline"
                onClick={() => setShowNotes((v) => !v)}
              >
                <StickyNote size={13} />
                <span>{showNotes ? "隐藏备注" : "演讲备注"}</span>
              </Button>
              <Button
                type="button"
                size="sm"
                variant="outline"
                data-testid="ppt-fullscreen"
                onClick={() => setIsFullscreen((v) => !v)}
              >
                {isFullscreen ? <Minimize2 size={13} /> : <Maximize2 size={13} />}
                <span>{isFullscreen ? "退出全屏" : "全屏放映"}</span>
              </Button>
              {isFullscreen && <SlideOrientation/>}
              <ReaderSlot group="manage"><SplitActionButton
                variant="default"
                size="sm"
                label={
                  exportingFormat === "pptx"
                    ? "导出中…"
                    : exportingFormat === "pdf"
                      ? "生成 PDF…"
                      : exportingFormat === "md"
                        ? "导出大纲…"
                        : "导出 .pptx"
                }
                doneLabel="已发起保存"
                icon={exportingFormat ? <Loader2 size={13} className="sn-spin" /> : <Download size={13} />}
                disabled={Boolean(exportingFormat)}
                menuAriaLabel="选择 PPT 导出格式"
                onPrimaryClick={() => void triggerDownload("pptx")}
                menuItems={[
                  {
                    id: "export-pptx",
                    label: "可编辑 PowerPoint (.pptx · 含原生动画)",
                    icon: <Presentation size={13} />,
                    onSelect: () => void triggerDownload("pptx"),
                  },
                  {
                    id: "export-pdf",
                    exportFormat: "pdf",
                    label: "高清 16:9 PDF 讲义版",
                    icon: <FileText size={13} />,
                    onSelect: () => void triggerDownload("pdf"),
                  },
                  {
                    id: "export-md",
                    exportFormat: "md",
                    label: "导出深度 Markdown 大纲 (.md · 交给专业 PPT Agent)",
                    icon: <FileCode2 size={13} />,
                    onSelect: () => void triggerDownload("md"),
                  },
                  {
                    id: "copy-md",
                    label: "一键复制完整 Markdown 大纲",
                    icon: <Copy size={13} />,
                    onSelect: () => void handleCopyMarkdown(),
                  },
                ]}
              /></ReaderSlot>
              <ReaderSlot group="manage"><button
                type="button"
                aria-label="删除 PPT"
                className="sn-forge-icon-btn is-danger"
                onClick={() => setDeleteTarget(activeDeck)}
              >
                <Trash2 size={14} />
              </button>
              </ReaderSlot>
            </div>
          </div></ReaderSlot>

          <div className="sn-ppt-stage-layout">
            <ReaderSlot group="read"><ReaderSubpage label="浏览幻灯片"><aside className="sn-ppt-thumb-rail" aria-label="幻灯片缩略预览列表">
              {activeDeck.slides.map((s, idx) => (
                <button
                  key={`${activeDeck.id}-${s.index}`}
                  type="button"
                  className={`sn-ppt-mini-thumb${idx === currentSlideIdx ? " is-active" : ""}`}
                  onClick={() => {
                    if (idx !== currentSlideIdx) setSlideDir(idx > currentSlideIdx ? "next" : "prev")
                    setCurrentSlideIdx(idx)
                  }}
                  title={`${idx + 1}. ${s.title}`}
                >
                  <div className="sn-ppt-mini-preview-box">
                    {paneActive && <ScaledSlideViewport>
                      <SlideStageCanvas
                        slide={s}
                        theme={activeDeck.theme}
                        deckTitle={activeDeck.title}
                        slideIdx={idx}
                        totalSlides={activeDeck.slides.length}
                        thumbnail
                      />
                    </ScaledSlideViewport>}
                    <span className="sn-ppt-mini-badge sn-mono">{idx + 1}</span>
                  </div>
                  <span className="sn-ppt-mini-label">{s.title}</span>
                </button>
              ))}
            </aside></ReaderSubpage></ReaderSlot>

            <div ref={pptSwipe.ref} className="sn-ppt-stage-main">
              {paneActive && activeSlide && (
                <div
                  key={`${activeDeck.id}-${currentSlideIdx}`}
                  ref={documentPinch}
                  className="sn-ppt-slide-transition-frame"
                  data-slide-dir={slideDir ?? undefined}
                >
                  <ScaledSlideViewport
                    interactive
                    onStageClick={() => {
                      if (pptSwipe.isClickSuppressed()) return
                      handleAdvance()
                    }}
                  >
                    <SlideStageCanvas
                      slide={activeSlide}
                      theme={activeDeck.theme}
                      deckTitle={activeDeck.title}
                      slideIdx={currentSlideIdx}
                      totalSlides={activeDeck.slides.length}
                      stepMode={stepMode}
                      revealedSteps={revealedSteps}
                      quizRevealed={quizRevealed}
                      onToggleQuizReveal={() => {
                        if (stepMode) setRevealedSteps(activeMaxSteps)
                        else setQuizRevealed(true)
                      }}
                      generatingSvg={generatingSvgSlide === activeSlidePosition + 1}
                      onGenerateSvg={async () => {
                        if (!activeDeck || generatingSvgSlide !== null) return
                        const page = activeSlidePosition + 1
                        setGeneratingSvgSlide(page)
                        setError(null)
                        try {
                          const updated = await generatePresentationSlideVisual(
                            notebookId,
                            activeDeck.id,
                            page,
                            {
                              ...modelSelection,
                              intent: "fill",
                              base_revision: activeDeck.revision,
                              visual_id: activeSlide.visual_id,
                              expected_status: activeSlide.visual_status,
                            },
                          )
                          applySavedDeck(updated)
                          onForgeDataChanged?.()
                          setNotice(`第 ${page} 页 SVG 矢量图示已独立绘制并挂回。`)
                        } catch (err) {
                          setError(err instanceof Error ? err.message : "生成 SVG 图示失败")
                        } finally {
                          setGeneratingSvgSlide(null)
                        }
                      }}
                    />
                  </ScaledSlideViewport>
                </div>
              )}

              {activeSlide && <details className="fusion-slide" key={currentSlideIdx}>
                <summary>本页要点 · {activeSlide.title}</summary>
                <SafeMarkdownContent content={[
                  activeSlide.subtitle,...activeSlide.bullets,
                  ...(activeSlide.cards??[]).flatMap(c=>[c.title,c.body,...(c.points??[])]),
                  ...(activeSlide.steps??[]).map(s=>s.title+" "+s.detail),
                  ...(activeSlide.metrics??[]).map(m=>m.label+" "+m.value+" "+m.detail),
                  ...[activeSlide.left_column,activeSlide.right_column].flatMap(c=>c?[c.heading,...c.points]:[]),
                  activeSlide.takeaway,
                ].filter(Boolean).join("\n\n")}/>
              </details>}
              <div className="sn-ppt-nav-bar">
                <Button
                  type="button"
                  size="sm"
                  variant="outline"
                  disabled={currentSlideIdx <= 0 && (!stepMode || revealedSteps <= 1)}
                  onClick={handleRetreat}
                >
                  <ChevronLeft size={14} /> 上一步
                </Button>
                <span className="sn-mono sn-ppt-nav-counter">
                  第 {currentSlideIdx + 1} / {activeDeck.slides.length} 页
                  {stepMode && activeMaxSteps > 1 && (
                    <span className="sn-ppt-step-pill-hint">
                      · 动画 {Math.min(revealedSteps, activeMaxSteps)}/{activeMaxSteps}
                    </span>
                  )}
                </span>
                <Button
                  type="button"
                  size="sm"
                  variant="outline"
                  disabled={currentSlideIdx >= activeDeck.slides.length - 1 && (!stepMode || revealedSteps >= activeMaxSteps)}
                  onClick={handleAdvance}
                >
                  {stepMode && revealedSteps < activeMaxSteps ? "下一动画" : "下一页"} <ChevronRight size={14} />
                </Button>
                {stepMode && revealedSteps < activeMaxSteps && (
                  <button
                    type="button"
                    className="sn-forge-link-btn"
                    onClick={() => setRevealedSteps(activeMaxSteps)}
                  >
                    本页全显
                  </button>
                )}
              </div>

              {showNotes && activeSlide?.speaker_notes && (
                <ReaderSlot group="read"><div className="sn-ppt-notes-box" data-testid="ppt-speaker-notes">
                  <strong>演讲者备注：</strong>
                  <span>{activeSlide.speaker_notes}</span>
                  {activeSlide.source_refs && activeSlide.source_refs.length > 0 && (
                    <div className="sn-ppt-notes-refs">
                      <strong>资料溯源：</strong>
                      <span>{activeSlide.source_refs.join(" ｜ ")}</span>
                    </div>
                  )}
                </div></ReaderSlot>
              )}
            </div>
          </div>

          {(!isFullscreen || touchReader) && (
            <ReaderSlot group="edit"><div className="sn-forge-refine-bar">
              <div className="sn-ppt-refine-top">
                <ForgeModelPicker compact disabled={refining} onChange={handleModelChange} />
                <div className="sn-forge-seg sn-ppt-refine-scope" role="radiogroup" aria-label="修订范围">
                  <button
                    type="button"
                    className={`sn-forge-seg-btn${refineScope === "current" ? " is-active" : ""}`}
                    onClick={() => setRefineScope("current")}
                  >
                    仅改第 {currentSlideIdx + 1} 页
                  </button>
                  <button
                    type="button"
                    className={`sn-forge-seg-btn${refineScope === "deck" ? " is-active" : ""}`}
                    onClick={() => setRefineScope("deck")}
                  >
                    修订整套 PPT
                  </button>
                </div>
              </div>
              <div className="sn-forge-refine-input-row">
                <AutoGrowTextarea
                  className="sn-forge-input"
                  minRows={1}
                  maxRows={4}
                  submitOnEnter
                  onSubmit={() => {
                    if (!refining && modelAvailable && refineText.trim()) {
                      void handleRefine()
                    }
                  }}
                  placeholder={
                    refineScope === "current"
                      ? `输入第 ${currentSlideIdx + 1} 页的局部调整指令（如：改成三段卡片 / 换成里程碑步骤 / 加随堂快测）…`
                      : "输入整套 PPT 的修订指令（如：增加一页对比矩阵、精简文字密度）…"
                  }
                  value={refineText}
                  onChange={(e) => setRefineText(e.target.value)}
                />
                <Button
                  type="button"
                  size="sm"
                  variant="default"
                  disabled={refining || !modelAvailable || !refineText.trim()}
                  onClick={() => void handleRefine()}
                >
                  {refining ? <RefreshCw size={13} className="sn-spin" /> : <Send size={13} />}
                  <span>{refining ? "修订中…" : refineScope === "current" ? `修订第 ${currentSlideIdx + 1} 页` : "修订整套 PPT"}</span>
                </Button>
              </div>
            </div></ReaderSlot>
          )}
        </div>
      )}
      {deleteTarget && (
        <ForgeActionDialog title="删除成果" onClose={() => setDeleteTarget(null)}>
          <p>确定删除《{deleteTarget.title}》v{deleteTarget.revision}？删除后无法撤销。</p>
          <div className="sn-forge-action-buttons">
            <Button type="button" variant="outline" onClick={() => setDeleteTarget(null)}>取消</Button>
            <Button type="button" variant="destructive" onClick={() => void handleDelete(deleteTarget)}>确认删除</Button>
          </div>
        </ForgeActionDialog>
      )}
      {convertDialogOpen && activeDeck && (
        <ForgeActionDialog
          title="选择本机 PPT 配色主题"
          onClose={() => {
            if (!convertingDeck) setConvertDialogOpen(false)
          }}
        >
          <p className="sn-forge-field-hint" style={{ margin: 0 }}>
            当前纯内容大纲不含视觉配色约束。请选择一套本机演示主题，将其转为可放映和导出 .pptx / PDF 的完整课件：
          </p>
          <div className="sn-ppt-theme-grid" style={{ marginTop: 10 }}>
            {PPT_THEME_OPTIONS.map((opt) => (
              <button
                key={opt.value}
                type="button"
                className={`sn-ppt-theme-chip${convertTheme === opt.value ? " is-active" : ""}`}
                onClick={() => setConvertTheme(opt.value)}
                data-testid={`ppt-convert-theme-${opt.value}`}
              >
                <span
                  className="sn-ppt-theme-swatch"
                  style={{ background: opt.swatchBg, borderColor: opt.swatchAccent }}
                />
                <span>{opt.label}</span>
              </button>
            ))}
          </div>
          <div className="sn-forge-action-buttons" style={{ marginTop: 14 }}>
            <Button
              type="button"
              variant="outline"
              disabled={convertingDeck}
              onClick={() => setConvertDialogOpen(false)}
            >
              取消
            </Button>
            <Button
              type="button"
              disabled={convertingDeck || !modelAvailable}
              onClick={() => void handleConvertOutlineToDeck(convertTheme)}
              data-testid="ppt-convert-confirm-btn"
            >
              <Wand2 size={13} />
              <span>确认并转为完整 PPT</span>
            </Button>
          </div>
        </ForgeActionDialog>
      )}
    </div>
  )
}

function SlideOrientation() {
  const [locked,setLocked] = useState(false)
  const [hint,setHint] = useState("")
  const active = useRef(false)
  const ownsLock = useRef(false)
  useEffect(()=>{
    active.current=true
    return ()=>{
      active.current=false
      if (ownsLock.current) screen.orientation.unlock()
    }
  },[])
  if (typeof screen.orientation?.lock !== "function") return <span className="fusion-direction">请使用系统旋转</span>
  return <span className="fusion-direction">
    <button type="button" className="sn-btn" onClick={async()=>{
      try {
        if (locked) screen.orientation.unlock()
        else {
          await screen.orientation.lock("landscape")
          if (!active.current) {screen.orientation.unlock();return}
        }
        ownsLock.current=!locked
        setLocked(!locked)
        setHint("")
      } catch {setHint("浏览器未允许，请使用系统旋转。")}
    }}>{locked?"取消横屏锁定":"尝试锁定横屏"}</button>
    <span role="status">{hint}</span>
  </span>
}
