import { DIRECTORY_READY } from "./forgeModelCatalog"
import {ActionPanel} from "../TouchOptions"
import { modelLabel } from "../modelLabel"
import {ModelOption} from "../settings/ModelOption"
import {effortTitle,formatReasoningEffortLabel} from "../efforts"
import { FORGE_MODEL_PREF_KEY } from "../modelPreferences"
import { storage as scopedStorage } from "../../cloud/client"
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react"
import { Check, ChevronDown, Search } from "lucide-react"
import { IconRefresh } from "../icons"
import { NotchSlider } from "../motion"
import { ModelCapabilityBadges } from "../settings/ModelCapabilityBadges"
import { ProviderBrandIcon } from "../settings/ProviderBrandIcon"
import {
  PROVIDER_HUB_CHANGED_EVENT,
  VENDOR_DISPLAY_LABELS,
} from "../settings/providerHubApi"
import {
  type ForgeModelOption,
  type ForgeModelSelection,
  type ForgeModelsResponse,
} from "./forgeApi"

import {
  CODEX_CATALOG_STATUS_LABELS,
  getCachedForgeModels,
  getSharedForgeModels,
} from "./forgeModelCatalog"


interface SavedForgeModelPref {
  key?: string
  recipient_revision?: string
  reasoning_effort?: string
  fast_reasoning_effort?: string
}

function resolveOptionEffort(
  opt: ForgeModelOption,
  saved: SavedForgeModelPref,
  preferFastEffort: boolean,
): string {
  const effs = opt.reasoning_efforts ?? []
  if (effs.length === 0) return ""
  if (preferFastEffort) {
    if (saved.fast_reasoning_effort && effs.includes(saved.fast_reasoning_effort)) {
      return saved.fast_reasoning_effort
    }
    return "auto"
  }
  if (saved.reasoning_effort && effs.includes(saved.reasoning_effort)) {
    return saved.reasoning_effort
  }
  return "auto"
}

function loadSavedPref(): SavedForgeModelPref {
  try {
    const raw = scopedStorage("localStorage").getItem(FORGE_MODEL_PREF_KEY)
    if (!raw) return {}
    const parsed = JSON.parse(raw) as SavedForgeModelPref
    return parsed && typeof parsed === "object" ? parsed : {}
  } catch {
    return {}
  }
}

function savePref(pref: SavedForgeModelPref): void {
  try {
    scopedStorage("localStorage").setItem(FORGE_MODEL_PREF_KEY, JSON.stringify(pref))
    window.dispatchEvent(new CustomEvent("exam:model-choice", {detail:"forgeModel"}))
  } catch {
    // ignore storage errors
  }
}

function optionToBadgeModel(opt: ForgeModelOption) {
  return {
    id: opt.model_id,
    display_name: opt.display_name,
    input_modalities: opt.input_modalities ?? (opt.supports_vision ? ["text", "image"] : ["text"]),
    output_modalities: opt.output_modalities ?? ["text"],
    supports_vision: Boolean(opt.supports_vision),
    supports_reasoning: Boolean(opt.supports_reasoning || opt.reasoning_efforts.length > 0),
    supports_tools: Boolean(opt.supports_tools),
    supports_web_search: Boolean(opt.supports_web_search),
    web_search_mode: opt.web_search_mode ?? (opt.supports_web_search ? "optional" : "none"),
    is_free: Boolean(opt.is_free),
    slots: ["chat" as const],
  }
}

function inferOptionCategory(opt: ForgeModelOption): "agent_or_plan" | "api" {
  if (opt.provider_category === "agent_or_plan" || opt.provider_category === "api") {
    return opt.provider_category
  }
  if (opt.provider_kind === "codex_siwc") return "agent_or_plan"
  const pid = (opt.preset_id ?? "").toLowerCase()
  if (pid.endsWith("_coding") || pid.endsWith("_cli")) return "agent_or_plan"
  return "api"
}

interface ProviderSubgroup {
  providerKey: string
  providerName: string
  presetId?: string
  category: "agent_or_plan" | "api"
  models: ForgeModelOption[]
}

export type ForgeModelPickerMeta = Pick<ForgeModelOption,
  "supports_outline_routing" | "outline_routing_unsupported_reason" | "preset_id"
