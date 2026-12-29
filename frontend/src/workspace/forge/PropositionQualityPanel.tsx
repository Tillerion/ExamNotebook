import { DIRECTORY_READY } from "./forgeModelCatalog"
import { AutoGrowTextarea } from "../components/AutoGrowTextarea"
import { SelectDropdown, SettingSwitch, type SelectDropdownOption } from "../components"
import { useEffect, useState } from "react"
import { ListChecks, Plus, RefreshCw, ShieldCheck, Trash2, X } from "lucide-react"
import { Button } from "../../components/ui/button"
import {
  FORGE_QUALITY_OPTIONS,
  type BlueprintDifficultyTag,
  type BlueprintItem,
  type BlueprintVerifyKind,
  type ForgeModelsResponse,
  type ForgeModelSelection,
  type ForgeProviderKind,
  type PropositionBlueprint,
  type QualityMode,
} from "./forgeApi"
import { PROVIDER_HUB_CHANGED_EVENT } from "../settings/providerHubApi"
import { getCachedForgeModels, getSharedForgeModels } from "./forgeModelCatalog"

export interface CriticModelOverride {
  critic_provider_kind?: ForgeProviderKind
  critic_provider_id?: string
  critic_recipient_revision?: string
  critic_model?: string
  critic_reasoning_effort?: string
}

type CriticCatalog = ForgeModelsResponse & { automaticChanged?: boolean }

export interface PropositionQualityPanelProps {
  targetKind: "exam_paper" | "quiz"
  qualityMode: QualityMode
  onQualityModeChange: (mode: QualityMode) => void
  confirmBlueprintFirst: boolean
  onConfirmBlueprintFirstChange: (val: boolean) => void
  criticCatalog: CriticCatalog | null
  criticOverride: CriticModelOverride
  onCriticOverrideChange: (val: CriticModelOverride) => void
  blueprintDraft: PropositionBlueprint | null
  onBlueprintDraftChange: (bp: PropositionBlueprint | null) => void
  onRequestBlueprintPreview: () => void
  onConfirmAndGenerate: () => void
  loadingBlueprint: boolean
  modelsReady: boolean
  disabled?: boolean
  testIdPrefix: string
}

const VERIFY_KIND_LABELS: Record<BlueprintVerifyKind, string> = {
  none: "概念",
  math: "SymPy 数学",
  python: "Python 沙箱",
  sql: "SQL 沙箱",
}

const DIFFICULTY_TAGS: readonly BlueprintDifficultyTag[] = ["基础", "中等", "压轴"]

export function useCriticCatalog(qualityMode: QualityMode) {
  const [catalog, setCatalog] = useState<CriticCatalog | null>(null)
  useEffect(() => {
    if (qualityMode !== "deep") {
      setCatalog(null)
      return
    }
    let revision = 0
    let initial: string | undefined
    const display = (result: ForgeModelsResponse | null) => {
      if (!result) return setCatalog(null)
      const slot = automaticCritic(result)
      const identity = JSON.stringify([slot?.key, slot?.recipient_revision])
      initial ??= identity
      setCatalog({ ...result, automaticChanged: initial !== identity })
    }
    const load = () => {
      const current = ++revision
      display(getCachedForgeModels())
      void getSharedForgeModels().then(
        result => { if (revision === current) display(result) },
        () => { if (revision === current) setCatalog(null) },
      )
    }
    load()
    window.addEventListener(PROVIDER_HUB_CHANGED_EVENT, load)
    window.addEventListener(DIRECTORY_READY, load)
    return () => {
      revision++
      window.removeEventListener(PROVIDER_HUB_CHANGED_EVENT, load)
      window.removeEventListener(DIRECTORY_READY, load)
    }
  }, [qualityMode])
  return catalog
}

function automaticCritic(catalog: ForgeModelsResponse | null) {
  if (!catalog?.critic_slot_label || !catalog.critic_slot_key) return null
  return catalog.models.find(option => option.key === catalog.critic_slot_key) ?? null
}

