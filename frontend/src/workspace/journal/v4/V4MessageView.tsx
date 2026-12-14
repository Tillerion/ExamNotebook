import { createStateStore, type Spec } from "@json-render/core"
import { JSONUIProvider, Renderer } from "@json-render/react"
import { memo, useCallback, useEffect, useMemo, useRef } from "react"
import {
  SafeMarkdownContent,
  type CitationDisplayMode,
  type MarkdownCitationRange,
} from "../SafeMarkdownContent"
import type { CitationSnapshot } from "../types"
import { studyCatalog, v4ComputedFunctions } from "./catalog"
import {
  studyRegistry,
  UnknownV4ElementFallback,
  V4EnvContext,
  type V4EnvContextValue,
} from "./registry"
import { parseV4StreamIncremental } from "./streamSegmenter"
import type { V4MessagePart } from "./types"
import { WidgetSandboxFrame } from "./WidgetSandboxFrame"
import "../learning/learning.css"
import "../rich/rich.css"
import "./v4.css"

export interface V4MessageViewProps {
  parts?: readonly V4MessagePart[]
  rawText?: string
  streaming?: boolean
  messageId?: string
  notebookId?: string
  citations?: ReadonlyMap<string, CitationSnapshot>
  citationDisplay?: CitationDisplayMode
  initialUiState?: Record<string, unknown> | null
  onUiStateChange?: (nextState: Record<string, unknown>) => void
  onOpenCitation?: (snapshot: CitationSnapshot) => void
  onAskFollowUp?: (prompt: string) => void
  onSelectClarify?: (payload: { optionId?: string; label: string; prompt: string }) => void
  matchTerms?: readonly string[]
  className?: string
  allowLocalNoteImages?: boolean
  onOpenSourceLink?: (sourceId: string) => void
  citationRange?: MarkdownCitationRange
}

function collectInitialSpecState(
  parts: readonly V4MessagePart[],
  persisted?: Record<string, unknown> | null,
): Record<string, unknown> {
  const merged: Record<string, unknown> = {}
  for (const part of parts) {
    if (part.kind === "spec" && part.spec?.state && typeof part.spec.state === "object") {
      Object.assign(merged, part.spec.state)
    }
  }
  if (persisted && typeof persisted === "object" && !Array.isArray(persisted)) {
    Object.assign(merged, persisted)
  }
  return merged
}

function isRenderableSpec(spec: Spec | null): spec is Spec {
  return Boolean(spec && spec.root && spec.elements && spec.elements[spec.root])
}

const V4MarkdownSegmentMemo = memo(function V4MarkdownSegmentMemo({
  content,
  streaming,
  matchTerms,
  citations,
  citationDisplay = "inline",
  onOpenCitation,
  messageId,
  className,
  allowLocalNoteImages,
  onOpenSourceLink,
  citationRange,
}: {
  content: string
  streaming: boolean
  matchTerms?: readonly string[]
  citations?: ReadonlyMap<string, CitationSnapshot>
  citationDisplay?: CitationDisplayMode
  onOpenCitation?: (snapshot: CitationSnapshot) => void
  messageId?: string
  className?: string
  allowLocalNoteImages?: boolean
  onOpenSourceLink?: (sourceId: string) => void
  citationRange?: MarkdownCitationRange
}) {
  return (
    <SafeMarkdownContent
      content={content}
      streaming={streaming}
      matchTerms={matchTerms}
      citations={citations}
      citationDisplay={citationDisplay}
      onOpenCitation={onOpenCitation}
      messageId={messageId}
      className={className}
      allowLocalNoteImages={allowLocalNoteImages}
      onOpenSourceLink={onOpenSourceLink}
      citationRange={citationRange}
    />
  )
})

