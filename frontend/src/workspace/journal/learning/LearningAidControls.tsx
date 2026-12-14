import { useEffect, useId, useState } from "react"
import type { ProviderName } from "../types"
import {
  areLearningAidPreferencesEqual,
  DEFAULT_LEARNING_AID_PREFERENCES,
  LEARNING_AID_KINDS,
  LEARNING_AID_META,
  LEARNING_AID_MODES,
  loadLearningAidPreferences,
  saveLearningAidPreferences,
  subscribeLearningAidPreferences,
} from "./learningAidPreferences"
import type {
  LearningAidKind,
  LearningAidMode,
  LearningAidPreferences,
} from "./types"
import "./learning.css"

export interface LearningAidComposerControlsProps {
  savedDefaults: LearningAidPreferences
  effectiveModes: LearningAidPreferences
  manualTriggers: ReadonlySet<LearningAidKind>
  disabled?: boolean
  provider: ProviderName
  panelOpen: boolean
  embedded?: boolean
  onTogglePanel: () => void
  onToggleManualTrigger: (kind: LearningAidKind) => void
  onChangeConversationMode: (
    kind: LearningAidKind,
    mode: LearningAidMode,
  ) => void
  onResetConversationModes: () => void
  onSaveAsDefault: () => void
}

export function LearningAidComposerControls({
  savedDefaults,
  effectiveModes,
  manualTriggers,
  disabled = false,
  provider,
  panelOpen,
  embedded = false,
  onTogglePanel,
  onToggleManualTrigger,
  onChangeConversationMode,
  onResetConversationModes,
  onSaveAsDefault,
}: LearningAidComposerControlsProps) {
  const panelId = useId()
  const [savedNotice, setSavedNotice] = useState(false)

  useEffect(() => {
    if (!savedNotice) return
    const timer = window.setTimeout(() => setSavedNotice(false), 2000)
    return () => window.clearTimeout(timer)
  }, [savedNotice])

  const hasOverride = !areLearningAidPreferencesEqual(
    effectiveModes,
    savedDefaults,
  )
  const allDisabled = LEARNING_AID_KINDS.every(
    (k) => effectiveModes[k] === "disabled",
  )

  const showConfigPanel = embedded ? true : panelOpen

  return (
    <div className={`sn-learning-composer-wrap${embedded ? " is-embedded" : ""}`}>
      <div className="sn-learning-composer-bar">
        {!embedded && (
          <button
            type="button"
            className={`sn-learning-panel-toggle${panelOpen ? " is-open" : ""}`}
            aria-expanded={panelOpen}
            aria-controls={panelId}
            disabled={disabled}
            onClick={onTogglePanel}
          >
            <span>学习辅助</span>
            {hasOverride && (
              <span className="sn-learning-override-dot" title="当前会话已临时调整">
                临时
              </span>
            )}
          </button>
        )}

        {allDisabled ? (
          <span className="sn-journal-status" data-learning-summary="disabled">
            已关闭
          </span>
        ) : (
          <div
            className="sn-learning-quick-chips"
            role="group"
            aria-label="本次提问学习辅助触发"
          >
            {LEARNING_AID_KINDS.map((kind) => {
              const mode = effectiveModes[kind]
              if (mode === "disabled") return null
              const meta = LEARNING_AID_META[kind]
              if (mode === "auto") {
                return (
                  <button
                    key={kind}
                    type="button"
                    className="sn-learning-chip is-auto"
                    disabled={disabled}
                    data-aid-auto={kind}
                    title={`${meta.label}当前为自动模式`}
                    onClick={embedded ? undefined : onTogglePanel}
                  >
                    <span>{meta.shortLabel}</span>
                    <span className="sn-learning-chip-state">自动</span>
                  </button>
                )
              }
              const armed = manualTriggers.has(kind)
              return (
                <button
                  key={kind}
                  type="button"
                  className={`sn-learning-chip${armed ? " is-armed" : ""}`}
                  aria-pressed={armed}
                  disabled={disabled}
                  data-aid-trigger={kind}
                  title={
                    armed
                      ? `本次发送将请求${meta.label}（发送后重置）`
                      : `点击为下次发送附带${meta.label}`
                  }
                  onClick={() => onToggleManualTrigger(kind)}
                >
                  <span className="sn-learning-chip-icon" aria-hidden="true">
                    {armed ? "✓" : "+"}
                  </span>
                  <span>{meta.shortLabel}</span>
                </button>
              )
            })}
          </div>
        )}
      </div>

      {showConfigPanel && (
        <div
          id={panelId}
          className="sn-learning-aids-panel"
          role="region"
          aria-label="本会话学习辅助设置"
        >
          <div className="sn-learning-aids-panel-head">
            <span className="sn-learning-aids-panel-title">
              <span>本次会话学习辅助</span>
              {hasOverride && (
                <span className="sn-learning-override-dot" title="当前会话已临时调整">
                  临时
                </span>
              )}
            </span>
            <div className="sn-learning-aids-panel-actions">
              {savedNotice && (
                <span className="sn-learning-saved-hint" role="status">
                  已存为默认
                </span>
              )}
              {hasOverride && (
                <button
                  type="button"
                  className="sn-journal-link-action"
                  disabled={disabled}
                  onClick={onResetConversationModes}
                >
                  恢复默认
                </button>
              )}
              <button
                type="button"
                className="sn-journal-link-action"
                disabled={disabled || !hasOverride}
                onClick={() => {
                  onSaveAsDefault()
                  setSavedNotice(true)
                }}
              >
                保存为默认
              </button>
            </div>
          </div>

          <div className="sn-learning-mode-rows">
            {LEARNING_AID_KINDS.map((kind) => {
              const meta = LEARNING_AID_META[kind]
              const current = effectiveModes[kind]
              return (
                <div key={kind} className="sn-learning-mode-row">
                  <span className="sn-learning-mode-name">{meta.label}</span>
                  <div
                    className="sn-journal-mode-group"
                    role="radiogroup"
                    aria-label={`${meta.label}模式`}
                  >
                    {LEARNING_AID_MODES.map((opt) => {
                      const checked = current === opt.id
                      return (
                        <button
                          key={opt.id}
                          type="button"
                          role="radio"
                          aria-checked={checked}
                          disabled={disabled}
                          className={`sn-journal-mode-btn${
                            checked ? " is-active" : ""
                          }`}
                          onClick={() => onChangeConversationMode(kind, opt.id)}
                        >
                          {opt.label}
                        </button>
                      )
                    })}
                  </div>
                </div>
              )
            })}
          </div>

          {provider === "offline" && (
            <p className="sn-learning-offline-note">
              学习辅助随「订阅回答」生成，离线演示仅返回原文摘录。
            </p>
          )}
        </div>
      )}
    </div>
  )
}

