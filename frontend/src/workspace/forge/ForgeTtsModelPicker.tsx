import {ActionPanel} from "../TouchOptions"
import { modelLabel } from "../modelLabel"
import { useEffect, useMemo, useRef, useState } from "react"
import { Check, ChevronDown, Search, SlidersHorizontal, Sparkles, Users } from "lucide-react"
import { IconRefresh } from "../icons"
import { ModelCapabilityBadges } from "../settings/ModelCapabilityBadges"
import { ProviderBrandIcon } from "../settings/ProviderBrandIcon"
import { VENDOR_DISPLAY_LABELS } from "../settings/providerHubApi"
import type { TtsModelOption } from "./forgeApi"

function ttsOptionToBadgeModel(opt: TtsModelOption) {
  return {
    id: opt.model_id,
    display_name: opt.display_name,
    input_modalities: ["text" as const],
    output_modalities: ["audio" as const],
    supports_vision: false,
    supports_reasoning: false,
    supports_tools: false,
    supports_web_search: false,
    web_search_mode: "none" as const,
    is_free: Boolean(opt.is_free),
    slots: ["tts" as const],
  }
}

function TtsCapabilityChips({ opt, compact = true }: { opt: TtsModelOption; compact?: boolean }) {
  return (
    <span className={`sn-cap-badges${compact ? " is-compact" : ""}`}>
      <ModelCapabilityBadges model={ttsOptionToBadgeModel(opt)} compact={compact} showOutputTag />
      {opt.supports_minimax_tags && (
        <span
          className="sn-cap-out-pill is-text-mm"
          title="支持自然停顿与语气标签（如 <#0.5#>、(laughs)），播客口语拟真度更高"
        >
          <Sparkles size={10.5} />
          <span>停顿语气</span>
        </span>
      )}
      {opt.supports_instructions && (
        <span
          className="sn-cap-out-pill is-text-mm"
          title="支持通过自然语言指令控制情绪、语调与讲述风格"
        >
          <SlidersHorizontal size={10.5} />
          <span>情绪指令</span>
        </span>
      )}
      {opt.voices.length > 0 && (
        <span
          className="sn-cap-out-pill is-embed"
          title={`支持 ${opt.voices.length} 种预设音色，语速范围 ${opt.speed_min.toFixed(2)}x – ${opt.speed_max.toFixed(2)}x`}
        >
          <Users size={10.5} />
          <span>{opt.voices.length} 音色</span>
        </span>
      )}
    </span>
  )
}

interface TtsProviderSubgroup {
  providerKey: string
  providerName: string
  presetId?: string | null
  models: TtsModelOption[]
}

export interface ForgeTtsModelPickerProps {
  models: TtsModelOption[]
  selectedKey: string
  disabled?: boolean
  refreshing?: boolean
  onSelect: (nextKey: string) => void
  onRefresh?: () => void
}