const V4SpecSegmentMemo = memo(function V4SpecSegmentMemo({
  spec,
  raw,
  streaming,
  skippedLineCount,
}: {
  spec: Spec | null
  raw?: string
  streaming: boolean
  skippedLineCount: number
}) {
  if (isRenderableSpec(spec)) {
    return (
      <div className="sn-v4-spec-wrap">
        <Renderer
          spec={spec}
          registry={studyRegistry}
          loading={streaming}
          fallback={UnknownV4ElementFallback}
        />
      </div>
    )
  }
  if (streaming) {
    const kb = raw && raw.length > 0 ? `（已生成 ${(raw.length / 1024).toFixed(1)} KB）` : ""
    return (
      <div className="sn-v4-spec-loading" role="status">
        <span className="sn-v4-loading-dot" aria-hidden="true" />
        <span>正在绘制可视化卡片…{kb}</span>
      </div>
    )
  }
  if (skippedLineCount > 0 || (raw && raw.trim())) {
    return (
      <div className="sn-v4-degraded" role="note">
        可视化片段未能完整解析{skippedLineCount > 0 ? `（已安全跳过 ${skippedLineCount} 行）` : ""}，不影响其余内容。
      </div>
    )
  }
  return null
})

export const V4MessageView = memo(function V4MessageView({
  parts: explicitParts,
  rawText,
  streaming = false,
  messageId,
  notebookId,
  citations,
  citationDisplay = "inline",
  initialUiState,
  onUiStateChange,
  onOpenCitation,
  onAskFollowUp,
  onSelectClarify,
  matchTerms,
  className,
  allowLocalNoteImages,
  onOpenSourceLink,
  citationRange,
}: V4MessageViewProps) {
  const parts = useMemo(
    () => explicitParts ?? parseV4StreamIncremental(rawText ?? "", streaming),
    [explicitParts, rawText, streaming],
  )

  const suppressNotifyRef = useRef(false)
  const store = useMemo(
    () => createStateStore(collectInitialSpecState(parts, initialUiState)),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [messageId],
  )

  // Seed newly streamed spec.state defaults without clobbering user interactions or persisted ui_state
  useEffect(() => {
    const current = store.getSnapshot()
    const updates: Record<string, unknown> = {}
    let hasUpdates = false
    for (const part of parts) {
      if (part.kind !== "spec" || !part.spec?.state) continue
      for (const [key, value] of Object.entries(part.spec.state)) {
        if (!(key in current)) {
          updates[`/${key}`] = value
          hasUpdates = true
        }
      }
    }
    if (hasUpdates) {
      suppressNotifyRef.current = true
      try {
        store.update(updates)
      } finally {
        suppressNotifyRef.current = false
      }
    }
  }, [parts, store])

  // Apply late-loaded initialUiState when switching messages or refreshing persisted state
  useEffect(() => {
    if (!initialUiState || typeof initialUiState !== "object") return
    const current = store.getSnapshot()
    const updates: Record<string, unknown> = {}
    let hasUpdates = false
    for (const [key, value] of Object.entries(initialUiState)) {
      if (current[key] !== value) {
        updates[`/${key}`] = value
        hasUpdates = true
      }
    }
    if (hasUpdates) {
      suppressNotifyRef.current = true
      try {
        store.update(updates)
      } finally {
        suppressNotifyRef.current = false
      }
    }
  }, [initialUiState, store])

  const onUiStateChangeRef = useRef(onUiStateChange)
  onUiStateChangeRef.current = onUiStateChange

  useEffect(() => {
    return store.subscribe(() => {
      if (suppressNotifyRef.current) return
      onUiStateChangeRef.current?.(store.getSnapshot())
    })
  }, [store])

  const handleSandboxSaveState = useCallback(
    (widgetId: string, partial: Record<string, unknown>) => {
      const current = store.get(`/widgets/${widgetId}`)
      const next =
        current && typeof current === "object" && !Array.isArray(current)
          ? { ...(current as Record<string, unknown>), ...partial }
          : { ...partial }
      store.set(`/widgets/${widgetId}`, next)
    },
    [store],
  )

  const actionHandlers = useMemo(
    () => ({
      setState: async (params: Record<string, unknown>) => {
        const statePath = typeof params.statePath === "string" ? params.statePath : ""
        if (!statePath) return
        store.set(statePath.startsWith("/") ? statePath : `/${statePath}`, params.value)
      },
      askFollowUp: async (params: Record<string, unknown>) => {
        const prompt = typeof params.prompt === "string" ? params.prompt.trim() : ""
        if (prompt) onAskFollowUp?.(prompt)
      },
      selectClarify: async (params: Record<string, unknown>) => {
        const label = typeof params.label === "string" ? params.label : ""
        const prompt =
          typeof params.prompt === "string" && params.prompt.trim()
            ? params.prompt.trim()
            : label
        const optionId = typeof params.optionId === "string" ? params.optionId : undefined
        if (onSelectClarify) {
          onSelectClarify({ optionId, label, prompt })
        } else if (prompt) {
          onAskFollowUp?.(prompt)
        }
      },
      openCitation: async (params: Record<string, unknown>) => {
        const citId = typeof params.citationId === "string" ? params.citationId : ""
        const snap = citId ? citations?.get(citId) : undefined
        if (snap) onOpenCitation?.(snap)
      },
    }),
    [store, onAskFollowUp, onSelectClarify, onOpenCitation, citations],
  )

  const envValue = useMemo<V4EnvContextValue>(
    () => ({
      notebookId,
      citations,
      citationDisplay,
      onOpenCitation,
      onAskFollowUp,
      onSelectClarify,
    }),
    [notebookId, citations, citationDisplay, onOpenCitation, onAskFollowUp, onSelectClarify],
  )

  // Keep reference to studyCatalog so tree-shaking does not warn unused when prompt/validate used
  void studyCatalog

  const widgetStates = (store.get("/widgets") as Record<string, Record<string, unknown>> | undefined) ?? {}

  return (
    <V4EnvContext.Provider value={envValue}>
      <JSONUIProvider
        store={store}
        registry={studyRegistry}
        functions={v4ComputedFunctions}
        handlers={actionHandlers}
      >
        <div
          className={className ? `sn-v4-message ${className}` : "sn-v4-message"}
          data-v4-streaming={streaming ? "true" : "false"}
        >
          {parts.map((part) => {
            if (part.kind === "markdown") {
              let segCitation: MarkdownCitationRange | undefined
              if (
                citationRange &&
                part.startLine !== undefined &&
                part.endLine !== undefined &&
                citationRange.end >= part.startLine &&
                citationRange.start <= part.endLine
              ) {
                segCitation = {
                  start: Math.max(1, citationRange.start - part.startLine + 1),
                  end: Math.min(
                    part.endLine - part.startLine + 1,
                    citationRange.end - part.startLine + 1,
                  ),
                }
              }
              return (
                <V4MarkdownSegmentMemo
                  key={part.id}
                  content={part.content}
                  streaming={part.streaming}
                  matchTerms={matchTerms}
                  citations={citations}
                  citationDisplay={citationDisplay}
                  onOpenCitation={onOpenCitation}
                  messageId={messageId}
                  allowLocalNoteImages={allowLocalNoteImages}
                  onOpenSourceLink={onOpenSourceLink}
                  citationRange={segCitation}
                />
              )
            }
            if (part.kind === "spec") {
              return (
                <V4SpecSegmentMemo
                  key={part.id}
                  spec={part.spec}
                  raw={part.raw}
                  streaming={part.streaming}
                  skippedLineCount={part.skippedLineCount}
                />
              )
            }
            return (
              <WidgetSandboxFrame
                key={part.id}
                part={part}
                initialState={widgetStates[part.id] ?? {}}
                onSaveState={handleSandboxSaveState}
                onAskFollowUp={onAskFollowUp}
              />
            )
          })}
        </div>
      </JSONUIProvider>
    </V4EnvContext.Provider>
  )
})