export function LearningAidSettingsSection() {
  const [prefs, setPrefs] = useState<LearningAidPreferences>(() =>
    loadLearningAidPreferences(),
  )

  useEffect(() => {
    setPrefs(loadLearningAidPreferences())
    return subscribeLearningAidPreferences(() => {
      setPrefs(loadLearningAidPreferences())
    })
  }, [])

  const isDefault = areLearningAidPreferencesEqual(
    prefs,
    DEFAULT_LEARNING_AID_PREFERENCES,
  )

  function handleModeChange(kind: LearningAidKind, mode: LearningAidMode) {
    const next = saveLearningAidPreferences({ ...prefs, [kind]: mode })
    setPrefs(next)
  }

  function handleReset() {
    const next = saveLearningAidPreferences(DEFAULT_LEARNING_AID_PREFERENCES)
    setPrefs(next)
  }

  return (
    <div className="sn-settings-section sn-view-fade">
      <div className="sn-appearance-grid">
        <div className="sn-appearance-row sn-appearance-row-stack">
          <div className="sn-appearance-row-head">
            <span className="sn-appearance-label">默认学习辅助模式</span>
            <button
              type="button"
              className="sn-btn sn-btn-ghost sn-btn-xs"
              disabled={isDefault}
              onClick={handleReset}
            >
              恢复默认
            </button>
          </div>

          <div className="sn-learning-settings-list">
            {LEARNING_AID_KINDS.map((kind) => {
              const meta = LEARNING_AID_META[kind]
              const current = prefs[kind]
              return (
                <div key={kind} className="sn-appearance-row">
                  <span className="sn-appearance-label">{meta.label}</span>
                  <div
                    className="sn-segmented"
                    role="radiogroup"
                    aria-label={`默认${meta.label}模式`}
                  >
                    {LEARNING_AID_MODES.map((opt) => {
                      const active = current === opt.id
                      return (
                        <button
                          key={opt.id}
                          type="button"
                          role="radio"
                          aria-checked={active}
                          className={`sn-segmented-btn${
                            active ? " is-active" : ""
                          }`}
                          onClick={() => handleModeChange(kind, opt.id)}
                        >
                          {opt.label}
                        </button>
                      )
                    })}
                  </div>
                </div>
              )
            })}
          </div>
        </div>
      </div>
    </div>
  )
}