> & { available: boolean; label: string; outlineOptions?: ForgeModelOption[] }

export interface ForgeModelPickerProps {
  disabled?: boolean
  compact?: boolean
  preferFastEffort?: boolean
  preferredSelection?: ForgeModelSelection | null
  preferredKey?: string
  onChange: (selection: ForgeModelSelection, meta: ForgeModelPickerMeta) => void
}

function resolveInitialModel(
  catalog: ForgeModelsResponse,
  preferred: ForgeModelSelection | null,
  saved: SavedForgeModelPref,
): ForgeModelOption | null {
  const { models, default_key } = catalog
  const model = preferred?.model?.trim()
  const provider = preferred?.provider_id?.trim()
  const kind = preferred?.provider_kind
  // A book's saved recipient is binding. A same-name model at another provider is not interchangeable.
  if (provider || kind || model) {
    if (!provider && kind !== "codex_siwc") return null
    return models.find(option =>
      (!kind || option.provider_kind === kind) &&
      (kind === "codex_siwc" || option.provider_id === provider) &&
      (!preferred?.recipient_revision || option.recipient_revision === preferred.recipient_revision) &&
      (!model || option.model_id === model)
    ) ?? null
  }
  if (saved.key) return models.find(m => m.key === saved.key &&
    (!saved.recipient_revision || m.recipient_revision === saved.recipient_revision)) ?? null
  return models.find(m => m.key === default_key) ?? models[0] ?? null
}

function resolvePreferredEffort(
  opt: ForgeModelOption,
  preferred: ForgeModelSelection | null | undefined,
  saved: SavedForgeModelPref,
  preferFastEffort: boolean,
): string {
  if (preferred && opt.reasoning_efforts.length > 0) {
    const wantEffort = (preferred.reasoning_effort ?? "").trim()
    if (wantEffort && opt.reasoning_efforts.includes(wantEffort)) {
      return wantEffort
    }
  }
  return resolveOptionEffort(opt, saved, preferFastEffort)
}

