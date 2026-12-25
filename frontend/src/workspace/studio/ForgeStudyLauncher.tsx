import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react"
import { createPortal } from "react-dom"
import { AutoGrowTextarea } from "../components/AutoGrowTextarea"
import { ChevronDown, MessageSquare, Sparkles } from "lucide-react"
import {
  FORGE_STUDY_TOOLS,
  type ForgeLaunchIntent,
  type ForgeLaunchTarget,
} from "../forge/forgeLaunchIntent"
import type { ConceptNodeType, StudyPathPace } from "./learningProfileApi"

export interface ForgeStudyLauncherProps {
  notebookId: string
  topic: string
  chapterLabel?: string
  nodeType?: ConceptNodeType
  pace?: StudyPathPace
  mistakeCount?: number
  dueFlashcardCount?: number
  compactOnly?: boolean
  triggerLabel?: string
  onLaunchForge?: (intent: Omit<ForgeLaunchIntent, "nonce">) => void
  onAskTutor?: (prompt: string) => void
}

function pickPrimaryAction(props: {
  topic: string
  chapterLabel?: string
  nodeType?: ConceptNodeType
  pace?: StudyPathPace
  mistakeCount?: number
  dueFlashcardCount?: number
}): {
  label: string
  kind: "forge" | "tutor"
  target?: ForgeLaunchTarget
  actionMode?: "create" | "filter"
  prompt: string
  quizTotalCount?: number
} {
  const { topic, chapterLabel, nodeType, pace, mistakeCount = 0, dueFlashcardCount = 0 } = props
  if (mistakeCount > 0) {
    return {
      label: `重练错题 (${mistakeCount})`,
      kind: "forge",
      target: "mistakes",
      actionMode: "filter",
      prompt: topic,
    }
  }
  if (nodeType === "memory" && dueFlashcardCount > 0) {
    return {
      label: `刷到期闪卡 (${dueFlashcardCount})`,
      kind: "forge",
      target: "flashcards",
      actionMode: "filter",
      prompt: topic,
    }
  }
  if (nodeType === "memory") {
    return {
      label: "制卡 / 刷闪卡",
      kind: "forge",
      target: "flashcards",
      actionMode: "create",
      prompt: `请围绕考点「${topic}」${chapterLabel ? `（${chapterLabel}）` : ""}制作重点记忆与挖空闪卡。`,
    }
  }
  if (nodeType === "concept" && pace === "probe_first") {
    return {
      label: "费曼复述快检",
      kind: "tutor",
      prompt: `请对我进行「${topic}」的费曼复述快检：先让我用自己的话解释核心定义与适用边界，不要直接给答案，等我回复后再指出漏洞并追问 1 个易混反例。`,
    }
  }
  if (nodeType === "concept") {
    return {
      label: "生成精讲报告",
      kind: "forge",
      target: "report",
      actionMode: "create",
      prompt: `请围绕「${topic}」${chapterLabel ? `（${chapterLabel}）` : ""}编写一份包含直觉、适用条件、典型例题与易混对比的精讲报告。`,
    }
  }
  return {
    label: "5 题定向测验",
    kind: "forge",
    target: "quiz",
    actionMode: "create",
    quizTotalCount: 5,
    prompt: `请围绕考点「${topic}」${chapterLabel ? `（${chapterLabel}）` : ""}出 5 道高质量定向测验题，重点考查核心概念与常见易错点。`,
  }
}