export function ForgeTtsModelPicker({
  models,
  selectedKey,
  disabled = false,
  refreshing = false,
  onSelect,
  onRefresh,
}: ForgeTtsModelPickerProps) {
  const [popoverOpen, setPopoverOpen] = useState(false)
  const [searchQuery, setSearchQuery] = useState("")
  const pickerRef = useRef<HTMLDivElement>(null)
  const searchInputRef = useRef<HTMLInputElement>(null)

  useEffect(() => {
    if (!popoverOpen) return
    const timer = window.setTimeout(() => {
      searchInputRef.current?.focus()
    }, 20)
    const handlePointerDown = (e: MouseEvent) => {
      if (pickerRef.current && !pickerRef.current.contains(e.target as Node)) {
        setPopoverOpen(false)
      }
    }
    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        setPopoverOpen(false)
      }
    }
    document.addEventListener("mousedown", handlePointerDown)
    document.addEventListener("keydown", handleKeyDown)
    return () => {
      window.clearTimeout(timer)
      document.removeEventListener("mousedown", handlePointerDown)
      document.removeEventListener("keydown", handleKeyDown)
    }
  }, [popoverOpen])

  const activeOption = useMemo(
    () => models.find((m) => m.key === selectedKey) ?? null,
    [models, selectedKey],
  )

  const groupedSections = useMemo(() => {
    const q = searchQuery.trim().toLowerCase()
    const filtered = q
      ? models.filter((m) => {
          const vendorLabel = m.vendor ? (VENDOR_DISPLAY_LABELS[m.vendor] ?? m.vendor) : ""
          const haystack = `${m.display_name} ${m.model_id} ${m.provider_name} ${vendorLabel}`.toLowerCase()
          return haystack.includes(q)
        })
      : models

    const buildSubgroups = (list: TtsModelOption[]): TtsProviderSubgroup[] => {
      const map = new Map<string, TtsProviderSubgroup>()
      for (const opt of list) {
        const key = opt.provider_id || `${opt.engine}:${opt.provider_name}`
        let group = map.get(key)
        if (!group) {
          group = {
            providerKey: key,
            providerName: opt.provider_name,
            presetId: opt.preset_id ?? (opt.engine === "edge_tts" ? "edge_tts" : undefined),
            models: [],
          }
          map.set(key, group)
        }
        group.models.push(opt)
      }
      return Array.from(map.values())
    }

    const cloudList = filtered.filter((m) => m.engine !== "edge_tts")
    const builtinList = filtered.filter((m) => m.engine === "edge_tts")
    return {
      totalMatched: filtered.length,
      cloudGroups: buildSubgroups(cloudList),
      builtinGroups: buildSubgroups(builtinList),
    }
  }, [models, searchQuery])

  const handleChoose = (nextKey: string) => {
    onSelect(nextKey)
    setPopoverOpen(false)
    setSearchQuery("")
  }

  const renderGroupList = (groups: TtsProviderSubgroup[]) =>
    groups.map((grp) => (
      <div key={grp.providerKey} className="sn-forge-model-subgroup">
        <div className="sn-forge-model-subgroup-title">
          <ProviderBrandIcon presetId={grp.presetId} size={13} />
          <span>{grp.providerName}</span>
          <span className="sn-forge-model-subgroup-count">{grp.models.length}</span>
        </div>
        {grp.models.map((opt) => {
          const isSelected = activeOption?.key === opt.key
          const vendorLabel = opt.vendor ? (VENDOR_DISPLAY_LABELS[opt.vendor] ?? opt.vendor) : ""
          const showVendorHint =
            Boolean(vendorLabel) &&
            opt.engine !== "edge_tts" &&
            !opt.provider_name.toLowerCase().includes((opt.vendor ?? "").toLowerCase())
          return (
            <button
              key={opt.key}
              type="button"
              role="option"
              aria-selected={isSelected}
              className={`sn-forge-model-option${isSelected ? " is-selected" : ""}`}
              data-testid={`audio-tts-option-${opt.key}`}
              onClick={() => handleChoose(opt.key)}
            >
              <ProviderBrandIcon
                presetId={opt.preset_id ?? (opt.engine === "edge_tts" ? "edge_tts" : undefined)}
                vendor={opt.vendor}
                modelId={opt.model_id}
                size={16}
              />
              <span className="sn-forge-model-option-main">
                <span className="sn-forge-model-option-name">{modelLabel(opt.display_name || opt.model_id)}</span>
                {showVendorHint && (
                  <span className="sn-forge-model-option-vendor">{vendorLabel}</span>
                )}
              </span>
              <TtsCapabilityChips opt={opt} compact />
              {isSelected && <Check size={14} className="sn-forge-model-option-check" />}
            </button>
          )
        })}
      </div>
    ))

  return (
    <div
      ref={pickerRef}
      className="sn-forge-model-picker"
      data-testid="audio-tts-model-picker"
    >
      <div className="sn-forge-model-field">
        <span className="sn-forge-model-label">配音模型</span>
        <div className="sn-forge-model-trigger-wrap sn-forge-model-popover-anchor">
          <button
            type="button"
            className={`sn-forge-model-trigger${popoverOpen ? " is-open" : ""}`}
            disabled={disabled}
            aria-label="选择配音引擎与语音模型"
            title={activeOption ? [activeOption.provider_name, activeOption.model_id].join(" · ") : undefined}
            aria-haspopup="listbox"
            aria-expanded={popoverOpen}
            data-testid="audio-tts-model-select"
            onClick={() => setPopoverOpen((prev) => !prev)}
          >
            {activeOption && (
              <ProviderBrandIcon
                presetId={
                  activeOption.preset_id ??
                  (activeOption.engine === "edge_tts" ? "edge_tts" : undefined)
                }
                vendor={activeOption.vendor}
                modelId={activeOption.model_id}
                size={16}
              />
            )}
            <span className="sn-forge-model-trigger-text">
              {activeOption ? (
                <>
                  <span className="sn-forge-model-trigger-name">{modelLabel(activeOption.display_name || activeOption.model_id)}</span>
                  <span className="sn-forge-model-trigger-provider">{activeOption.provider_name}</span>
                </>
              ) : (
                selectedKey ? "原语音不可用，请重新选择" : "请选择语音模型"
              )}
            </span>
            <ChevronDown
              size={14}
              className={`sn-forge-model-chevron${popoverOpen ? " is-open" : ""}`}
            />
          </button>

          {activeOption && <TtsCapabilityChips opt={activeOption} compact />}
          {popoverOpen && (
            <ActionPanel label="选择模型" dismiss={()=>setPopoverOpen(false)}>
            <div
              className="sn-forge-model-popover"
              role="listbox"
              aria-label="可用语音合成模型列表"
              data-testid="audio-tts-model-popover"
            >
              <div className="sn-forge-model-popover-head">
                <div className="sn-forge-model-search">
                  <Search size={13} />
                  <input
                    ref={searchInputRef}
                    type="text"
                    value={searchQuery}
                    onChange={(e) => setSearchQuery(e.target.value)}
                    placeholder="搜索语音模型或厂商…"
                    aria-label="搜索配音模型"
                  />
                </div>
                {onRefresh && (
                  <button
                    type="button"
                    className="sn-forge-model-refresh-icon"
                    title="刷新可用语音模型列表"
                    aria-label="刷新可用语音模型列表"
                    disabled={refreshing}
                    onClick={() => onRefresh()}
                  >
                    <IconRefresh size={13} />
                  </button>
                )}
              </div>

              <div className="sn-forge-model-popover-body">
                {groupedSections.cloudGroups.length > 0 && (
                  <div className="sn-forge-model-cat">
                    <div className="sn-forge-model-cat-title">云端语音模型服务</div>
                    {renderGroupList(groupedSections.cloudGroups)}
                  </div>
                )}
                {groupedSections.builtinGroups.length > 0 && (
                  <div className="sn-forge-model-cat">
                    <div className="sn-forge-model-cat-title">内置免费语音</div>
                    {renderGroupList(groupedSections.builtinGroups)}
                  </div>
                )}
                {groupedSections.totalMatched === 0 && (
                  <div className="sn-forge-model-popover-empty">
                    没有匹配「{searchQuery}」的语音模型
                  </div>
                )}
              </div>

              <div className="sn-forge-model-popover-foot">
                云端列表仅显示已在「设置 → 模型与厂商」勾选启用的语音模型；内置免费 Edge 语音开箱即用。
              </div>
            </div>
            </ActionPanel>
          )}
        </div>
      </div>
    </div>
  )
}