export function ForgeModelPicker({
  disabled = false,
  compact = false,
  preferFastEffort = false,
  preferredSelection = null,
  preferredKey = "",
  onChange,
}: ForgeModelPickerProps) {
  const [catalog, setCatalog] = useState<ForgeModelsResponse | null>(getCachedForgeModels)
  const [loading, setLoading] = useState(() => !getCachedForgeModels())
  const loadRevision = useRef(0)
  const appliedPreferredRef = useRef<string>("")
  const preferredSelectionRef = useRef<ForgeModelSelection | null>(preferredSelection)
  preferredSelectionRef.current = preferredSelection
  const [popoverOpen, setPopoverOpen] = useState(false)
  const [searchQuery, setSearchQuery] = useState("")
  const pickerRef = useRef<HTMLDivElement>(null)
  const menuRef = useRef<HTMLDivElement>(null)
  const searchInputRef = useRef<HTMLInputElement>(null)

  // The option key survives a provider URL change. Keep the revision the user
  // saw, so background refreshes cannot renew consent to a different endpoint.
  const [selection, setSelection] = useState<Pick<ForgeModelOption, "key" | "recipient_revision">>(() => {
    if (!catalog) return { key: "" }
    const saved = loadSavedPref()
    return resolveInitialModel(catalog, preferredSelection, saved) ??
      { key: preferredSelection ? "" : saved.key ?? "", recipient_revision: saved.recipient_revision }
  })
  const selectedKey = selection.key
  const currentKey = useRef(selectedKey)
  currentKey.current = selectedKey
  const [selectedEffort, setSelectedEffort] = useState<string>(() => {
    const cachedForgeModels = getCachedForgeModels()
    if (!cachedForgeModels) return ""
    const saved = loadSavedPref()
    const matched = resolveInitialModel(cachedForgeModels, preferredSelection, saved)
    return matched ? resolvePreferredEffort(matched, preferredSelection, saved, preferFastEffort) : ""
  })

  const loadModels = useCallback(async (opts?: { force?: boolean; cancelled?: () => boolean }) => {
    const revision = ++loadRevision.current
    const isCurrent = () => revision === loadRevision.current && !opts?.cancelled?.()
    if (!getCachedForgeModels() || opts?.force) setLoading(true)
    try {
      const res = await getSharedForgeModels(Boolean(opts?.force))
      if (!isCurrent()) return
      setCatalog(res)
      // A refresh may change availability, but must never choose another recipient.
      // Keep a missing key so re-enabling that same platform restores the draft.
      if (currentKey.current) return
      const saved = loadSavedPref()
      const prefSel = preferredSelectionRef.current
      const matched = resolveInitialModel(res, prefSel, saved)
      if (matched) {
        setSelection(matched)
        setSelectedEffort(resolvePreferredEffort(matched, prefSel, saved, preferFastEffort))
      } else {
        setSelection({ key: prefSel ? "" : saved.key ?? "", recipient_revision: saved.recipient_revision })
        setSelectedEffort("")
      }
    } catch {
      if (isCurrent()) {
        setCatalog({
          available: false,
          default_key: null,
          models: [],
          notice: "读取可用模型失败，请检查模型配置后重试。",
          codex_status: "error",
          codex_notice: null,
        })
      }
    } finally {
      if (isCurrent()) setLoading(false)
    }
  }, [])

  useEffect(() => {
    let isCancelled = false
    void loadModels({ cancelled: () => isCancelled })
    const onHubChanged = () => {
      void loadModels({ cancelled: () => isCancelled })
    }
    window.addEventListener(PROVIDER_HUB_CHANGED_EVENT, onHubChanged)
    window.addEventListener(DIRECTORY_READY, onHubChanged)
    return () => {
      isCancelled = true
      window.removeEventListener(PROVIDER_HUB_CHANGED_EVENT, onHubChanged)
      window.removeEventListener(DIRECTORY_READY, onHubChanged)
    }
  }, [loadModels])

  // Re-align picker whenever the caller switches to a different asset/book preferred model+effort
  useEffect(() => {
    if (!catalog || !preferredSelection) return
    const sig = `${preferredKey}|${preferredSelection.provider_kind ?? ""}|${preferredSelection.provider_id ?? ""}|${preferredSelection.model ?? ""}|${preferredSelection.reasoning_effort ?? ""}`
    if (appliedPreferredRef.current === sig) return
    appliedPreferredRef.current = sig
    const saved = loadSavedPref()
    const matched = resolveInitialModel(catalog, preferredSelection, saved)
    setSelection(matched ?? { key: "" })
    setSelectedEffort(matched ? resolvePreferredEffort(matched, preferredSelection, saved, preferFastEffort) : "")
  }, [catalog, preferredKey, preferredSelection, preferFastEffort])

  // The workbench and split panes can clip a menu well before the window edge.
  useLayoutEffect(() => {
    if (!popoverOpen) return
    const menu = menuRef.current
    if (!menu) return
    const place = () => {
      const anchor = menu.offsetParent
      if (!(anchor instanceof HTMLElement)) return
      let top = 0
      let bottom = window.innerHeight
      for (let parent = anchor.parentElement; parent; parent = parent.parentElement) {
        if (getComputedStyle(parent).overflowY === "visible") continue
        const bounds = parent.getBoundingClientRect()
        top = Math.max(top, bounds.top)
        bottom = Math.min(bottom, bounds.bottom)
      }
      const rect = anchor.getBoundingClientRect()
      const scale = rect.height / anchor.offsetHeight || 1
      const above = (rect.top - top) / scale
      const below = (bottom - rect.bottom) / scale
      menu.classList.toggle("opens-up", above > below)
      menu.style.setProperty("--sn-menu-space", Math.max(0, Math.max(above, below) - 10) + "px")
    }
    place()
    window.addEventListener("resize", place)
    window.addEventListener("scroll", place, true)
    return () => {
      window.removeEventListener("resize", place)
      window.removeEventListener("scroll", place, true)
    }
  }, [popoverOpen, catalog])

  useEffect(() => {
    if (!popoverOpen) return
    const timer = window.setTimeout(() => {
      searchInputRef.current?.focus({ preventScroll: true })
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

  const activeOption: ForgeModelOption | null = useMemo(() => {
    if (!catalog || catalog.models.length === 0) return null
    return catalog.models.find(m => m.key === selection.key && m.recipient_revision === selection.recipient_revision) ?? null
  }, [catalog, selection])

  const groupedSections = useMemo(() => {
    const models = catalog?.models ?? []
    const q = searchQuery.trim().toLowerCase()
    const filtered = q
      ? models.filter((m) => {
          const vendorLabel = m.vendor ? (VENDOR_DISPLAY_LABELS[m.vendor] ?? m.vendor) : ""
          const haystack = `${m.display_name} ${m.model_id} ${m.provider_name} ${vendorLabel}`.toLowerCase()
          return haystack.includes(q)
        })
      : models

    const buildSubgroups = (list: ForgeModelOption[], category: "agent_or_plan" | "api"): ProviderSubgroup[] => {
      const map = new Map<string, ProviderSubgroup>()
      for (const opt of list) {
        const key = opt.provider_id || `${opt.provider_kind}:${opt.provider_name}`
        let group = map.get(key)
        if (!group) {
          group = {
            providerKey: key,
            providerName: opt.provider_name,
            presetId: opt.preset_id ?? (opt.provider_kind === "codex_siwc" ? "codex_siwc" : undefined),
            category,
            models: [],
          }
          map.set(key, group)
        }
        group.models.push(opt)
      }
      return Array.from(map.values())
    }

    const agentList = filtered.filter((m) => inferOptionCategory(m) === "agent_or_plan")
    const apiList = filtered.filter((m) => inferOptionCategory(m) === "api")

    return {
      totalMatched: filtered.length,
      agentGroups: buildSubgroups(agentList, "agent_or_plan"),
      apiGroups: buildSubgroups(apiList, "api"),
    }
  }, [catalog, searchQuery])

  // A new model label and the permissions for its recipient must paint together.
  useLayoutEffect(() => {
    if (loading || !catalog?.available || !activeOption) {
      onChange({}, { available: false, label: "" })
      return
    }
    const effectiveEffort =
      activeOption.reasoning_efforts.length > 0
        ? activeOption.reasoning_efforts.includes(selectedEffort)
          ? selectedEffort
          : undefined
        : undefined

    onChange(
      {
        provider_kind: activeOption.provider_kind,
        provider_id: activeOption.provider_id ?? undefined,
        recipient_revision: activeOption.recipient_revision ?? undefined,
        model: activeOption.model_id,
        reasoning_effort: effectiveEffort,
      },
      {
        available: true,
        preset_id: activeOption.preset_id,
        outlineOptions: catalog?.models.filter(option => option.supports_outline_routing === true &&
          !option.outline_routing_unsupported_reason && option.provider_kind === "hub" &&
          option.provider_id && option.recipient_revision),
        supports_outline_routing: activeOption.supports_outline_routing,
        outline_routing_unsupported_reason: activeOption.outline_routing_unsupported_reason,
        label: `${activeOption.provider_name} · ${modelLabel(activeOption.display_name || activeOption.model_id)}`,
      },
    )
  }, [activeOption, catalog, loading, onChange, selectedEffort])

  useEffect(() => {
    const restored = (event: Event) => {
      if ((event as CustomEvent).detail !== "forgeModel" || !catalog || preferredSelectionRef.current) return
      const saved = loadSavedPref()
      const match = resolveInitialModel(catalog, null, saved)
      // Synced preferences carry a key only. Replaying it cannot authorize
      // a changed address for the selection already in this editor.
      setSelection(current => current.key && current.key === saved.key ? current :
        match ?? { key: saved.key ?? "", recipient_revision: saved.recipient_revision })
      setSelectedEffort(match ? resolveOptionEffort(match, saved, preferFastEffort) : "")
    }
    window.addEventListener("exam:model-restored", restored)
    return () => window.removeEventListener("exam:model-restored", restored)
  }, [catalog, preferFastEffort])

  function handleSelectModel(nextKey: string) {
    const opt = catalog?.models.find((m) => m.key === nextKey)
    if (!opt) return
    setSelection(opt)
    const saved = loadSavedPref()
    const nextEffort = opt.reasoning_efforts.length ? "auto" : ""
    setSelectedEffort(nextEffort)
    savePref({
      ...saved,
      key: nextKey,
      recipient_revision: opt.recipient_revision ?? undefined,
      ...(preferFastEffort
        ? { fast_reasoning_effort: nextEffort || undefined }
        : { reasoning_effort: nextEffort || undefined }),
    })
    setPopoverOpen(false)
    setSearchQuery("")
  }

  function handleSelectEffort(nextEffort: string) {
    setSelectedEffort(nextEffort)
    const saved = loadSavedPref()
    savePref({
      ...saved,
      key: selectedKey,
      recipient_revision: selection.recipient_revision ?? undefined,
      ...(preferFastEffort
        ? { fast_reasoning_effort: nextEffort || undefined }
        : { reasoning_effort: nextEffort || undefined }),
    })
  }

  if (loading && !catalog) {
    return (
      <div className={`sn-forge-model-picker${compact ? " is-compact" : ""}`}>
        <span className="sn-forge-model-loading">正在读取可用 AI 模型…</span>
      </div>
    )
  }

  if (!catalog || !catalog.available || catalog.models.length === 0) {
    return (
      <div className={`sn-forge-model-picker is-empty${compact ? " is-compact" : ""}`} role="alert">
        <span className="sn-forge-model-empty-text">
          {catalog?.codex_notice ?? catalog?.notice ?? "尚未配置可用 AI 模型，请先前往右上角「设置 → 模型与厂商」启用模型或完成 Codex 授权。"}
        </span>
        <button
          type="button"
          className="sn-forge-btn sn-forge-btn-xs"
          onClick={() => void loadModels({ force: true })}
          title="重新检测模型列表"
          disabled={loading}
        >
          <IconRefresh size={13} />
          {loading ? "刷新中…" : "刷新"}
        </button>
      </div>
    )
  }

  const efforts = activeOption?.reasoning_efforts.length ? ["auto",...activeOption.reasoning_efforts.filter(e=>e!=="default"&&e!=="auto")] : []

  const renderGroupList = (groups: ProviderSubgroup[]) =>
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
            !opt.provider_name.toLowerCase().includes((opt.vendor ?? "").toLowerCase()) &&
            opt.provider_kind === "hub"
          return (
            <button
              key={opt.key}
              type="button"
              role="option"
              aria-selected={isSelected}
              className={`sn-forge-model-option${isSelected ? " is-selected" : ""}`}
              onClick={() => handleSelectModel(opt.key)}
            >
              <ModelOption model={optionToBadgeModel(opt)}
                presetId={opt.preset_id ?? (opt.provider_kind === "codex_siwc" ? "codex_siwc" : undefined)}
                vendor={opt.vendor}
                modelId={opt.model_id}
                size={16}
              >
              <span className="sn-forge-model-option-main">
                <span className="sn-forge-model-option-name">{modelLabel(opt.display_name || opt.model_id)}</span>
                {showVendorHint && (
                  <span className="sn-forge-model-option-vendor">{vendorLabel}</span>
                )}
              </span>
              </ModelOption>
              {isSelected && <Check size={14} className="sn-forge-model-option-check" />}
            </button>
          )
        })}
      </div>
    ))

  return (
    <div
      ref={pickerRef}
      className={`sn-forge-model-picker${compact ? " is-compact" : ""}`}
      data-testid="forge-model-picker"
    >
      <div className="sn-forge-model-field">
        <span className="sn-forge-model-label">AI 模型</span>
        <div className="sn-forge-model-trigger-wrap sn-forge-model-popover-anchor">
          <button
            type="button"
            className={`sn-forge-model-trigger${popoverOpen ? " is-open" : ""}`}
            disabled={disabled}
            aria-label="选择 Forge 生成模型"
            title={activeOption ? [activeOption.provider_name, activeOption.model_id].join(" · ") : undefined}
            aria-haspopup="listbox"
            aria-expanded={popoverOpen}
            data-testid="forge-model-trigger"
            onClick={() => setPopoverOpen((prev) => !prev)}
          >
            {activeOption && (
              <ProviderBrandIcon
                presetId={
                  activeOption.preset_id ??
                  (activeOption.provider_kind === "codex_siwc" ? "codex_siwc" : undefined)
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
                preferredSelection || selectedKey ? "原模型不可用，请重新选择" : "请选择模型"
              )}
            </span>
            {activeOption && (
              <ModelCapabilityBadges
                model={optionToBadgeModel(activeOption)}
                compact
                showOutputTag={false}
              />
            )}
            <ChevronDown
              size={14}
              className={`sn-forge-model-chevron${popoverOpen ? " is-open" : ""}`}
            />
          </button>

          {popoverOpen && (
            <ActionPanel label="选择模型" dismiss={()=>setPopoverOpen(false)}>
            <div
              ref={menuRef}
              className="sn-forge-model-popover"
              role="listbox"
              aria-label="Forge 可用模型列表"
              data-testid="forge-model-popover"
            >
            <div className="sn-forge-model-popover-head">
              <div className="sn-forge-model-search">
                <Search size={13} />
                <input
                  ref={searchInputRef}
                  type="text"
                  value={searchQuery}
                  onChange={(e) => setSearchQuery(e.target.value)}
                  placeholder="搜索模型名或厂商…"
                  aria-label="搜索 Forge 模型"
                />
              </div>
              <button
                type="button"
                className="sn-forge-model-refresh-icon"
                title="刷新可用模型列表"
                aria-label="刷新可用模型列表"
                disabled={loading}
                onClick={() => void loadModels({ force: true })}
              >
                <IconRefresh size={13} />
              </button>
            </div>

            <div className="sn-forge-model-popover-body">
              {(groupedSections.agentGroups.length > 0 || !searchQuery.trim()) && (
                <div className="sn-forge-model-cat">
                  <div className="sn-forge-model-cat-title">智能体与订阅套餐</div>
                  <div className="sn-forge-model-status" role="status">
                    {(() => {
                      const hasLocalOrPlan = groupedSections.agentGroups.some(
                        (g) => g.presetId !== "codex_siwc",
                      )
                      if (loading) {
                        return hasLocalOrPlan
                          ? "正在刷新本机 CLI 与订阅目录…"
                          : "正在刷新订阅与本机 CLI 目录…"
                      }
                      const codexStatusLabel =
                        CODEX_CATALOG_STATUS_LABELS[catalog.codex_status] ?? "目录状态未知"
                      if (hasLocalOrPlan) {
                        return catalog.codex_status === "ready"
                          ? "本机 CLI / 订阅套餐已就绪 · Codex 订阅已连接"
                          : `本机 CLI / 订阅套餐已就绪 · Codex ${codexStatusLabel}`
                      }
                      return catalog.codex_notice ?? `Codex 订阅 · ${codexStatusLabel}`
                    })()}
                  </div>
                  {renderGroupList(groupedSections.agentGroups)}
                </div>
              )}
              {groupedSections.apiGroups.length > 0 && (
                <div className="sn-forge-model-cat">
                  <div className="sn-forge-model-cat-title">API 模型服务</div>
                  {renderGroupList(groupedSections.apiGroups)}
                </div>
              )}
              {groupedSections.totalMatched === 0 && (
                <div className="sn-forge-model-popover-empty">没有匹配「{searchQuery}」的模型</div>
              )}
            </div>

              <div className="sn-forge-model-popover-foot">
                API 列表仅显示已启用的文本生成模型。订阅与本机 CLI 模型由对应目录提供。
              </div>
            </div>
            </ActionPanel>
          )}
        </div>
      </div>

      {efforts.length > 0 && (
        <div className="sn-forge-model-field sn-forge-model-effort">
          <span className="sn-forge-model-label">{effortTitle(activeOption?.preset_id,activeOption?.model_id,efforts)}</span>
          <NotchSlider
            compact
            mode="track"
            ariaLabel="选择推理强度"
            disabled={disabled}
            value={efforts.includes(selectedEffort) ? selectedEffort : (efforts[0] ?? "")}
            options={efforts.map((eff) => ({
              value: eff,
              label: formatReasoningEffortLabel(eff),
              shortLabel: formatReasoningEffortLabel(eff),
            }))}
            onChange={(eff) => handleSelectEffort(eff)}
          />
        </div>
      )}
    </div>
  )
}