export function ForgeStudyLauncher({
  notebookId,
  topic,
  chapterLabel,
  nodeType = "concept",
  pace = "probe_first",
  mistakeCount = 0,
  dueFlashcardCount = 0,
  compactOnly = false,
  triggerLabel = "去研习",
  onLaunchForge,
  onAskTutor,
}: ForgeStudyLauncherProps) {
  const [open, setOpen] = useState(false)
  const [customNote, setCustomNote] = useState("")
  const [popoverStyle, setPopoverStyle] = useState<React.CSSProperties>({})
  const wrapRef = useRef<HTMLDivElement | null>(null)
  const triggerRef = useRef<HTMLButtonElement | null>(null)
  const popoverRef = useRef<HTMLDivElement | null>(null)

  const reposition = useCallback(() => {
    const btn = triggerRef.current
    if (!btn) return
    const rect = btn.getBoundingClientRect()
    const popW = Math.min(340, window.innerWidth - 20)
    const popH = popoverRef.current?.offsetHeight || 310
    const spaceBelow = window.innerHeight - rect.bottom - 12
    const openUp = spaceBelow < popH && rect.top > spaceBelow
    const top = openUp
      ? Math.max(10, rect.top - popH - 6)
      : Math.min(window.innerHeight - popH - 10, rect.bottom + 6)
    let left = rect.right - popW
    if (left < 10) left = Math.min(rect.left, window.innerWidth - popW - 10)
    left = Math.max(10, Math.min(left, window.innerWidth - popW - 10))
    setPopoverStyle({
      position: "fixed",
      top: Math.round(top),
      left: Math.round(left),
      width: popW,
      right: "auto",
      bottom: "auto",
      zIndex: 80,
    })
  }, [])

  useLayoutEffect(() => {
    if (!open) return
    reposition()
    const raf = window.requestAnimationFrame(reposition)
    window.addEventListener("resize", reposition)
    window.addEventListener("scroll", reposition, true)
    return () => {
      window.cancelAnimationFrame(raf)
      window.removeEventListener("resize", reposition)
      window.removeEventListener("scroll", reposition, true)
    }
  }, [open, reposition])

  useEffect(() => {
    if (!open) return
    const onDown = (e: MouseEvent) => {
      const target = e.target as Node
      if (
        wrapRef.current &&
        !wrapRef.current.contains(target) &&
        (!popoverRef.current || !popoverRef.current.contains(target))
      ) {
        setOpen(false)
      }
    }
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setOpen(false)
    }
    document.addEventListener("mousedown", onDown)
    document.addEventListener("keydown", onKey)
    return () => {
      document.removeEventListener("mousedown", onDown)
      document.removeEventListener("keydown", onKey)
    }
  }, [open])

  const primary = pickPrimaryAction({
    topic,
    chapterLabel,
    nodeType,
    pace,
    mistakeCount,
    dueFlashcardCount,
  })

  const firePrimary = () => {
    if (primary.kind === "forge" && primary.target && onLaunchForge) {
      onLaunchForge({
        notebookId,
        target: primary.target,
        topic,
        chapterLabel,
        extraPrompt: primary.prompt,
        focusWeakPoints: true,
        actionMode: primary.actionMode ?? "create",
        fromLabel: "来自学情路径",
        ...(primary.quizTotalCount ? { quizTotalCount: primary.quizTotalCount } : {}),
      })
    } else if (onAskTutor) {
      onAskTutor(primary.prompt)
    }
  }

  const fireForgeTool = (tool: (typeof FORGE_STUDY_TOOLS)[number]) => {
    setOpen(false)
    const note = customNote.trim()
    setCustomNote("")
    if (tool.target === "flashcards" && dueFlashcardCount > 0 && !note) {
      onLaunchForge?.({
        notebookId,
        target: "flashcards",
        topic,
        chapterLabel,
        extraPrompt: topic,
        focusWeakPoints: true,
        actionMode: "filter",
        fromLabel: "来自学情路径",
      })
      return
    }
    onLaunchForge?.({
      notebookId,
      target: tool.target,
      topic,
      chapterLabel,
      extraPrompt: tool.buildPrompt(topic, note, chapterLabel),
      focusWeakPoints: true,
      actionMode: tool.actionMode,
      fromLabel: "来自学情路径",
    })
  }

  const fireTutor = (mode: "feynman" | "explain" | "ask") => {
    setOpen(false)
    const note = customNote.trim()
    setCustomNote("")
    const extra = note ? `\n补充要求：${note}` : ""
    if (mode === "feynman") {
      onAskTutor?.(
        `请对我进行「${topic}」的费曼复述快检：先让我用自己的话解释核心定义与适用边界，不要直接给答案，等我回复后再指出漏洞并追问 1 个易混反例。${extra}`,
      )
    } else if (mode === "explain") {
      onAskTutor?.(
        `请结合本课资料，系统精讲「${topic}」${chapterLabel ? `（${chapterLabel}）` : ""}的核心直觉、严格前提条件、典型例题以及常见易混边界。${extra}`,
      )
    } else {
      onAskTutor?.(note ? `关于「${topic}」：${note}` : `请帮我梳理「${topic}」的核心考点与高频考法。`)
    }
  }

  const portalTarget =
    (typeof document !== "undefined" &&
      (wrapRef.current?.closest(".sn-workspace") || document.querySelector(".sn-workspace") || document.body)) ||
    null

  const popoverNode = open ? (
    <div
      ref={popoverRef}
      className="sn-lp-launcher-popover"
      style={popoverStyle}
      role="dialog"
      aria-label={`针对「${topic}」选择研习方式`}
    >
      <div className="sn-lp-launcher-head">
        <strong>🎯 {topic}</strong>
        {chapterLabel && <span className="sn-lp-pill">{chapterLabel}</span>}
      </div>
      <AutoGrowTextarea
        className="sn-lp-input sn-lp-launcher-note"
        minRows={1}
        maxRows={3}
        placeholder="可选：补一句要求，如“只出计算推导 / 难度拉高”…"
        value={customNote}
        onChange={(e) => setCustomNote(e.target.value)}
      />

      <div className="sn-lp-launcher-section-label">
        Forge 研习台（预填参数，确认后生成）
      </div>
      <div className="sn-lp-launcher-grid">
        {FORGE_STUDY_TOOLS.map((tool) => (
          <button
            key={tool.target}
            type="button"
            className="sn-lp-launcher-tile"
            onClick={() => fireForgeTool(tool)}
            data-testid={`launcher-tool-${tool.target}`}
          >
            <span className="sn-lp-launcher-tile-title">{tool.label}</span>
            <span className="sn-lp-launcher-tile-hint">{tool.shortHint}</span>
          </button>
        ))}
      </div>

      {onAskTutor && (
        <>
          <div className="sn-lp-launcher-section-label">
            <MessageSquare size={12} aria-hidden="true" /> AI 伴读对话
          </div>
          <div className="sn-lp-launcher-tutor-row">
            <button
              type="button"
              className="sn-btn sn-btn-ghost sn-btn-sm"
              onClick={() => fireTutor("feynman")}
            >
              费曼快检
            </button>
            <button
              type="button"
              className="sn-btn sn-btn-ghost sn-btn-sm"
              onClick={() => fireTutor("explain")}
            >
              概念精讲
            </button>
            <button
              type="button"
              className="sn-btn sn-btn-ghost sn-btn-sm"
              onClick={() => fireTutor("ask")}
            >
              自由追问
            </button>
          </div>
        </>
      )}
    </div>
  ) : null

  return (
    <div className={`sn-lp-launcher-wrap${open ? " is-open" : ""}`} ref={wrapRef}>
      {!compactOnly && (
        <button
          type="button"
          className="sn-btn sn-btn-primary sn-btn-sm"
          onClick={firePrimary}
          data-testid={`launcher-primary-${topic}`}
        >
          <Sparkles size={13} aria-hidden="true" />
          <span>{primary.label}</span>
        </button>
      )}
      <button
        ref={triggerRef}
        type="button"
        className={`sn-btn sn-btn-secondary sn-btn-sm sn-lp-launcher-trigger${open ? " is-open" : ""}`}
        aria-haspopup="dialog"
        aria-expanded={open}
        onClick={() => setOpen((v) => !v)}
        data-testid={`launcher-menu-${topic}`}
      >
        <span>{triggerLabel}</span>
        <ChevronDown size={13} aria-hidden="true" />
      </button>

      {popoverNode && (portalTarget ? createPortal(popoverNode, portalTarget) : popoverNode)}
    </div>
  )
}
