import { useEffect, useRef, useState } from "react"
import { ChevronDown } from "lucide-react"

/**
 * Collapsible AI reasoning block inspired by Meta Astryx Lab `ChatReasoning`
 * (via UI Moments, MIT License).
 * Shows a subtle shimmer label while thinking, live elapsed duration, a one-line
 * summary preview when collapsed, and auto-collapses smoothly once answer text starts.
 */
export interface ChatReasoningBlockProps {
  thinkingText: string
  isStreaming: boolean
  hasAnswerStarted: boolean
  testId?: string
}

export function ChatReasoningBlock({
  thinkingText,
  isStreaming,
  hasAnswerStarted,
  testId = "turn-thinking-live",
}: ChatReasoningBlockProps) {
  const [expanded, setExpanded] = useState(!hasAnswerStarted)
  const userToggledRef = useRef(false)
  const startMsRef = useRef<number>(Date.now())
  const [elapsedSec, setElapsedSec] = useState(0)

  const stillThinking = isStreaming && !hasAnswerStarted

  useEffect(() => {
    if (!stillThinking) return
    const tick = () => {
      setElapsedSec(Math.max(1, Math.round((Date.now() - startMsRef.current) / 1000)))
    }
    tick()
    const timer = window.setInterval(tick, 1000)
    return () => window.clearInterval(timer)
  }, [stillThinking])

  useEffect(() => {
    if (hasAnswerStarted && !userToggledRef.current) {
      setExpanded(false)
    }
  }, [hasAnswerStarted])

  const previewLine = thinkingText.replace(/\s+/g, " ").trim().slice(0, 90)

  return (
    <div
      className={`sn-chat-reasoning${stillThinking ? " is-streaming" : ""}`}
      data-testid={testId}
      data-open={expanded ? "true" : "false"}
    >
      <button
        type="button"
        className="sn-chat-reasoning-trigger"
        aria-expanded={expanded}
        onClick={() => {
          userToggledRef.current = true
          setExpanded((prev) => !prev)
        }}
      >
        <span className="sn-chat-reasoning-label">
          {stillThinking ? "正在深度思考…" : "深度思考过程"}
        </span>
        <span className="sn-chat-reasoning-duration">
          {elapsedSec > 0 ? `${elapsedSec}s · ` : ""}
          {thinkingText.length} 字
        </span>
        {!expanded && previewLine && (
          <span className="sn-chat-reasoning-preview">{previewLine}</span>
        )}
        <ChevronDown
          size={14}
          aria-hidden="true"
          className="sn-chevron-rot"
          data-open={expanded ? "true" : "false"}
          style={{ marginLeft: "auto", flexShrink: 0, opacity: 0.7 }}
        />
      </button>

      <div
        className="sn-disclosure-grid"
        data-open={expanded ? "true" : "false"}
        aria-hidden={!expanded}
      >
        <div className="sn-disclosure-inner">
          <div className="sn-chat-reasoning-body">
            <pre className="sn-chat-reasoning-pre">{thinkingText}</pre>
          </div>
        </div>
      </div>
    </div>
  )
}
