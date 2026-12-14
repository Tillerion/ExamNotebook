import { IconRefresh } from "../../icons"
import { NotchSlider } from "../../motion"
import type { ProviderName } from "../types"
import type { ModelCatalogItem, ModelCatalogResponse } from "./types"

const EFFORT_LABELS: Record<string, string> = {
  auto: "智能",
  off: "极速直答",
  on: "深度思考",
  none: "无推理",
  minimal: "极简",
  low: "低",
  medium: "中",
  high: "高",
  xhigh: "极高",
  ultra: "最高",
}

export function formatReasoningEffortLabel(effort: string): string {
  return EFFORT_LABELS[effort.toLowerCase()] ?? effort
}

export interface ModelSelectorBarProps {
  provider: ProviderName
  responsesAvailable: boolean
  catalog: ModelCatalogResponse | null
  loadingCatalog: boolean
  conversationDefaultModel: string | null
  conversationDefaultEffort: string | null
  selectedModel: string | null
  selectedEffort: string | null
  savingDefault: boolean
  disabled?: boolean
  variant?: "bar" | "popover"
  onEnsureCatalog: () => void
  onSelectModel: (slug: string) => void
  onSelectEffort: (effort: string) => void
  onSaveAsConversationDefault: () => void
  onResetToConversationDefault: () => void
  onRefreshCatalog: () => void
}

export function ModelSelectorBar({
  provider,
  responsesAvailable,
  catalog,
  loadingCatalog,
  conversationDefaultModel,
  conversationDefaultEffort,
  selectedModel,
  selectedEffort,
  savingDefault,
  disabled = false,
  variant = "bar",
  onEnsureCatalog,
  onSelectModel,
  onSelectEffort,
  onSaveAsConversationDefault,
  onResetToConversationDefault,
  onRefreshCatalog,
}: ModelSelectorBarProps) {
  const models: ModelCatalogItem[] = catalog?.models ?? []
  const activeSlug =
    selectedModel ?? conversationDefaultModel ?? catalog?.default_model ?? models[0]?.slug ?? ""
  const activeEntry = models.find((m) => m.slug === activeSlug) ?? null
  const missingSelectedModel =
    Boolean(activeSlug) && catalog?.available === true && models.length > 0 && activeEntry === null

  const rawEfforts = activeEntry?.reasoning_efforts ?? []
  const availableEfforts =
    rawEfforts.length > 0 ? ["auto", ...rawEfforts.filter((e) => e !== "auto")] : []
  const activeEffort =
    selectedEffort ??
    conversationDefaultEffort ??
    (availableEfforts.includes("auto") ? "auto" : activeEntry?.default_reasoning_effort ?? availableEfforts[0] ?? "")
  const missingSelectedEffort =
    Boolean(activeEffort) &&
    availableEfforts.length > 0 &&
    !availableEfforts.includes(activeEffort)

  const hasPerTurnOverride =
    (selectedModel !== null && selectedModel !== conversationDefaultModel) ||
    (selectedEffort !== null && selectedEffort !== conversationDefaultEffort)

  const canInteractModelSelect =
    !disabled && !loadingCatalog && (responsesAvailable || Boolean(catalog?.available))

  return (
    <div
      className={`sn-model-bar${variant === "popover" ? " is-popover" : ""}`}
      data-testid="model-selector-bar"
      aria-label="模型与推理强度设置"
    >
      <div className="sn-model-bar-group">
        <div className="sn-model-field-row">
          <label className="sn-model-field">
            <span className="sn-model-field-label">模型</span>
            <select
              className="sn-model-select"
              aria-label="选择订阅模型"
              disabled={!canInteractModelSelect}
              value={activeEntry ? activeEntry.slug : ""}
              onFocus={() => {
                if (responsesAvailable && catalog === null && !loadingCatalog) {
                  onEnsureCatalog()
                }
              }}
              onMouseDown={() => {
                if (responsesAvailable && catalog === null && !loadingCatalog) {
                  onEnsureCatalog()
                }
              }}
              onChange={(e) => onSelectModel(e.target.value)}
            >
              {!catalog?.available || models.length === 0 ? (
                <option value="">
                  {loadingCatalog
                    ? "读取模型目录…"
                    : catalog?.status === "unauthorized"
                      ? "未授权订阅账号"
                      : catalog?.status === "error"
                        ? "目录获取失败"
                        : responsesAvailable
                          ? activeSlug
                            ? `${activeSlug}（点击加载目录）`
                            : "账号默认模型（点击加载目录）"
                          : "尚未配置可用模型（请前往设置）"}
                </option>
              ) : (
                <>
                  {missingSelectedModel && (
                    <option value="">{`不可用：${activeSlug}（请重选）`}</option>
                  )}
                  {models.map((item) => (
                    <option key={item.slug} value={item.slug}>
                      {item.display_name}
                      {item.supports_vision ? " · 视觉" : ""}
                    </option>
                  ))}
                </>
              )}
            </select>
          </label>

          <button
            type="button"
            className="sn-model-icon-btn"
            disabled={disabled || loadingCatalog}
            title="刷新当前账号可用模型与推理档位目录（不发起模型生成）"
            aria-label="刷新模型目录"
            onClick={onRefreshCatalog}
          >
            <IconRefresh size={13} />
          </button>
        </div>

        <div className="sn-model-field">
          <span className="sn-model-field-label">推理强度</span>
          {availableEfforts.length === 0 ? (
            <span className="sn-model-field-label" style={{ opacity: 0.65 }}>
              默认
            </span>
          ) : (
            <NotchSlider
              compact
              ariaLabel="选择推理强度"
              disabled={disabled || loadingCatalog || !catalog?.available}
              value={availableEfforts.includes(activeEffort) ? activeEffort : availableEfforts[0]}
              options={availableEfforts.map((eff) => ({
                value: eff,
                label: formatReasoningEffortLabel(eff),
                shortLabel: formatReasoningEffortLabel(eff),
              }))}
              onChange={(eff) => onSelectEffort(eff)}
            />
          )}
        </div>

        {catalog?.available && provider === "responses" && hasPerTurnOverride && (
          <div className="sn-model-override-row">
            <span className="sn-model-override-badge">本轮覆盖</span>
            <div className="sn-model-override-actions">
              <button
                type="button"
                className="sn-journal-link-action"
                disabled={disabled || savingDefault}
                onClick={onSaveAsConversationDefault}
              >
                {savingDefault ? "保存中…" : "设为本会话默认"}
              </button>
              <button
                type="button"
                className="sn-journal-link-action"
                disabled={disabled}
                onClick={onResetToConversationDefault}
              >
                恢复默认
              </button>
            </div>
          </div>
        )}
      </div>

      {(missingSelectedModel || missingSelectedEffort) && (
        <span className="sn-model-warn" role="alert">
          所选模型或推理档位在当前账号目录中不可用，请重新选择后再发送。
        </span>
      )}
    </div>
  )
}