function criticKey(criticOverride: CriticModelOverride): string {
  return criticOverride.critic_provider_kind
    ? criticOverride.critic_provider_kind === "codex_siwc"
      ? `codex_siwc::${criticOverride.critic_model ?? ""}`
      : `hub:${criticOverride.critic_provider_id ?? ""}:${criticOverride.critic_model ?? ""}`
    : ""
}

export function isCriticReady(
  mode: QualityMode,
  catalog: CriticCatalog | null,
  override: CriticModelOverride,
): boolean {
  if (mode !== "deep") return true
  if (!catalog?.available) return false
  const key = criticKey(override)
  if (!key) return !catalog.automaticChanged
  return catalog.models.some(option => option.key === key &&
    (option.recipient_revision ?? undefined) === override.critic_recipient_revision)
}

export function buildCriticSelectionPayload(
  override: CriticModelOverride,
  catalog: ForgeModelsResponse | null = null,
  primary?: ForgeModelSelection,
): CriticModelOverride {
  // Keep queued jobs and retries bound to the recipient shown when the user submitted.
  if (!override.critic_provider_kind && !override.critic_provider_id && !override.critic_model) {
    const slot = automaticCritic(catalog)
    if (slot) return {
      critic_provider_kind: slot.provider_kind,
      critic_provider_id: slot.provider_id ?? undefined,
      critic_recipient_revision: slot.recipient_revision ?? undefined,
      critic_model: slot.model_id,
    }
    if (!primary) return {}
    return {
      critic_provider_kind: primary.provider_kind,
      critic_provider_id: primary.provider_id,
      critic_recipient_revision: primary.recipient_revision ?? undefined,
      critic_model: primary.model,
      critic_reasoning_effort: primary.reasoning_effort,
    }
  }
  return {
    critic_provider_kind: override.critic_provider_kind,
    critic_provider_id: override.critic_provider_id,
    critic_recipient_revision: override.critic_recipient_revision ?? undefined,
    critic_model: override.critic_model,
  }
}

