import { ChatSheet } from "../ChatSheet"
import { useId, useState } from "react"
import { NotchSlider } from "../../motion"
import { formatTimestamp } from "../api"
import {
  CONTEXT_TIER_LABELS,
  type ContextTier,
} from "../../settings/learningPersonalizationApi"
import type { ContextUsageResponse } from "./types"

function formatCompactCount(val: number): string {
  if (val >= 1000) {
    return `${(val / 1000).toFixed(1)}k`
  }
  return String(val)
}

export interface ContextUsageControlProps {
  context: ContextUsageResponse | null
  compacting: boolean
  disabled?: boolean
  open?: boolean
  onOpenChange?: (open: boolean) => void
  onCompact: (keepRecentTurns?: number) => void
  onChangeTier?: (tier: ContextTier) => void
  onToggleAutoCompact?: (enabled: boolean) => void
  savingSettings?: boolean
  settingsError?: string | null
}

export function ContextUsageControl({
  context,
  compacting,
  disabled = false,
  open: controlledOpen,
  onOpenChange,
  onCompact,
  onChangeTier,
  onToggleAutoCompact,
  savingSettings = false,
  settingsError,
}: ContextUsageControlProps) {
  const [internalOpen, setInternalOpen] = useState(false)
  const [showSummary, setShowSummary] = useState(false)
  const popoverId = useId()

  const isControlled = controlledOpen !== undefined
  const open = isControlled ? controlledOpen : internalOpen
  const setOpen = (next: boolean) => {
    if (!isControlled) setInternalOpen(next)
    onOpenChange?.(next)
  }

  const ratio = context ? Math.min(1, Math.max(0, context.usage_ratio)) : 0
  const percent = Math.round(ratio * 100)
  const radius = 6.5
  const circumference = 2 * Math.PI * radius
  const dashOffset = circumference * (1 - ratio)

  const toneClass =
    percent >= 85 ? "is-high" : percent >= 60 ? "is-warn" : "is-normal"

  return (
    <div className="sn-context-control" data-testid="context-usage-control">
      <button
        type="button"
        className={`sn-context-pill ${toneClass}${open ? " is-open" : ""}`}
        aria-label={`上下文用量 ${percent}%`}
        aria-expanded={open}
        aria-controls={popoverId}
        title="查看当前会话上下文窗口用量，或执行 /compact 压缩历史上下文"
        onClick={() => setOpen(!open)}
      >
        <svg
          className="sn-context-ring"
          width="15"
          height="15"
          viewBox="0 0 16 16"
          aria-hidden="true"
        >
          <circle
            cx="8"
            cy="8"
            r={radius}
            fill="none"
            stroke="currentColor"
            strokeOpacity="0.22"
            strokeWidth="2"
          />
          <circle
            cx="8"
            cy="8"
            r={radius}
            fill="none"
            stroke="currentColor"
            strokeWidth="2"
            strokeLinecap="round"
            strokeDasharray={circumference}
            strokeDashoffset={dashOffset}
            transform="rotate(-90 8 8)"
          />
        </svg>
        <span className="sn-mono sn-context-pill-text">
          <span className="sn-context-pill-label">上下文 </span>
          {percent}%
        </span>
      </button>

      {open && (
        <ChatSheet dismiss={() => setOpen(false)}
          id={popoverId}
          className="sn-context-popover"
          role="dialog"
          aria-label="上下文窗口用量与压缩"
        >
          <div className="sn-context-popover-head">
            <strong>会话上下文窗口</strong>
            <button
              type="button"
              className="sn-journal-chip-remove"
              aria-label="关闭上下文用量窗口"
              onClick={() => setOpen(false)}
            >
              ×
            </button>
          </div>

          <div className="sn-context-meter-track" aria-hidden="true">
            <div
              className={`sn-context-meter-fill ${toneClass}`}
              style={{ width: `${Math.max(percent > 0 ? 4 : 0, percent)}%` }}
            />
          </div>

          {onChangeTier && (
            <div className="sn-context-tier-row">
              <NotchSlider
                compact
                showHint
                ariaLabel="上下文容量档位"
                disabled={disabled || compacting || savingSettings}
                value={(context?.context_tier ?? "balanced") as ContextTier}
                options={(["balanced", "aggressive", "extreme"] as const).map((tier) => ({
                  value: tier,
                  label: CONTEXT_TIER_LABELS[tier].label,
                  shortLabel: CONTEXT_TIER_LABELS[tier].label,
                  hint: CONTEXT_TIER_LABELS[tier].detail,
                }))}
                onChange={(tier) => onChangeTier(tier)}
              />
            </div>
          )}

          {onToggleAutoCompact && (
            <label className="sn-context-autocompact-row">
              <input
                type="checkbox"
                checked={context?.auto_compact_enabled ?? true}
                disabled={disabled || compacting || savingSettings}
                onChange={(e) => onToggleAutoCompact(e.target.checked)}
              />
              <span>达到 {Math.round((context?.auto_compact_threshold ?? 0.85) * 100)}% 或轮次上限时自动压缩</span>
            </label>
          )}
          {settingsError && <p role="alert">{settingsError}</p>}

          <dl className="sn-context-stats sn-mono">
            <div>
              <dt>当前窗口</dt>
              <dd>
                {context
                  ? `${formatCompactCount(context.context_chars)} / ${formatCompactCount(
                      context.context_budget_chars,
                    )} 字`
                  : "0 / 4.0k 字"}
              </dd>
            </div>
            <div>
              <dt>估算 Token</dt>
              <dd>
                {context
                  ? `≈ ${formatCompactCount(context.estimated_tokens)} / ${formatCompactCount(
                      context.estimated_budget_tokens,
                    )}`
                  : "≈ 0"}
              </dd>
            </div>
            <div>
              <dt>轮次分布</dt>
              <dd>
                {context
                  ? `活跃 ${context.active_turns} · 已压缩 ${context.compacted_turns} · 共 ${context.total_turns}`
                  : "0 轮"}
              </dd>
            </div>
            {context?.last_usage &&
              (context.last_usage.input_tokens !== null ||
                context.last_usage.output_tokens !== null) && (
                <div>
                  <dt>上轮实测</dt>
                  <dd>
                    入 {context.last_usage.input_tokens ?? "-"} / 出{" "}
                    {context.last_usage.output_tokens ?? "-"} tok
                  </dd>
                </div>
              )}
          </dl>

          {context?.latest_compaction && (
            <div className="sn-context-compaction-info">
              <div className="sn-context-compaction-row">
                <span>
                  已压缩至第 {context.latest_compaction.compacted_turn_count} 轮（
                  {formatTimestamp(context.latest_compaction.created_at)}）
                </span>
                <button
                  type="button"
                  className="sn-journal-link-action"
                  onClick={() => setShowSummary((s) => !s)}
                >
                  {showSummary ? "收起摘要" : "查看摘要"}
                </button>
              </div>
              {showSummary && (
                <pre className="sn-context-summary-pre">
                  {context.latest_compaction.summary_text}
                </pre>
              )}
            </div>
          )}

          <div className="sn-context-popover-actions">
            <button
              type="button"
              className="sn-journal-btn sn-journal-btn-primary"
              disabled={disabled || compacting || !context?.can_compact}
              onClick={() => onCompact(1)}
            >
              {compacting ? "正在压缩…" : "/compact 压缩上下文"}
            </button>
            <span className="sn-context-tip">
              也可在输入框直接键入 <code>/compact</code> 执行（本地压缩，不消耗订阅额度）
            </span>
          </div>
        </ChatSheet>
      )}
    </div>
  )
}