export function PropositionQualityPanel({
  targetKind,
  qualityMode,
  onQualityModeChange,
  confirmBlueprintFirst,
  onConfirmBlueprintFirstChange,
  criticCatalog,
  criticOverride,
  onCriticOverrideChange,
  blueprintDraft,
  onBlueprintDraftChange,
  onRequestBlueprintPreview,
  onConfirmAndGenerate,
  loadingBlueprint,
  modelsReady,
  disabled = false,
  testIdPrefix,
}: PropositionQualityPanelProps) {
  const models = criticCatalog?.models ?? []
  const criticSlotLabel = automaticCritic(criticCatalog) ? criticCatalog?.critic_slot_label : null
  const staleCritic = Boolean(criticCatalog) && !isCriticReady(qualityMode, criticCatalog, criticOverride)
  const selectedCriticKey = staleCritic ? "unavailable" : criticKey(criticOverride)

  const currentQualityMeta = FORGE_QUALITY_OPTIONS.find((opt) => opt.mode === qualityMode)

  const handleUpdateItem = (idx: number, patch: Partial<BlueprintItem>) => {
    if (!blueprintDraft) return
    const nextItems = blueprintDraft.items.map((item, i) => (i === idx ? { ...item, ...patch } : item))
    onBlueprintDraftChange({ ...blueprintDraft, items: nextItems })
  }

  const handleRemoveItem = (idx: number) => {
    if (!blueprintDraft || blueprintDraft.items.length <= 1) return
    const nextItems = blueprintDraft.items
      .filter((_, i) => i !== idx)
      .map((item, i) => ({ ...item, number: i + 1 }))
    onBlueprintDraftChange({ ...blueprintDraft, items: nextItems })
  }

  const handleAddItem = () => {
    if (!blueprintDraft) return
    const last = blueprintDraft.items[blueprintDraft.items.length - 1]
    const nextNum = blueprintDraft.items.length + 1
    const added: BlueprintItem = {
      number: nextNum,
      section_label: last?.section_label || (targetKind === "exam_paper" ? "综合题" : "单选题"),
      question_type: last?.question_type || "single_choice",
      points: last?.points ?? (targetKind === "exam_paper" ? 5 : 1),
      knowledge_point: "",
      difficulty_tag: "中等",
      verify_kind: last?.verify_kind || "none",
      design_note: "",
    }
    onBlueprintDraftChange({
      ...blueprintDraft,
      items: [...blueprintDraft.items, added],
    })
  }

  return (
    <div className="sn-forge-quality-panel" data-testid={`${testIdPrefix}-quality-panel`}>
      <div className="sn-forge-field">
        <span className="sn-forge-quality-label">
          <ShieldCheck size={14} />
          <span>命题质量与核验</span>
        </span>
        <div className="sn-forge-seg" role="radiogroup" aria-label="命题质量">
          {FORGE_QUALITY_OPTIONS.map((opt) => (
            <button
              key={opt.mode}
              type="button"
              role="radio"
              aria-checked={qualityMode === opt.mode}
              disabled={disabled || loadingBlueprint}
              className={qualityMode === opt.mode ? "is-active" : ""}
              onClick={() => {
                onQualityModeChange(opt.mode)
                if (opt.mode === "fast") {
                  onConfirmBlueprintFirstChange(false)
                  onBlueprintDraftChange(null)
                }
              }}
              data-testid={`${testIdPrefix}-quality-${opt.mode}`}
            >
              {opt.label}
            </button>
          ))}
        </div>
        {currentQualityMeta && (
          <span className="sn-forge-field-hint">{currentQualityMeta.hint}</span>
        )}
      </div>

      {qualityMode === "deep" && (() => {
        const criticOptions: SelectDropdownOption<string>[] = [
          {
            value: "",
            label: criticSlotLabel
              ? `自动 · 独立审题槽位（${criticSlotLabel}）`
              : "自动 · 复用当前命题模型（无答案独立盲解）",
            disabled: Boolean(criticCatalog?.automaticChanged),
          },
          ...(staleCritic
            ? [{ value: selectedCriticKey, label: "原审题模型不可用，请重新选择", disabled: true }]
            : []),
          ...models.map((m) => ({
            value: m.key,
            label: `${m.provider_name} · ${m.display_name}`,
          })),
        ]
        return (
          <div className="sn-forge-field sn-forge-critic-field">
            <span>独立盲解审题模型（可选，默认复用当前命题模型或独立审题槽位）</span>
            <SelectDropdown<string>
              ariaLabel="独立盲解审题模型"
              triggerTestId={`${testIdPrefix}-critic-model-select`}
              width="full"
              size="compact"
              disabled={disabled || loadingBlueprint}
              options={criticOptions}
              value={selectedCriticKey}
              onChange={(key) => {
                if (!key) {
                  onCriticOverrideChange({})
                  return
                }
                const matched = models.find((m) => m.key === key)
                if (!matched) {
                  onCriticOverrideChange({})
                  return
                }
                onCriticOverrideChange({
                  critic_provider_kind: matched.provider_kind,
                  critic_provider_id: matched.provider_id ?? undefined,
                  critic_recipient_revision: matched.recipient_revision ?? undefined,
                  critic_model: matched.model_id,
                })
              }}
            />
          </div>
        )
      })()}

      {qualityMode !== "fast" && (
        <label
          className="sn-forge-switch-row sn-forge-blueprint-toggle"
          data-testid={`${testIdPrefix}-blueprint-first-toggle`}
        >
          <span className="sn-forge-switch-copy">
            <strong>先确认蓝图再出题</strong>
            <small>先生成可编辑考点蓝图，确认后再正式出题</small>
          </span>
          <SettingSwitch
            disabled={disabled || loadingBlueprint}
            checked={confirmBlueprintFirst}
            onChange={(e) => {
              const checked = e.target.checked
              onConfirmBlueprintFirstChange(checked)
              if (!checked) onBlueprintDraftChange(null)
            }}
          />
        </label>
      )}

      {blueprintDraft && (
        <div
          className="sn-forge-blueprint-draft"
          data-testid={`${testIdPrefix}-blueprint-draft`}
        >
          <div className="sn-forge-blueprint-head">
            <div className="sn-forge-blueprint-title-wrap">
              <ListChecks size={15} />
              <strong>命题蓝图草案 · 共 {blueprintDraft.items.length} 题</strong>
              {blueprintDraft.total_score > 0 && targetKind === "exam_paper" && (
                <span className="sn-mono sn-forge-blueprint-score">
                  计划 {blueprintDraft.total_score} 分
                </span>
              )}
            </div>
            <div className="sn-forge-blueprint-actions">
              <button
                type="button"
                className="sn-forge-link-btn"
                disabled={disabled || loadingBlueprint || !modelsReady}
                onClick={onRequestBlueprintPreview}
              >
                <RefreshCw size={12} />
                <span>重新规划</span>
              </button>
              <button
                type="button"
                className="sn-forge-link-btn"
                disabled={disabled || loadingBlueprint}
                onClick={() => onBlueprintDraftChange(null)}
              >
                <X size={12} />
                <span>收起</span>
              </button>
            </div>
          </div>

          {blueprintDraft.notes && (
            <p className="sn-forge-blueprint-notes">{blueprintDraft.notes}</p>
          )}

          <div className="sn-forge-blueprint-list">
            {blueprintDraft.items.map((item, idx) => (
              <div key={`${item.number}-${idx}`} className="sn-forge-blueprint-row">
                <span className="sn-mono sn-forge-blueprint-num">#{item.number}</span>
                <span className="sn-forge-blueprint-sec" title={item.section_label || item.question_type}>
                  {item.section_label || item.question_type}
                </span>
                <AutoGrowTextarea
                  className="sn-forge-input sn-forge-blueprint-kp"
                  minRows={1}
                  maxRows={3}
                  allowNewlines={false}
                  value={item.knowledge_point}
                  placeholder="输入具体考查知识点…"
                  aria-label={`第 ${item.number} 题考点`}
                  onChange={(e) => handleUpdateItem(idx, { knowledge_point: e.target.value })}
                />
                <SelectDropdown<BlueprintDifficultyTag>
                  ariaLabel={`第 ${item.number} 题难度`}
                  size="compact"
                  width="auto"
                  className="sn-forge-blueprint-diff"
                  options={DIFFICULTY_TAGS.map((tag) => ({ value: tag, label: tag }))}
                  value={item.difficulty_tag}
                  onChange={(tag) => handleUpdateItem(idx, { difficulty_tag: tag })}
                />
                <span
                  className={`sn-forge-blueprint-verify is-${item.verify_kind}`}
                  title="自动核验方式"
                >
                  {VERIFY_KIND_LABELS[item.verify_kind] ?? "概念"}
                </span>
                <button
                  type="button"
                  className="sn-forge-icon-btn"
                  aria-label={`删除第 ${item.number} 题`}
                  disabled={blueprintDraft.items.length <= 1}
                  onClick={() => handleRemoveItem(idx)}
                >
                  <Trash2 size={13} />
                </button>
              </div>
            ))}
          </div>

          <div className="sn-forge-blueprint-footer">
            <button
              type="button"
              className="sn-forge-mini-btn"
              disabled={disabled || loadingBlueprint}
              onClick={handleAddItem}
            >
              <Plus size={12} />
              <span>新增一题</span>
            </button>
            <Button
              type="button"
              size="sm"
              variant="default"
              disabled={disabled || loadingBlueprint || !modelsReady}
              onClick={onConfirmAndGenerate}
              data-testid={`${testIdPrefix}-confirm-blueprint-btn`}
            >
              确认蓝图并开始{targetKind === "exam_paper" ? "出卷" : "测验"}
            </Button>
          </div>
        </div>
      )}
    </div>
  )
}
