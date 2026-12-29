import {ModelOption} from "./ModelOption"
import {effortTitle,formatReasoningEffortLabel} from "../efforts"
import { SelectDropdown, SettingSwitch, type SelectDropdownOption } from "../components"
import { isPersonalCloud, remote, supports } from "../../cloud/client"
import { CodexLogin } from "./CodexLogin"
import { PROVIDER_HUB_CHANGED_EVENT } from "./providerHubApi"
import { SearchSettings } from "./SearchSettings"
import type { SearchConfig } from "./providerHubApi"
import { useCallback, useEffect, useMemo, useRef, useState } from "react"
import { Button } from "../../components/ui/button"
import {
  Bot,
  Check,
  ChevronDown,
  ChevronRight,
  Cloud,
  Minus,
  Plus,
  RefreshCw,
  Search,
  Settings2,
  Sliders,
  Sparkles,
  Trash2,
  Zap,
} from "lucide-react"
import type { ForgeModelsResponse } from "../forge/forgeApi"
import { getSharedForgeModels } from "../forge/forgeModelCatalog"
import {
  DEFAULT_GENERATION_PARAMS,
  fetchGlobalLearningSettings,
  updateGlobalLearningSettings,
  type GenerationParams,
  type GenerationPreset,
  type GlobalLearningSettings,
} from "./learningPersonalizationApi"
import { ModelCapabilityBadges } from "./ModelCapabilityBadges"
import { ProviderBrandIcon } from "./ProviderBrandIcon"
import { NotchSlider, SecretPasswordInput, TagPicker } from "../motion"
import {
  autoSelectMainstreamModels,
  createProviderConfig,
  deleteProviderConfig,
  enableLocalCliProvider,
  fetchAgyCliUsage,
  fetchProviderPresets,
  fetchProvidersOverview,
  getModelOutputKind,
  hasTextChatCapability,
  isModelEnabled,
  isTextChatModel,
  refreshProviderModels,
  saveCapabilitySlots,
  setPersonalAgyCliSharing,
  testProviderConnection,
  updateProviderConfig,
  VENDOR_DISPLAY_LABELS,
  type CapabilitySlot,
  type InputModality,
  type LocalCliStatus,
  type LocalCliUsageSummary,
  type OutputModality,
  type ProviderConfig,
  type ProviderListResponse,
  type ProviderModelEntry,
  type ProviderPreset,
  type ProviderProtocol,
  type ProviderTestResponse,
} from "./providerHubApi"
import "./v2-settings.css"

type TopSectionTab = "api" | "agents" | "slots"
type ModelCatalogFilter = "all" | "text" | "vision" | "reasoning" | "media_out" | "free" | "mainstream5"

const MAINSTREAM_FIVE = new Set(["anthropic", "google", "openai", "deepseek", "qwen"])

const PROTOCOL_LABELS: Record<string, string> = {
  openai_compat: "OpenAI 兼容",
  anthropic: "Anthropic",
  gemini: "Google Gemini",
  codex_siwc: "官方订阅",
  local_cli: "本机智能体",
}

const EDITABLE_PROTOCOLS: Array<{ id: ProviderProtocol; label: string }> = [
  { id: "openai_compat", label: "OpenAI 兼容（/chat/completions）" },
  { id: "anthropic", label: "Anthropic Messages（/messages）" },
  { id: "gemini", label: "Google Gemini（generateContent）" },
]

const API_PRESET_CATEGORIES: Array<{
  id: "all" | "global" | "china" | "aggregator" | "local" | "custom"
  label: string
}> = [
  { id: "all", label: "全部 API" },
  { id: "aggregator", label: "聚合平台" },
  { id: "global", label: "国际直连" },
  { id: "china", label: "国内主流" },
  { id: "local", label: "本地模型" },
  { id: "custom", label: "自定义" },
]

const INPUT_MODALITY_OPTIONS: Array<{ id: InputModality; label: string }> = [
  { id: "text", label: "文字" },
  { id: "image", label: "图片/视觉" },
  { id: "audio", label: "音频" },
  { id: "video", label: "视频" },
  { id: "pdf", label: "PDF/文档" },
]

const OUTPUT_MODALITY_OPTIONS: Array<{ id: OutputModality; label: string }> = [
  { id: "text", label: "文字输出" },
  { id: "video", label: "视频输出" },
  { id: "image", label: "直接出图" },
  { id: "audio", label: "直接出音频" },
]

function isAgentOrPlanProvider(
  provider: ProviderConfig,
  presetById: Map<string, ProviderPreset>,
): boolean {
  if (provider.protocol === "local_cli" || provider.protocol === "codex_siwc") return true
  const preset = presetById.get(provider.preset_id)
  return preset?.category === "coding_plan" || preset?.category === "local_cli"
}

function isAggregatorProviderItem(
  provider: ProviderConfig,
  presetById: Map<string, ProviderPreset>,
): boolean {
  const preset = presetById.get(provider.preset_id)
  if (preset?.category === "aggregator") return true
  if (["openrouter", "siliconflow", "together", "fireworks"].includes(provider.preset_id)) return true
  return provider.models.length >= 25
}

function groupModelsByVendor(
  models: ProviderModelEntry[],
): Array<{ vendor: string; label: string; items: ProviderModelEntry[] }> {
  const map = new Map<string, ProviderModelEntry[]>()
  for (const m of models) {
    const key = (m.vendor || "other").toLowerCase()
    const bucket = map.get(key)
    if (bucket) bucket.push(m)
    else map.set(key, [m])
  }
  const order = ["anthropic", "google", "openai", "deepseek", "qwen", "zhipu", "moonshot", "minimax", "xai", "mistral", "meta"]
  return Array.from(map.entries())
    .sort(([a], [b]) => {
      const ia = order.indexOf(a)
      const ib = order.indexOf(b)
      if (ia !== -1 && ib !== -1) return ia - ib
      if (ia !== -1) return -1
      if (ib !== -1) return 1
      return a.localeCompare(b)
    })
    .map(([vendor, items]) => ({
      vendor,
      label: VENDOR_DISPLAY_LABELS[vendor] ?? (vendor === "other" ? "其他模型" : vendor.toUpperCase()),
      items,
    }))
}

function modelMatchesSlot(m: ProviderModelEntry, slot: CapabilitySlot, agent: boolean): boolean {
  if (!isModelEnabled(m)) return false
  const outKind = getModelOutputKind(m)
  const textCompatible = agent ? hasTextChatCapability(m) : isTextChatModel(m)
  if (slot === "chat" || slot === "chat_backup" || slot === "memory" || slot === "critic") return textCompatible
  if (slot === "reasoning") return textCompatible && (m.supports_reasoning || m.slots.includes("reasoning"))
  if (slot === "vision") return textCompatible && (m.supports_vision || (m.input_modalities ?? []).includes("image"))
  if (slot === "embedding") return outKind === "embedding" || m.slots.includes("embedding")
  if (slot === "image_gen") return outKind === "image" || outKind === "text_and_image" || m.slots.includes("image_gen")
  if (slot === "tts") return outKind === "audio" || m.slots.includes("tts")
  if (slot === "stt") return (m.input_modalities ?? []).includes("audio") || m.slots.includes("stt")
  if (slot === "web_search") return Boolean(m.supports_web_search) || m.slots.includes("web_search") || textCompatible
  return textCompatible
}

function withSearchConfig(slots: ProviderListResponse["slots"], config?: SearchConfig) {
  return slots.map(slot => slot.slot === "web_search" ? { ...slot, config: { ...config } } : slot)
}

export function ProvidersSettingsPanel({initialTab = "api", guided = false}: {initialTab?:TopSectionTab | "search"; guided?:boolean}) {
  const personalMode = isPersonalCloud()
  const [presets, setPresets] = useState<ProviderPreset[]>([])
  const [overview, setOverview] = useState<ProviderListResponse | null>(null)
  // 刷新和其他槽位保存都返回整表。请求期间完成的搜索写入优先于旧回执。
  const lastSearchWrite = useRef<{ config?: SearchConfig }>({})
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)

  // Three-section top navigation (Cherry Studio + Orca pattern)
  const [activeTab, setActiveTab] = useState<TopSectionTab>(
    personalMode
      ? (initialTab === "api" ? "api" : "slots")
      : (initialTab === "search" ? "slots" : initialTab),
  )
  const [platformSearch, setPlatformSearch] = useState("")
  const [selectedApiId, setSelectedApiId] = useState<string | null>(null)
  const [selectedAgentId, setSelectedAgentId] = useState<string | null>(null)
  const [codexCatalog, setCodexCatalog] = useState<ForgeModelsResponse | null>(null)
  const [loadingCodexCatalog, setLoadingCodexCatalog] = useState(false)
  const catalogRequest = useRef(0)

  const loadCodexCatalog = useCallback(async (refresh = false) => {
    setLoadingCodexCatalog(true)
    const request = ++catalogRequest.current
    // Refresh the local authorization summary as well as bypassing the remote directory cache.
    if (refresh) {
      void fetchProvidersOverview()
        .then(({ codex_siwc }) => {
          if (request === catalogRequest.current) setOverview(current => current && { ...current, codex_siwc })
        })
        .catch(() => {})
    }
    try {
      const result = await getSharedForgeModels(refresh)
      if (request === catalogRequest.current) setCodexCatalog(result)
    } catch {
      if (request === catalogRequest.current) setCodexCatalog(null)
    } finally {
      if (request === catalogRequest.current) setLoadingCodexCatalog(false)
    }
  }, [])

  useEffect(() => {
    if (remote && !personalMode) return
    const changed = () => {
      const request = ++catalogRequest.current
      setLoadingCodexCatalog(false)
      setCodexCatalog(null)
      void fetchProvidersOverview().then(({ codex_siwc }) => {
        if (request !== catalogRequest.current) return
        setOverview(prev => prev && { ...prev, codex_siwc })
        if (activeTab === "slots" && !guided && codex_siwc.available) void loadCodexCatalog()
      }).catch(() => {})
    }
    window.addEventListener(PROVIDER_HUB_CHANGED_EVENT, changed)
    if (!guided && activeTab === "slots") void loadCodexCatalog()
    return () => window.removeEventListener(PROVIDER_HUB_CHANGED_EVENT, changed)
  }, [activeTab, guided, loadCodexCatalog, personalMode])

  // Add-provider form state (shared by API & Coding Plan tabs)
  const [addingKind, setAddingKind] = useState<null | "api" | "coding_plan">(null)
  const [presetCategory, setPresetCategory] = useState<"all" | "global" | "china" | "aggregator" | "local" | "custom">("all")
  const [selectedPresetId, setSelectedPresetId] = useState("openrouter")
  const [newName, setNewName] = useState("")
  const [newProtocol, setNewProtocol] = useState<ProviderProtocol>("openai_compat")
  const [newBaseUrl, setNewBaseUrl] = useState("")
  const [newApiKey, setNewApiKey] = useState("")
  const [savingAdd, setSavingAdd] = useState(false)

  // Per-provider connection edit, test & model management states
  const [testingId, setTestingId] = useState<string | null>(null)
  const [syncingId, setSyncingId] = useState<string | null>(null)
  const [testResults, setTestResults] = useState<Record<string, ProviderTestResponse>>({})
  const [editingConnId, setEditingConnId] = useState<string | null>(null)
  const [editName, setEditName] = useState("")
  const [editProtocol, setEditProtocol] = useState<ProviderProtocol>("openai_compat")
  const [editBaseUrl, setEditBaseUrl] = useState("")
  const [editApiKey, setEditApiKey] = useState("")
  const [savingEdit, setSavingEdit] = useState(false)

  // Model catalog picker & capability editor states
  const [catalogOpenForId, setCatalogOpenForId] = useState<string | null>(null)
  const [catalogSearch, setCatalogSearch] = useState("")
  const [catalogPage, setCatalogPage] = useState(0)
  const [catalogFilters, setCatalogFilters] = useState<Array<Exclude<ModelCatalogFilter, "all">>>([])
  const [customModelId, setCustomModelId] = useState("")
  const [savingModelsId, setSavingModelsId] = useState<string | null>(null)
  const [collapsedVendors, setCollapsedVendors] = useState<Record<string, boolean>>({})
  const [editingModelKey, setEditingModelKey] = useState<string | null>(null)
  const [modelDraft, setModelDraft] = useState<ProviderModelEntry | null>(null)

  // CLI & Slot states
  const [savingSlots, setSavingSlots] = useState(false)
  const [enablingCliId, setEnablingCliId] = useState<string | null>(null)
  const [savingAgySharing, setSavingAgySharing] = useState(false)
  const [refreshingAgyUsage, setRefreshingAgyUsage] = useState(false)
  const [agyUsageOverride, setAgyUsageOverride] = useState<LocalCliUsageSummary | null | undefined>(undefined)
  const [globalPrefs, setGlobalPrefs] = useState<GlobalLearningSettings | null>(null)
  const [savingGenDefaults, setSavingGenDefaults] = useState(false)

  const loadAll = useCallback(async () => {
    const before = lastSearchWrite.current
    setLoading(true)
    setError(null)
    try {
      const [presetList, data, prefs] = await Promise.all([
        fetchProviderPresets(),
        fetchProvidersOverview(),
        fetchGlobalLearningSettings().catch(() => null),
      ])
      setPresets(presetList)
      const latest = lastSearchWrite.current
      setOverview(before === latest ? data : { ...data, slots: withSearchConfig(data.slots, latest.config) })
      if (prefs) setGlobalPrefs(prefs)
    } catch (err) {
      setError(err instanceof Error ? err.message : "加载模型厂商配置失败。")
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    void loadAll()
  }, [loadAll])

  const presetById = useMemo(() => new Map(presets.map((p) => [p.id, p])), [presets])

  const apiPresets = useMemo(
    () =>
      presets.filter(
        (p) => p.protocol !== "local_cli" && p.category !== "coding_plan" && p.category !== "local_cli",
      ),
    [presets],
  )
  const codingPlanPresets = useMemo(
    () => presets.filter((p) => p.category === "coding_plan"),
    [presets],
  )

  const apiProviders = useMemo(
    () =>
      (overview?.providers ?? []).filter((p) => !isAgentOrPlanProvider(p, presetById)),
    [overview, presetById],
  )
  const agentAndPlanProviders = useMemo(
    () =>
      (overview?.providers ?? []).filter((p) => isAgentOrPlanProvider(p, presetById)),
    [overview, presetById],
  )

  const filteredApiProviders = useMemo(() => {
    const q = platformSearch.trim().toLowerCase()
    if (!q) return apiProviders
    return apiProviders.filter(
      (p) =>
        p.name.toLowerCase().includes(q) ||
        p.preset_id.toLowerCase().includes(q) ||
        p.models.some((m) => m.id.toLowerCase().includes(q) || m.display_name.toLowerCase().includes(q)),
    )
  }, [apiProviders, platformSearch])

  const selectableApiTabProviders = useMemo(
    () => (personalMode ? (overview?.providers ?? []) : apiProviders),
    [apiProviders, overview, personalMode],
  )

  useEffect(() => {
    if (selectableApiTabProviders.length === 0) {
      setSelectedApiId(null)
      return
    }
    if (!selectedApiId || !selectableApiTabProviders.some((p) => p.id === selectedApiId)) {
      setSelectedApiId(selectableApiTabProviders[0].id)
    }
  }, [selectableApiTabProviders, selectedApiId])

  useEffect(() => {
    if (agentAndPlanProviders.length === 0) {
      setSelectedAgentId(null)
      return
    }
    if (!selectedAgentId || !agentAndPlanProviders.some((p) => p.id === selectedAgentId)) {
      setSelectedAgentId(agentAndPlanProviders[0].id)
    }
  }, [agentAndPlanProviders, selectedAgentId])

  const selectedApiProvider = useMemo(
    () => apiProviders.find((p) => p.id === selectedApiId) ?? null,
    [apiProviders, selectedApiId],
  )

  const visibleAddPresets = useMemo(() => {
    if (addingKind === "coding_plan") return codingPlanPresets
    return presetCategory === "all"
      ? apiPresets
      : apiPresets.filter((p) => p.category === presetCategory)
  }, [addingKind, apiPresets, codingPlanPresets, presetCategory])

  const selectedPreset = useMemo(
    () => presets.find((p) => p.id === selectedPresetId) ?? null,
    [presets, selectedPresetId],
  )

  const openAddForm = (kind: "api" | "coding_plan", presetId?: string) => {
    const pool = kind === "coding_plan" ? codingPlanPresets : apiPresets
    const target = (presetId && pool.find((p) => p.id === presetId)) || pool[0]
    if (!target) return
    setAddingKind(kind)
    setPresetCategory("all")
    setSelectedPresetId(target.id)
    setNewName(target.name)
    setNewProtocol(target.protocol)
    setNewBaseUrl(target.default_base_url)
    setNewApiKey("")
    setNotice(null)
    setError(null)
  }

  const handlePresetChange = (presetId: string) => {
    setSelectedPresetId(presetId)
    const preset = presets.find((p) => p.id === presetId)
    if (preset) {
      setNewName(preset.name)
      setNewProtocol(preset.protocol)
      setNewBaseUrl(preset.default_base_url)
    }
  }

  const guidedEntry = useRef(false)
  useEffect(() => {
    if ((!guided && initialTab !== "search") || guidedEntry.current || !overview || loading) return
    guidedEntry.current = true
    if (initialTab === "api" && !apiProviders.length) openAddForm("api", "deepseek")
    if (initialTab === "search") {
      const search = document.querySelector<HTMLElement>('[data-slot="web_search"]')
      if (search) {
        search.tabIndex = -1
        search.focus({preventScroll:true})
        search.scrollIntoView({block:"start"})
      }
    }
  }, [guided, initialTab, overview, loading, apiProviders.length])

  const creating = useRef(false)
  const handleCreateProvider = async (probe = false) => {
    if (creating.current) return
    creating.current = true
    const preset = presets.find((p) => p.id === selectedPresetId)
    setSavingAdd(true)
    setError(null)
    setNotice(null)
    try {
      const created = await createProviderConfig({
        preset_id: selectedPresetId,
        name: newName.trim() || preset?.name || selectedPresetId,
        protocol: newProtocol,
        base_url: newBaseUrl.trim(),
        api_key: newApiKey.trim(),
        enabled: true,
      })
      const kind = addingKind
      setAddingKind(null)
      setNewApiKey("")
      setNotice("已添加厂商。可在默认模型中查看对话配置。")
      await loadAll()
      if (kind === "coding_plan") {
        setActiveTab("agents")
        setSelectedAgentId(created.id)
      } else {
        setActiveTab("api")
        setSelectedApiId(created.id)
      }
      if (probe) await handleTest(created.id, true)
    } catch {
      setError("添加厂商失败，请检查名称、协议和 API 地址。")
    } finally {
      creating.current = false
      setSavingAdd(false)
    }
  }

  const startEditConn = (provider: ProviderConfig) => {
    setEditingConnId(provider.id)
    setEditName(provider.name)
    setEditProtocol(provider.protocol)
    setEditBaseUrl(provider.base_url)
    setEditApiKey("")
    setNotice(null)
    setError(null)
  }

  const handleSaveConn = async (provider: ProviderConfig) => {
    setSavingEdit(true)
    setError(null)
    setNotice(null)
    try {
      await updateProviderConfig(provider.id, {
        name: editName.trim() || provider.name,
        ...(provider.protocol === "local_cli"
          ? {}
          : {
              protocol: editProtocol,
              base_url: editBaseUrl.trim(),
              ...(editApiKey.trim() ? { api_key: editApiKey.trim() } : {}),
            }),
      })
      setEditingConnId(null)
      setEditApiKey("")
      setNotice(`已保存「${editName.trim() || provider.name}」连接配置。`)
      await loadAll()
    } catch (err) {
      setError(err instanceof Error ? err.message : "保存连接配置失败。")
    } finally {
      setSavingEdit(false)
    }
  }

  const handleToggleProviderEnabled = async (provider: ProviderConfig) => {
    setError(null)
    try {
      await updateProviderConfig(provider.id, { enabled: !provider.enabled })
      await loadAll()
    } catch (err) {
      setError(err instanceof Error ? err.message : "切换平台状态失败。")
    }
  }

  const handleDeleteProvider = async (provider: ProviderConfig) => {
    setError(null)
    try {
      await deleteProviderConfig(provider.id)
      setNotice(`已移除「${provider.name}」。`)
      await loadAll()
    } catch (err) {
      setError(err instanceof Error ? err.message : "移除平台失败。")
    }
  }

  const handleTest = async (providerId: string, justSaved = false) => {
    setTestingId(providerId)
    setError(null)
    setNotice(null)
    setTestResults((prev) => {
      const next = { ...prev }
      delete next[providerId]
      return next
    })
    try {
      const res = await testProviderConnection(providerId)
      if (res.ok) await loadAll()
      const prefix = justSaved ? "已保存。" : ""
      const message = res.ok ? prefix + "连接成功。" + (res.model_count ? "已同步 " + res.model_count + " 个模型。" : "")
        : prefix + "连接失败，请检查密钥、接口地址和网络后重试。"
      setTestResults(prev => ({ ...prev, [providerId]: { ...res, message } }))
    } catch {
      setTestResults(prev => ({ ...prev, [providerId]: {
        ok: false, models: [], latency_ms: 0, model_count: 0,
        message: (justSaved ? "已保存。" : "") + "连接失败，请检查配置后点「测试连接」重试。",
      } }))
    } finally {
      setTestingId(null)
    }
  }

  const handleRefreshModels = async (provider: ProviderConfig) => {
    setSyncingId(provider.id)
    setError(null)
    setNotice(null)
    try {
      const models = await refreshProviderModels(provider.id)
      const enabledCount = models.filter((m) => isModelEnabled(m)).length
      setNotice(
        `已同步「${provider.name}」共 ${models.length} 个模型，当前已启用 ${enabledCount} 个（其余可在「挑选模型」中按需勾选）。`,
      )
      await loadAll()
    } catch (err) {
      setError(`${err instanceof Error ? err.message : "同步模型目录失败。"} 已保留原有目录。`)
    } finally {
      setSyncingId(null)
    }
  }

  const handleAutoSelectMainstream = async (provider: ProviderConfig) => {
    setSavingModelsId(provider.id)
    setError(null)
    setNotice(null)
    try {
      const models = await autoSelectMainstreamModels(provider.id)
      const enabledCount = models.filter((m) => isModelEnabled(m)).length
      setNotice(
        `已为「${provider.name}」智能勾选 ${enabledCount} 个主流厂商最新文本模型（Anthropic / Google / OpenAI / DeepSeek / Qwen）。`,
      )
      await loadAll()
    } catch (err) {
      setError(err instanceof Error ? err.message : "智能挑选模型失败。")
    } finally {
      setSavingModelsId(null)
    }
  }

  const handleToggleSingleModel = async (provider: ProviderConfig, modelId: string, nextEnabled: boolean) => {
    setSavingModelsId(provider.id)
    setError(null)
    try {
      const nextModels = provider.models.map((m) =>
        m.id === modelId ? { ...m, enabled: nextEnabled } : m,
      )
      await updateProviderConfig(provider.id, { models: nextModels })
      await loadAll()
    } catch (err) {
      setError(err instanceof Error ? err.message : "更新模型启用状态失败。")
    } finally {
      setSavingModelsId(null)
    }
  }

  const handleAddCustomModel = async (provider: ProviderConfig) => {
    const mid = customModelId.trim()
    if (!mid) return
    setSavingModelsId(provider.id)
    setError(null)
    try {
      const existing = provider.models.find((m) => m.id === mid)
      const nextModels = existing
        ? provider.models.map((m) => (m.id === mid ? { ...m, enabled: true } : m))
        : [
            {
              id: mid,
              display_name: mid,
              enabled: true,
              input_modalities: ["text" as InputModality],
              output_modalities: ["text" as OutputModality],
              supports_vision: false,
              supports_reasoning: false,
              supports_tools: true,
              supports_web_search: false,
              reasoning_efforts: [],
              supports_structured_outputs: true,
              slots: ["chat" as CapabilitySlot],
            },
            ...provider.models,
          ]
      await updateProviderConfig(provider.id, { models: nextModels })
      setCustomModelId("")
      setNotice(`已启用模型「${mid}」。`)
      await loadAll()
    } catch (err) {
      setError(err instanceof Error ? err.message : "添加模型失败。")
    } finally {
      setSavingModelsId(null)
    }
  }

  const handleSaveModelCapabilities = async (provider: ProviderConfig, updated: ProviderModelEntry) => {
    setSavingModelsId(provider.id)
    setError(null)
    try {
      const inMods = updated.input_modalities?.length ? updated.input_modalities : (["text"] as InputModality[])
      const outMods = updated.output_modalities?.length ? updated.output_modalities : (["text"] as OutputModality[])
      const nextSlots: CapabilitySlot[] = []
      if (outMods.includes("image") && !outMods.includes("text")) {
        nextSlots.push("image_gen")
      } else if (outMods.includes("audio") && !outMods.includes("text")) {
        nextSlots.push("tts")
      } else {
        nextSlots.push("chat")
        if (inMods.includes("image")) nextSlots.push("vision")
        if (updated.supports_reasoning) nextSlots.push("reasoning")
        if (outMods.includes("image")) nextSlots.push("image_gen")
        if (outMods.includes("audio")) nextSlots.push("tts")
        if (updated.supports_web_search) nextSlots.push("web_search")
      }
      const normalized: ProviderModelEntry = {
        ...updated,
        input_modalities: inMods,
        output_modalities: outMods,
        supports_vision: inMods.includes("image"),
        reasoning_efforts: updated.supports_reasoning ? updated.reasoning_efforts : [],
        default_reasoning_effort: updated.supports_reasoning ? updated.default_reasoning_effort : null,
        slots: nextSlots,
      }
      const nextModels = provider.models.map((m) => (m.id === normalized.id ? normalized : m))
      await updateProviderConfig(provider.id, { models: nextModels })
      setEditingModelKey(null)
      setModelDraft(null)
      setNotice(`已更新模型「${normalized.display_name}」的输入/输出模态与能力标签。`)
      await loadAll()
    } catch (err) {
      setError(err instanceof Error ? err.message : "保存模型能力失败。")
    } finally {
      setSavingModelsId(null)
    }
  }

  const handleEnableLocalCli = async (cli: LocalCliStatus) => {
    setEnablingCliId(cli.preset_id)
    setError(null)
    setNotice(null)
    try {
      const cfg = await enableLocalCliProvider(cli.preset_id)
      setNotice(`已接入「${cfg.name}」，同步 ${cfg.models.length} 个模型。`)
      await loadAll()
      setSelectedAgentId(cfg.id)
    } catch (err) {
      setError(err instanceof Error ? err.message : "接入本机 CLI 失败。")
    } finally {
      setEnablingCliId(null)
    }
  }

  const handleTogglePersonalAgySharing = async (nextEnabled: boolean) => {
    setSavingAgySharing(true)
    setError(null)
    setNotice(null)
    try {
      const res = await setPersonalAgyCliSharing(nextEnabled)
      setOverview((prev) =>
        prev ? { ...prev, allow_personal_agy_cli: res.allow_personal_agy_cli } : prev,
      )
      setNotice(
        res.allow_personal_agy_cli
          ? "已开启 Antigravity CLI 个人联网共享（手机与个人联网端可只读调用纯文本模型与查看余额）。"
          : "已关闭 Antigravity CLI 个人联网共享，仅限电脑单机使用。",
      )
    } catch (err) {
      setError(err instanceof Error ? err.message : "更新个人联网共享设置失败。")
    } finally {
      setSavingAgySharing(false)
    }
  }

  const handleRefreshAgyUsage = async () => {
    setRefreshingAgyUsage(true)
    setError(null)
    try {
      const res = await fetchAgyCliUsage(true)
      setAgyUsageOverride(res.usage_summary ?? null)
      setNotice(
        res.usage_summary?.summary_text
          ? "已刷新 Antigravity CLI 只读余额。"
          : "当前未获取到余额信息，请确认电脑端已完成 agy login。",
      )
    } catch (err) {
      setError(err instanceof Error ? err.message : "刷新 Antigravity CLI 余额失败。")
    } finally {
      setRefreshingAgyUsage(false)
    }
  }

  const handleSlotChange = async (
    slot: CapabilitySlot,
    providerId: string | null,
    modelId: string,
    providerKind?: "codex_siwc",
  ) => {
    const before = lastSearchWrite.current
    setSavingSlots(true)
    setError(null)
    try {
      const slots = await saveCapabilitySlots([{
        slot,
        provider_kind: providerKind,
        provider_id: providerId,
        model_id: modelId,
      }])
      const latest = lastSearchWrite.current
      const merged = before === latest ? slots : withSearchConfig(slots, latest.config)
      setOverview((current) => current && { ...current, slots: merged })
      setNotice("默认模型已保存。")
    } catch (err) {
      setError(err instanceof Error ? err.message : "保存槽位失败。")
    } finally {
      setSavingSlots(false)
    }
  }

  // Reusable provider detail renderer (used in API Services right pane and Agent/Coding Plan detail)
  const renderProviderDetail = (provider: ProviderConfig, opts?: { isAgentOrPlan?: boolean }) => {
    const enabledModels = provider.models.filter((m) => isModelEnabled(m))
    const isAgg = isAggregatorProviderItem(provider, presetById)
    const testRes = testResults[provider.id]
    const isCatalogOpen = catalogOpenForId === provider.id
    const isEditingConn = editingConnId === provider.id
    const isSavingModels = savingModelsId === provider.id

    const vendorGroups = isAgg
      ? groupModelsByVendor(enabledModels)
      : [{ vendor: provider.preset_id, label: "已启用模型", items: enabledModels }]

    const filteredCatalog = provider.models.filter((m) => {
      const q = catalogSearch.trim().toLowerCase()
      if (
        q &&
        !m.id.toLowerCase().includes(q) &&
        !m.display_name.toLowerCase().includes(q) &&
        !(m.vendor || "").toLowerCase().includes(q)
      ) {
        return false
      }
      const outKind = getModelOutputKind(m)
      for (const f of catalogFilters) {
        if (f === "text" && outKind !== "text") return false
        if (f === "vision" && !(outKind === "text" && (m.supports_vision || (m.input_modalities ?? []).includes("image")))) return false
        if (f === "reasoning" && !(outKind === "text" && m.supports_reasoning)) return false
        if (f === "media_out" && !(outKind === "image" || outKind === "text_and_image" || outKind === "audio" || outKind === "video")) return false
        if (f === "free" && !m.is_free) return false
        if (f === "mainstream5" && !MAINSTREAM_FIVE.has((m.vendor || "").toLowerCase())) return false
      }
      return true
    })
    const pageSize = 60
    const pageCount = Math.max(1, Math.ceil(filteredCatalog.length / pageSize))
    const currentPage = Math.min(catalogPage, pageCount - 1)

    const renderModelRow = (m: ProviderModelEntry, mode: "enabled_list" | "catalog") => {
      const mKey = `${provider.id}::${m.id}`
      const isEditingCap = editingModelKey === mKey && modelDraft?.id === m.id
      const enabled = isModelEnabled(m)

      return (
        <div key={m.id} className="sn-mhub-model-item">
          <div className="sn-mhub-model-row">
            <div className="sn-mhub-model-left">
              <ProviderBrandIcon
                presetId={provider.preset_id}
                protocol={provider.protocol}
                vendor={m.vendor}
                modelId={m.id}
                size={18}
              />
              <div className="sn-mhub-model-text">
                <span className="sn-mhub-model-name" title={m.display_name}>
                  {m.display_name}
                </span>
                <small className="sn-channel-label">
                  {m.vendor || "厂商未标明"} · 经 {provider.name}
                  {!provider.enabled || m.enabled === false ? " · 已停用" :
                    !m.slots?.length || !m.input_modalities?.length ? " · 能力待确认" : ""}
                </small>
                {m.display_name !== m.id && (
                  <span className="sn-mhub-model-id" title={m.id}>
                    {m.id}
                  </span>
                )}
              </div>
            </div>

            <div className="sn-mhub-model-right">
              <ModelCapabilityBadges model={m} />
              {!personalMode && (
                <>
                  <button
                    type="button"
                    className={`sn-mhub-icon-op${isEditingCap ? " is-active" : ""}`}
                    title="设置输入/输出模态与能力标签"
                    onClick={() => {
                      if (isEditingCap) {
                        setEditingModelKey(null)
                        setModelDraft(null)
                      } else {
                        setEditingModelKey(mKey)
                        setModelDraft({
                          ...m,
                          input_modalities: [...(m.input_modalities ?? ["text"])],
                          output_modalities: [...(m.output_modalities ?? ["text"])],
                        })
                      }
                    }}
                  >
                    <Settings2 size={13.5} />
                  </button>
                  {mode === "enabled_list" ? (
                    <button
                      type="button"
                      className="sn-mhub-icon-op is-remove"
                      disabled={isSavingModels}
                      title="停用（从常用列表移出，不删除目录）"
                      onClick={() => void handleToggleSingleModel(provider, m.id, false)}
                    >
                      <Minus size={14} />
                    </button>
                  ) : (
                    <button
                      type="button"
                      className={`sn-mhub-pick-btn${enabled ? " is-picked" : ""}`}
                      disabled={isSavingModels}
                      onClick={() => void handleToggleSingleModel(provider, m.id, !enabled)}
                      data-testid={`catalog-toggle-${m.id}`}
                    >
                      {enabled ? (
                        <>
                          <Check size={12} />
                          <span>已启用</span>
                        </>
                      ) : (
                        <>
                          <Plus size={12} />
                          <span>启用</span>
                        </>
                      )}
                    </button>
                  )}
                </>
              )}
            </div>
          </div>

          {isEditingCap && modelDraft && (
            <div className="sn-mhub-cap-editor">
              <div className="sn-mhub-cap-row">
                <span className="sn-mhub-cap-label">输入模态</span>
                <div className="sn-mhub-cap-checks">
                  {INPUT_MODALITY_OPTIONS.map((opt) => {
                    const checked = (modelDraft.input_modalities ?? ["text"]).includes(opt.id)
                    return (
                      <label key={opt.id} className="sn-mhub-cap-chip">
                        <input
                          type="checkbox"
                          checked={checked}
                          onChange={(e) => {
                            const cur = new Set<InputModality>(modelDraft.input_modalities ?? ["text"])
                            if (e.target.checked) cur.add(opt.id)
                            else cur.delete(opt.id)
                            if (cur.size === 0) cur.add("text")
                            setModelDraft({ ...modelDraft, input_modalities: Array.from(cur) })
                          }}
                        />
                        <span>{opt.label}</span>
                      </label>
                    )
                  })}
                </div>
              </div>
              <div className="sn-mhub-cap-row">
                <span className="sn-mhub-cap-label">输出模态</span>
                <div className="sn-mhub-cap-checks">
                  {OUTPUT_MODALITY_OPTIONS.map((opt) => {
                    const checked = (modelDraft.output_modalities ?? ["text"]).includes(opt.id)
                    return (
                      <label key={opt.id} className="sn-mhub-cap-chip">
                        <input
                          type="checkbox"
                          checked={checked}
                          onChange={(e) => {
                            const cur = new Set<OutputModality>(modelDraft.output_modalities ?? ["text"])
                            if (e.target.checked) cur.add(opt.id)
                            else cur.delete(opt.id)
                            if (cur.size === 0) cur.add("text")
                            setModelDraft({ ...modelDraft, output_modalities: Array.from(cur) })
                          }}
                        />
                        <span>{opt.label}</span>
                      </label>
                    )
                  })}
                </div>
              </div>
              <div className="sn-mhub-cap-row">
                <span className="sn-mhub-cap-label">推理扩展</span>
                <div className="sn-mhub-cap-switches">
                  <label className="sn-mhub-cap-switch-item">
                    <span>深度推理</span>
                    <SettingSwitch
                      checked={modelDraft.supports_reasoning}
                      onChange={(e) =>
                        setModelDraft({ ...modelDraft, supports_reasoning: e.target.checked })
                      }
                    />
                  </label>
                  <label className="sn-mhub-cap-switch-item">
                    <span>工具调用</span>
                    <SettingSwitch
                      checked={Boolean(modelDraft.supports_tools)}
                      onChange={(e) =>
                        setModelDraft({ ...modelDraft, supports_tools: e.target.checked })
                      }
                    />
                  </label>
                  <label className="sn-mhub-cap-switch-item">
                    <span>联网搜索</span>
                    <SettingSwitch
                      disabled={modelDraft.web_search_mode === "native"}
                      checked={Boolean(modelDraft.supports_web_search)}
                      onChange={(e) =>
                        setModelDraft({ ...modelDraft, supports_web_search: e.target.checked, web_search_mode: e.target.checked ? "optional" : "none" })
                      }
                    />
                  </label>
                </div>
              </div>
              <div className="sn-mhub-cap-actions">
                <button
                  type="button"
                  className="sn-v2-btn is-primary"
                  disabled={isSavingModels}
                  onClick={() => void handleSaveModelCapabilities(provider, modelDraft)}
                >
                  保存模态能力
                </button>
                <button
                  type="button"
                  className="sn-v2-btn"
                  onClick={() => {
                    setEditingModelKey(null)
                    setModelDraft(null)
                  }}
                >
                  取消
                </button>
              </div>
            </div>
          )}
        </div>
      )
    }

    return (
      <div className="sn-mhub-detail" data-testid={`provider-detail-${provider.id}`}>
        <div className="sn-mhub-detail-head">
          <div className="sn-mhub-detail-title">
            <ProviderBrandIcon presetId={provider.preset_id} protocol={provider.protocol} size={22} />
            <div>
              <div className="sn-mhub-detail-name-row">
                <strong>{provider.name}</strong>
                <span className={`sn-v2-tag${opts?.isAgentOrPlan ? " is-plan" : ""}`}>
                  {PROTOCOL_LABELS[provider.protocol] ?? provider.protocol}
                </span>
                {presetById.get(provider.preset_id)?.category === "coding_plan" && (
                  <span className="sn-v2-tag is-plan">Coding Plan</span>
                )}
              </div>
              <div className="sn-mhub-detail-sub">
                {provider.protocol === "local_cli"
                  ? personalMode
                    ? "已开启个人联网只读共享（纯文本对话与 Forge 编排；防工具沙箱与并发保护已启用）"
                    : "本机智能体 CLI（复用本机登录态）"
                  : `${provider.base_url || "默认端点"} · 密钥：${provider.has_api_key ? provider.api_key_masked : "未配置"}`}
              </div>
            </div>
          </div>

          {!personalMode && (
            <div className="sn-mhub-detail-ops">
              <SettingSwitch
                checked={provider.enabled}
                aria-label={provider.enabled ? "停用该平台" : "启用该平台"}
                title={provider.enabled ? "停用该平台" : "启用该平台"}
                testId={`provider-enabled-switch-${provider.id}`}
                onChange={() => void handleToggleProviderEnabled(provider)}
              />
            </div>
          )}
        </div>

        {/* Action bar */}
        <div className="sn-mhub-action-bar">
          {!personalMode && (
            <>
              <button
                type="button"
                className="sn-v2-btn"
                onClick={() => (isEditingConn ? setEditingConnId(null) : startEditConn(provider))}
              >
                <Sliders size={13} />
                <span>{isEditingConn ? "收起连接配置" : "编辑连接 / 密钥"}</span>
              </button>
              <button
                type="button"
                className="sn-v2-btn"
                disabled={testingId === provider.id}
                onClick={() => void handleTest(provider.id)}
              >
                <Zap size={13} />
                <span>{testingId === provider.id ? "测试中…" : "测试连接"}</span>
              </button>
            </>
          )}
          <button
            type="button"
            className="sn-v2-btn"
            disabled={syncingId === provider.id || (personalMode && !provider.enabled)}
            onClick={() => void handleRefreshModels(provider)}
            data-testid={`sync-models-btn-${provider.id}`}
          >
            <RefreshCw size={13} />
            <span>{syncingId === provider.id ? "同步中…" : "刷新模型目录"}</span>
          </button>
          {!personalMode && (
            <button
              type="button"
              className="sn-v2-btn is-danger"
              onClick={() => void handleDeleteProvider(provider)}
            >
              <Trash2 size={13} />
              <span>移除</span>
            </button>
          )}
        </div>

        {personalMode && provider.protocol === "local_cli" && provider.preset_id === "agy_cli" && (() => {
          const agyCliEntry = (overview?.local_clis ?? []).find((c) => c.preset_id === "agy_cli")
          const usageSummary = agyUsageOverride !== undefined ? agyUsageOverride : (agyCliEntry?.usage_summary ?? null)
          return (
            <div className="sn-mhub-personal-usage" data-testid="personal-agy-usage-box">
              <div className="sn-mhub-personal-usage-head">
                <div>
                  <span className="sn-mhub-personal-usage-label">只读剩余额度</span>
                  <div className="sn-mhub-personal-usage-text" data-testid="personal-agy-usage-text">
                    {usageSummary?.summary_text || "点击右侧按钮获取当前只读余额"}
                  </div>
                </div>
                <button
                  type="button"
                  className="sn-v2-btn"
                  disabled={refreshingAgyUsage}
                  onClick={() => void handleRefreshAgyUsage()}
                  data-testid="refresh-agy-usage-btn"
                >
                  <RefreshCw size={13} />
                  <span>{refreshingAgyUsage ? "刷新中…" : "刷新余额"}</span>
                </button>
              </div>
              {usageSummary && usageSummary.buckets.length > 0 && (
                <div className="sn-mhub-personal-usage-buckets">
                  {usageSummary.buckets.map((bucket, idx) => (
                    <span key={`${bucket.group}-${bucket.window}-${idx}`} className="sn-mhub-personal-usage-chip">
                      <strong>{bucket.group}</strong>
                      <span>
                        {bucket.window === "5h" ? "5h" : bucket.window === "weekly" ? "周" : bucket.window} 剩 {bucket.remaining_percent}%
                      </span>
                    </span>
                  ))}
                </div>
              )}
            </div>
          )
        })()}

        {testRes && (
          <div role="status" className={`sn-v2-test-res ${testRes.ok ? "is-ok" : "is-err"}`}>
            {testRes.message}
          </div>
        )}

        {isEditingConn && (
          <div className="sn-v2-form">
            <label className="sn-v2-field">
              <span>显示名称</span>
              <input value={editName} onChange={(e) => setEditName(e.target.value)} />
            </label>
            {provider.protocol !== "local_cli" && (
              <>
                <div className="sn-v2-field">
                  <span>接口协议</span>
                  <SelectDropdown<ProviderProtocol>
                    ariaLabel="接口协议"
                    width="full"
                    options={EDITABLE_PROTOCOLS.map((proto) => ({
                      value: proto.id,
                      label: proto.label,
                    }))}
                    value={editProtocol}
                    onChange={(val) => setEditProtocol(val)}
                  />
                </div>
                <label className="sn-v2-field">
                  <span>API 地址</span>
                  <input value={editBaseUrl} onChange={(e) => setEditBaseUrl(e.target.value)} />
                </label>
                <label className="sn-v2-field">
                  <span>新 API Key（留空则保持原密钥不变）</span>
                  <SecretPasswordInput
                    value={editApiKey}
                    onChange={(e) => setEditApiKey(e.target.value)}
                    placeholder="仅需更换时填写"
                  />
                </label>
              </>
            )}
            <div className="sn-v2-actions">
              <button
                type="button"
                className="sn-v2-btn is-primary"
                disabled={savingEdit}
                onClick={() => void handleSaveConn(provider)}
              >
                {savingEdit ? "保存中…" : "保存连接"}
              </button>
              <button
                type="button"
                className="sn-v2-btn"
                onClick={() => setEditingConnId(null)}
              >
                取消
              </button>
            </div>
          </div>
        )}

        {/* Models Management Toolbar */}
        <div className="sn-mhub-models-head">
          <div className="sn-mhub-models-title">
            <strong>已启用模型</strong>
            <span className="sn-v2-pill is-ok">
              {enabledModels.length} / {provider.models.length}
            </span>
          </div>
          <div className="sn-mhub-models-ops">
            {!personalMode && isAgg && provider.models.length > 0 && (
              <button
                type="button"
                className="sn-v2-btn"
                disabled={isSavingModels}
                onClick={() => void handleAutoSelectMainstream(provider)}
                title="自动只保留 Anthropic / Google / OpenAI / DeepSeek / Qwen 各系列最新文本模型"
                data-testid={`auto-select-btn-${provider.id}`}
              >
                <Sparkles size={13} />
                <span>智能选主流最新</span>
              </button>
            )}
            <button
              type="button"
              className={`sn-v2-btn${isCatalogOpen ? " is-primary" : ""}`}
              onClick={() => {
                setCatalogOpenForId(isCatalogOpen ? null : provider.id)
              setCatalogSearch("")
              setCatalogPage(0)
                setCatalogFilters([])
              }}
              data-testid={`manage-models-btn-${provider.id}`}
            >
              <Search size={13} />
              <span>{isCatalogOpen ? "返回已启用清单" : personalMode ? `浏览全部目录 (${provider.models.length})` : `挑选 / 管理全部 (${provider.models.length})`}</span>
            </button>
          </div>
        </div>

        {/* Manual quick add model */}
        {!personalMode && <div className="sn-mhub-quick-add">
          <input
            type="text"
            placeholder="手动补充自定义模型 ID（例如 deepseek/deepseek-v4.1-flash）"
            value={customModelId}
            onChange={(e) => setCustomModelId(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter") {
                e.preventDefault()
                void handleAddCustomModel(provider)
              }
            }}
          />
          <button
            type="button"
            className="sn-v2-btn"
            disabled={isSavingModels || !customModelId.trim()}
            onClick={() => void handleAddCustomModel(provider)}
          >
            <Plus size={13} />
            <span>加入并启用</span>
          </button>
        </div>}

        {isCatalogOpen ? (
          /* Full searchable catalog picker */
          <div className="sn-mhub-catalog-panel" data-testid="provider-model-catalog">
            <div className="sn-mhub-catalog-search">
              <Search size={14} />
              <input
                type="text"
                placeholder="搜索模型名称、ID 或厂商（如 deepseek / claude / gemini / qwen / gpt）…"
                value={catalogSearch}
                onChange={(e) => { setCatalogSearch(e.target.value); setCatalogPage(0) }}
              />
            </div>
            <TagPicker
              ariaLabel="组合筛选模型能力"
              placeholder="点击或输入筛选条件（可多选组合，如 主流 5 厂 + 深度推理 + 免费）…"
              selected={catalogFilters}
              options={[
                { value: "mainstream5", label: "主流 5 厂", group: "厂商" },
                { value: "text", label: "仅文本对话", group: "模态" },
                { value: "vision", label: "多模态视觉", group: "能力" },
                { value: "reasoning", label: "深度推理", group: "能力" },
                { value: "media_out", label: "图像 / 音频 / 视频", group: "模态" },
                { value: "free", label: "免费", group: "价格" },
              ]}
              onChange={(next) => {
                setCatalogFilters(next as Array<Exclude<ModelCatalogFilter, "all">>)
                setCatalogPage(0)
              }}
            />
            <div className="sn-mhub-catalog-list">
              {filteredCatalog.length === 0 ? (
                <p className="sn-v2-empty" style={{ padding: "14px 8px", textAlign: "center" }}>
                  没有匹配筛选条件的模型。
                </p>
              ) : (
                filteredCatalog.slice(currentPage * pageSize, (currentPage + 1) * pageSize).map((m) => renderModelRow(m, "catalog"))
              )}
            </div>
            {pageCount > 1 && (
              <nav className="sn-mhub-catalog-pagination" aria-label="模型目录分页">
                <Button type="button" size="sm" variant="outline" disabled={currentPage === 0}
                  onClick={() => setCatalogPage(currentPage - 1)}>上一页</Button>
                <span aria-live="polite">第 {currentPage + 1} / {pageCount} 页 · 共 {filteredCatalog.length} 个模型</span>
                <Button type="button" size="sm" variant="outline" disabled={currentPage + 1 === pageCount}
                  onClick={() => setCatalogPage(currentPage + 1)}>下一页</Button>
              </nav>
            )}
          </div>
        ) : enabledModels.length === 0 ? (
          <div className="sn-mhub-empty-box">
            <p className="sn-v2-empty">
              该平台当前未启用任何模型。点击上方「挑选 / 管理全部」或「智能选主流最新」勾选你想使用的模型。
            </p>
          </div>
        ) : (
          /* Clean enabled-only list grouped by real model vendor */
          <div className="sn-mhub-vendor-groups">
            {vendorGroups.map((grp) => {
              const gKey = `${provider.id}:${grp.vendor}`
              const collapsed = Boolean(collapsedVendors[gKey])
              return (
                <div key={grp.vendor} className="sn-mhub-vendor-group">
                  {isAgg && (
                    <button
                      type="button"
                      className="sn-mhub-vendor-head"
                      onClick={() =>
                        setCollapsedVendors((prev) => ({ ...prev, [gKey]: !prev[gKey] }))
                      }
                    >
                      {collapsed ? <ChevronRight size={14} /> : <ChevronDown size={14} />}
                      <ProviderBrandIcon vendor={grp.vendor} size={15} />
                      <span>{grp.label}</span>
                      <span className="sn-mhub-vendor-count">{grp.items.length}</span>
                    </button>
                  )}
                  {!collapsed && (
                    <div className="sn-mhub-model-list">
                      {grp.items.map((m) => renderModelRow(m, "enabled_list"))}
                    </div>
                  )}
                </div>
              )
            })}
          </div>
        )}
      </div>
    )
  }

  // Reusable add-provider card
  const renderAddProviderForm = () => {
    if (!addingKind) return null
    return (
      <div className="sn-v2-form" data-testid="add-provider-form">
        <div className="sn-v2-section-head">
          <strong>{addingKind === "coding_plan" ? "添加编程套餐（Coding Plan）" : "添加 API 模型平台"}</strong>
          {addingKind === "api" && (
            <div className="sn-v2-cat-tabs" role="tablist">
              {API_PRESET_CATEGORIES.map((cat) => (
                <button
                  key={cat.id}
                  type="button"
                  className={`sn-v2-cat-tab${presetCategory === cat.id ? " is-active" : ""}`}
                  onClick={() => setPresetCategory(cat.id)}
                >
                  {cat.label}
                </button>
              ))}
            </div>
          )}
        </div>

        <div className="sn-v2-preset-grid">
          {visibleAddPresets.map((p) => (
            <button
              key={p.id}
              type="button"
              className={`sn-v2-preset-btn${selectedPresetId === p.id ? " is-selected" : ""}`}
              onClick={() => handlePresetChange(p.id)}
            >
              <ProviderBrandIcon presetId={p.id} protocol={p.protocol} size={16} />
              <span className="sn-v2-preset-name">{p.name}</span>
              {p.category === "coding_plan" && <span className="sn-v2-preset-badge">套餐</span>}
              {p.category === "aggregator" && <span className="sn-v2-preset-badge">聚合</span>}
            </button>
          ))}
        </div>

        {selectedPreset?.description && (
          <p className="sn-v2-desc">{selectedPreset.description}</p>
        )}

        <label className="sn-v2-field">
          <span>显示名称</span>
          <input value={newName} onChange={(e) => setNewName(e.target.value)} placeholder="例如 OpenRouter / 智谱 Coding Plan" />
        </label>
        <div className="sn-v2-field">
          <span>接口协议</span>
          <SelectDropdown<ProviderProtocol>
            ariaLabel="接口协议"
            triggerTestId="add-provider-protocol-select"
            width="full"
            options={EDITABLE_PROTOCOLS.map((proto) => ({
              value: proto.id,
              label: proto.label,
            }))}
            value={newProtocol}
            onChange={(val) => setNewProtocol(val)}
          />
        </div>
        <label className="sn-v2-field">
          <span>API 地址</span>
          <input value={newBaseUrl} onChange={(e) => setNewBaseUrl(e.target.value)} placeholder="https://..." />
        </label>
        <label className="sn-v2-field">
          <span>{selectedPreset?.requires_api_key ? "API Key" : "API Key（可留空）"}</span>
          <SecretPasswordInput
            value={newApiKey}
            onChange={(e) => setNewApiKey(e.target.value)}
            placeholder="本机 AES-256-GCM 加密保存"
          />
        </label>
        <div className="sn-v2-actions">
          <button
            type="button"
            className="sn-v2-btn is-primary"
            disabled={savingAdd}
            onClick={() => void handleCreateProvider(true)}
          >
            {savingAdd ? "保存中…" : "保存并测试连接"}
          </button>
          <button type="button" className="sn-v2-btn" disabled={savingAdd} onClick={() => void handleCreateProvider()}>
            确认添加
          </button>
          <button type="button" className="sn-v2-btn" disabled={savingAdd} onClick={() => setAddingKind(null)}>
            取消
          </button>
        </div>
      </div>
    )
  }

  if (loading && !overview) {
    return <p className="sn-v2-loading">正在加载模型与厂商注册表…</p>
  }

  const allProviders = overview?.providers ?? []
  const localClis = overview?.local_clis ?? []
  const detectedClis = localClis.filter((c) => c.detected)
  const undetectedClis = localClis.filter((c) => !c.detected)
  const renderCli = (cli: typeof localClis[number]) => {
    const isReady = Boolean(cli.launchable ?? cli.detected)
    const isConnected = Boolean(cli.configured_provider_id)
    return (
      <div
        key={cli.preset_id}
        data-testid={`local-cli-card-${cli.preset_id}`}
        className={`sn-mhub-cli-card${isConnected ? " is-connected" : ""}${!isReady ? " is-unavailable" : ""}`}
      >
        <div className="sn-mhub-cli-head">
          <span className="sn-v2-heading-with-icon">
            <ProviderBrandIcon presetId={cli.preset_id} protocol="local_cli" size={18} />
            <strong>{cli.name}</strong>
          </span>
          <span
            className={`sn-v2-pill${isReady ? " is-ok" : cli.detected ? " is-warn" : ""}`}
          >
            {isReady ? (isConnected ? "已接入" : "已检测到") : cli.detected ? "待配置" : "未安装"}
          </span>
        </div>
        <p className="sn-v2-cli-muted">{cli.description}</p>
        {cli.usage_summary?.summary_text && (
          <div className="sn-mhub-cli-usage" data-testid={`cli-usage-${cli.preset_id}`}>
            <span>只读剩余额度：</span>
            <strong>{cli.usage_summary.summary_text}</strong>
          </div>
        )}
        {cli.binary_path && !personalMode && (
          <code className="sn-mhub-cli-path" title={cli.binary_path}>
            {cli.binary_path}
          </code>
        )}
        {!personalMode && !remote && cli.preset_id === "agy_cli" && (
          <div className="sn-mhub-cli-sharing" data-testid="agy-personal-sharing-box">
            <label className="sn-mhub-cli-sharing-head">
              <span className="sn-mhub-cli-sharing-title">允许个人联网（手机端）共享使用</span>
              <SettingSwitch
                aria-label="允许个人联网（手机端）共享使用"
                disabled={savingAgySharing}
                checked={Boolean(overview?.allow_personal_agy_cli)}
                onChange={(e) => void handleTogglePersonalAgySharing(e.target.checked)}
                testId="agy-personal-sharing-switch"
              />
            </label>
            <p className="sn-mhub-cli-sharing-desc">
              开启后，你的手机和个人联网客户端可只读调用本机已登录的 Antigravity 纯文本模型与查看余额（仍保留全部防工具沙箱隔离与并发保护；公共云端始终禁用）。
            </p>
          </div>
        )}
        <div className="sn-mhub-cli-foot">
          {isReady ? (
            <button
              type="button"
              className={`sn-v2-btn${isConnected ? "" : " is-primary"}`}
              disabled={enablingCliId === cli.preset_id}
              onClick={() => void handleEnableLocalCli(cli)}
              data-testid={`enable-cli-btn-${cli.preset_id}`}
            >
              {enablingCliId === cli.preset_id
                ? "同步中…"
                : isConnected
                  ? "刷新模型目录"
                  : "一键接入"}
            </button>
          ) : (
            <span className="sn-v2-cli-muted">
              {cli.status_message || `未检测到 ${cli.binary}`}
            </span>
          )}
        </div>
      </div>
    )
  }
  const codex = overview?.codex_siwc
  const slots = overview?.slots ?? []
  const slotMeta = overview?.slot_metadata ?? {}

  return (
    <div className="sn-v2-panel sn-mhub-root" data-testid="providers-settings-panel">
      {personalMode && (
        <div className="sn-v2-banner" role="note" data-testid="personal-providers-notice">
          个人联网下可自由切换默认模型与刷新目录；新增或修改 API Key 请切回电脑单机模式。
          {!overview?.allow_personal_agy_cli && (
            <> 如需在个人联网下共享本机 Antigravity CLI，请在电脑单机模式设置中显式开启。</>
          )}
        </div>
      )}
      {/* Three-section top switcher (Cherry Studio + Orca clear separation) */}
      <div className="sn-mhub-top-tabs" role="tablist" aria-label="模型管理分区">
        {personalMode ? (
          <>
            <button
              type="button"
              role="tab"
              aria-selected={activeTab === "slots"}
              className={`sn-mhub-top-tab${activeTab === "slots" ? " is-active" : ""}`}
              onClick={() => {
                setActiveTab("slots")
                setAddingKind(null)
              }}
              data-testid="settings-tab-slots"
            >
              <Sliders size={14} />
              <span>能力槽位分配</span>
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={activeTab === "api"}
              className={`sn-mhub-top-tab${activeTab === "api" ? " is-active" : ""}`}
              onClick={() => {
                setActiveTab("api")
                setAddingKind(null)
              }}
              data-testid="settings-tab-api"
            >
              <Cloud size={14} />
              <span>已配厂商（只读概览）</span>
              <span className="sn-mhub-tab-count">{allProviders.length}</span>
            </button>
          </>
        ) : (
          <>
            <button
              type="button"
              role="tab"
              aria-selected={activeTab === "api"}
              className={`sn-mhub-top-tab${activeTab === "api" ? " is-active" : ""}`}
              onClick={() => {
                setActiveTab("api")
                setAddingKind(null)
              }}
              data-testid="settings-tab-api"
            >
              <Cloud size={14} />
              <span>模型服务（纯 API）</span>
              <span className="sn-mhub-tab-count">{apiProviders.length}</span>
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={activeTab === "agents"}
              className={`sn-mhub-top-tab${activeTab === "agents" ? " is-active" : ""}`}
              onClick={() => {
                setActiveTab("agents")
                setAddingKind(null)
              }}
              data-testid="settings-tab-agents"
            >
              <Bot size={14} />
              <span>{remote ? codex?.enabled ? "订阅与套餐" : "编程套餐" : "智能体与订阅"}</span>
              <span className="sn-mhub-tab-count">
                {agentAndPlanProviders.length + (codex?.available ? 1 : 0)}
              </span>
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={activeTab === "slots"}
              className={`sn-mhub-top-tab${activeTab === "slots" ? " is-active" : ""}`}
              onClick={() => {
                setActiveTab("slots")
                setAddingKind(null)
              }}
              data-testid="settings-tab-slots"
            >
              <Sliders size={14} />
              <span>默认模型</span>
            </button>
          </>
        )}
      </div>

      {error && (
        <div className="sn-v2-banner is-error" role="alert">
          {error}
        </div>
      )}
      {notice && (
        <div className="sn-v2-banner is-ok" role="status">
          {notice}
        </div>
      )}

      {/* ==================== TAB 1: API MODEL SERVICES ==================== */}
      {activeTab === "api" && (() => {
        const displayProviders = personalMode
          ? allProviders.filter((p) => {
              const q = platformSearch.trim().toLowerCase()
              if (!q) return true
              return (
                p.name.toLowerCase().includes(q) ||
                p.preset_id.toLowerCase().includes(q) ||
                p.models.some((m) => m.id.toLowerCase().includes(q) || m.display_name.toLowerCase().includes(q))
              )
            })
          : filteredApiProviders
        const displaySelected = personalMode
          ? (allProviders.find((p) => p.id === selectedApiId) ?? allProviders[0] ?? null)
          : selectedApiProvider
        return (
        <div className="sn-mhub-split" data-testid="settings-api-services">
          <aside className="sn-mhub-sidebar">
            <div className="sn-mhub-side-search">
              <Search size={13} />
              <input
                type="text"
                placeholder="搜索平台…"
                value={platformSearch}
                onChange={(e) => setPlatformSearch(e.target.value)}
              />
            </div>

            <div className="sn-mhub-side-list">
              {displayProviders.length === 0 ? (
                <p className="sn-v2-cli-muted" style={{ padding: "10px 6px" }}>
                  {personalMode
                    ? "当前尚未在电脑单机模式下配置任何 API 厂商。"
                    : "暂未添加纯 API 平台，点击下方添加 OpenRouter、DeepSeek、Gemini 等。"}
                </p>
              ) : (
                displayProviders.map((prov) => {
                  const active = prov.id === displaySelected?.id && !addingKind
                  const enabledCount = prov.models.filter((m) => isModelEnabled(m)).length
                  return (
                    <button
                      key={prov.id}
                      type="button"
                      className={`sn-mhub-side-item${active ? " is-active" : ""}`}
                      onClick={() => {
                        setAddingKind(null)
                        setSelectedApiId(prov.id)
                      }}
                    >
                      <ProviderBrandIcon presetId={prov.preset_id} protocol={prov.protocol} size={17} />
                      <span className="sn-mhub-side-name">{prov.name}</span>
                      <span className="sn-mhub-side-meta">{enabledCount}</span>
                      <span
                        className={`sn-mhub-status-dot${prov.enabled ? " is-on" : ""}`}
                        title={prov.enabled ? "已启用" : "已停用"}
                      />
                    </button>
                  )
                })
              )}
            </div>

            {!personalMode && (
              <button
                type="button"
                className="sn-mhub-side-add"
                onClick={() => openAddForm("api", "openrouter")}
                data-testid="add-api-provider-btn"
              >
                <Plus size={14} />
                <span>添加 API 服务商</span>
              </button>
            )}
          </aside>

          <div className="sn-mhub-main">
            {!personalMode && addingKind === "api" ? (
              renderAddProviderForm()
            ) : displaySelected ? (
              renderProviderDetail(displaySelected, { isAgentOrPlan: false })
            ) : (
              <div className="sn-mhub-empty-box">
                <p className="sn-v2-empty">
                  {personalMode
                    ? "尚未配置模型厂商。请切回电脑单机模式，在「模型与厂商」中添加并启用。"
                    : "左侧管理所有按量付费的纯 API 厂商与聚合平台（如 OpenRouter、DeepSeek、OpenAI、Gemini、硅基流动、本地 Ollama）。"}
                </p>
                {!personalMode && (
                  <button
                    type="button"
                    className="sn-v2-btn is-primary"
                    onClick={() => openAddForm("api", "openrouter")}
                  >
                    <Plus size={13} />
                    <span>添加第一个 API 服务商</span>
                  </button>
                )}
              </div>
            )}
          </div>
        </div>
        )
      })()}

      {/* ==================== TAB 2: AGENTS, SUBSCRIPTIONS & CODING PLANS ==================== */}
      {activeTab === "agents" && (
        <div className="sn-mhub-agents-view" data-testid="settings-agents-view">
          {remote ? (codex?.enabled && <p className="sn-v2-desc" role="status">
            {codex.available ? "已复用电脑端 Codex 订阅（登录管理请在电脑端操作）" :
              "电脑端 Codex 订阅未登录或已过期（登录管理请在电脑端操作）"}
          </p>) : <>
          <p className="sn-v2-desc">
            此分区集中管理你的 <strong>官方订阅账户</strong>、<strong>本机编程智能体 CLI</strong> 与{" "}
            <strong>包月 Coding Plan 编程套餐</strong>，与左侧按量计费的纯 API 完全分离，避免额度混淆。
          </p>

          {/* 1. Official Codex SIWC Subscription */}
          <section className="sn-v2-section">
            <div className="sn-v2-section-head">
              <h4 className="sn-v2-heading-with-icon">
                <ProviderBrandIcon presetId="codex_siwc" size={17} />
                <span>Codex 官方订阅（ExamNotebook 独立授权）</span>
              </h4>
            </div>
            <CodexLogin />
          </section>

          {/* 2. Local Coding CLI Agents (only genuinely usable entries) */}
          <section className="sn-v2-section" data-testid="local-cli-section">
            <div className="sn-v2-section-head">
              <h4>本机订阅 / CLI（单机纯文本通道）</h4>
              <span className="sn-v2-pill">
                可用 {localClis.filter((c) => Boolean(c.launchable ?? c.detected)).length} / {localClis.length}
              </span>
            </div>
            {localClis.length === 0 ? (
              <p className="sn-v2-cli-muted">
                当前未检测到可用的本机订阅 CLI；如需稳定全功能体验，请在左侧「模型服务（纯 API）」中添加 Google Gemini 等 API 服务商。
              </p>
            ) : detectedClis.length === 0 ? (
              <div className="sn-mhub-cli-grid">{undetectedClis.map(renderCli)}</div>
            ) : (
              <>
                <div className="sn-mhub-cli-grid">{detectedClis.map(renderCli)}</div>
                {undetectedClis.length > 0 && (
                  <details>
                    <summary>未安装的 CLI（{undetectedClis.length}）</summary>
                    <div className="sn-mhub-cli-grid">{undetectedClis.map(renderCli)}</div>
                  </details>
                )}
              </>
            )}
          </section>

          </>}
          {/* 3. Coding Plans & Connected Agent Details (Orca style) */}
          <section className="sn-v2-section">
            <div className="sn-v2-section-head">
              <h4>{remote ? "编程套餐（Coding Plan）" : "已接入的智能体与编程套餐（Coding Plan）"}</h4>
              <button
                type="button"
                className="sn-v2-btn is-primary"
                onClick={() => openAddForm("coding_plan", "zhipu_coding")}
                data-testid="add-coding-plan-btn"
              >
                <Plus size={13} />
                <span>添加 Coding Plan 套餐</span>
              </button>
            </div>

            {addingKind === "coding_plan" && renderAddProviderForm()}

            {agentAndPlanProviders.length === 0 ? (
              <p className="sn-v2-empty">
                尚未接入{!remote && "本机智能体或 "}Coding Plan（如智谱 GLM Coding Plan、百炼 Coding Plan、Claude / MiniMax Coding Plan）。
              </p>
            ) : (
              <div className="sn-mhub-split">
                <aside className="sn-mhub-sidebar is-compact">
                  <div className="sn-mhub-side-list">
                    {agentAndPlanProviders.map((prov) => {
                      const active = prov.id === selectedAgentId
                      const enabledCount = prov.models.filter((m) => isModelEnabled(m)).length
                      return (
                        <button
                          key={prov.id}
                          type="button"
                          className={`sn-mhub-side-item${active ? " is-active" : ""}`}
                          onClick={() => setSelectedAgentId(prov.id)}
                        >
                          <ProviderBrandIcon presetId={prov.preset_id} protocol={prov.protocol} size={17} />
                          <span className="sn-mhub-side-name">{prov.name}</span>
                          <span className="sn-mhub-side-meta">{enabledCount}</span>
                          <span className={`sn-mhub-status-dot${prov.enabled ? " is-on" : ""}`} />
                        </button>
                      )
                    })}
                  </div>
                </aside>
                <div className="sn-mhub-main">
                  {agentAndPlanProviders.find((p) => p.id === selectedAgentId) &&
                    renderProviderDetail(
                      agentAndPlanProviders.find((p) => p.id === selectedAgentId)!,
                      { isAgentOrPlan: true },
                    )}
                </div>
              </div>
            )}
          </section>
        </div>
      )}

      {/* ==================== TAB 3: DEFAULT CAPABILITY SLOTS ==================== */}
      {activeTab === "slots" && (() => {
        const coreSlotsOrder: CapabilitySlot[] = ["chat"]
        const helperSlotsOrder: CapabilitySlot[] = ["vision", "tts", "embedding"]
        const slotByKey = new Map(slots.map((s) => [s.slot, s]))
        const currentGenParams: GenerationParams = globalPrefs?.generation_params ?? DEFAULT_GENERATION_PARAMS
        const chat=slotByKey.get("chat")
        const owner=allProviders.find(p=>p.id===chat?.provider_id)
        const tiers=owner?.models.find(m=>m.id===chat?.model_id)?.reasoning_efforts ??
          codexCatalog?.models.find(m=>m.model_id===chat?.model_id)?.reasoning_efforts ?? []
        const currentDefaultEffort = tiers.includes(globalPrefs?.default_reasoning_effort??"") ? globalPrefs?.default_reasoning_effort : "auto"

        const persistGenDefaults = async (patch: Partial<GlobalLearningSettings>) => {
          if (!globalPrefs) return
          setSavingGenDefaults(true)
          setError(null)
          try {
            const latest = await fetchGlobalLearningSettings().catch(() => globalPrefs)
            const next = await updateGlobalLearningSettings({ ...latest, ...patch })
            setGlobalPrefs(next)
            setNotice("已保存默认思考档位与生成参数。")
          } catch (err) {
            setError(err instanceof Error ? err.message : "保存默认生成配置失败。")
          } finally {
            setSavingGenDefaults(false)
          }
        }

        const renderSlotRow = (slotKey: CapabilitySlot) => {
          const slotItem = slotByKey.get(slotKey) ?? {
            slot: slotKey,
            provider_id: null,
            provider_name: null,
            model_id: "",
            config: {},
            updated_at: null,
          }
          const meta = slotMeta[slotKey] ?? { label: slotKey, emoji: "", description: "" }
          const candidates: Array<{
            value: string
            providerId: string | null
            modelId: string
            providerKind?: "codex_siwc"
            groupLabel: string
            label: string
          }> = []

          const codexSelected = slotItem.provider_kind === "codex_siwc"
          if ((!remote || personalMode) && (codex?.available || codexSelected) && ["chat", "chat_backup", "memory", "reasoning", "critic", "vision"].includes(slotKey)) {
            const rawCodexModels = (codexCatalog?.models ?? []).filter(
              (m) => m.provider_kind === "codex_siwc",
            )
            const matchingCodex = rawCodexModels.filter((m) => {
              if (slotKey === "vision") {
                return Boolean(m.supports_vision || (m.input_modalities ?? []).includes("image"))
              }
              if (slotKey === "reasoning") {
                return Boolean(m.supports_reasoning || (m.reasoning_efforts && m.reasoning_efforts.length > 0))
              }
              return true
            })
            const defaultCodex =
              matchingCodex.find((m) => m.is_default) ??
              rawCodexModels.find((m) => m.is_default) ??
              matchingCodex[0] ??
              null
            const unavailTag = codex?.available ? "" : " · 当前不可用"

            if (matchingCodex.length > 0) {
              for (const m of matchingCodex) {
                const displayName = m.display_name || m.model_id
                const defTag = m.is_default ? "（订阅默认）" : ""
                candidates.push({
                  value: `codex_siwc::${m.model_id}`,
                  providerId: null,
                  providerKind: "codex_siwc",
                  modelId: m.model_id,
                  groupLabel: "Codex 官方订阅",
                  label: `Codex 订阅 · ${displayName}${defTag}${unavailTag}`,
                })
              }
            } else if (loadingCodexCatalog) {
              candidates.push({
                value: `codex_siwc::${codexSelected ? slotItem.model_id : ""}`,
                providerId: null,
                providerKind: "codex_siwc",
                modelId: codexSelected ? slotItem.model_id : "",
                groupLabel: "Codex 官方订阅",
                label: `Codex 官方订阅（正在读取模型列表…）`,
              })
            }

            // Preserve legacy empty-model or unlisted custom codex model selection transparently
            if (codexSelected) {
              const savedVal = `codex_siwc::${slotItem.model_id}`
              if (!candidates.some((c) => c.value === savedVal)) {
                const resolvedHint =
                  !slotItem.model_id && defaultCodex
                    ? `跟随订阅默认 · 当前 ${defaultCodex.display_name || defaultCodex.model_id}`
                    : slotItem.model_id || "订阅默认模型"
                candidates.unshift({
                  value: savedVal,
                  providerId: null,
                  providerKind: "codex_siwc",
                  modelId: slotItem.model_id,
                  groupLabel: "Codex 官方订阅",
                  label: `Codex 订阅 · ${resolvedHint}${unavailTag}`,
                })
              }
            } else if (!guided && matchingCodex.length === 0 && !loadingCodexCatalog) {
              candidates.push({
                value: "codex_siwc::",
                providerId: null,
                providerKind: "codex_siwc",
                modelId: "",
                groupLabel: "Codex 官方订阅",
                label: `Codex 官方订阅（目录暂不可用，请刷新）`,
              })
            }
          }

          for (const prov of allProviders) {
            if (!prov.enabled || prov.protocol === "codex_siwc") continue
            const agent = isAgentOrPlanProvider(prov, presetById)
            const groupSuffix =
              prov.protocol === "local_cli"
                ? " · 本机 CLI"
                : agent
                  ? " · 订阅套餐"
                  : ""
            const groupLabel = `${prov.name}${groupSuffix}`
            for (const m of prov.models) {
              if (!modelMatchesSlot(m, slotKey, agent)) continue
              candidates.push({
                value: `${prov.id}::${m.id}`,
                providerId: prov.id,
                modelId: m.id,
                groupLabel,
                label: `${prov.name} · ${m.display_name}${m.id===m.display_name?"":" · "+m.id}`,
              })
            }
          }

          const groupedCandidates: Array<{ groupLabel: string; items: typeof candidates }> = []
          const groupIndex = new Map<string, number>()
          for (const item of candidates) {
            const idx = groupIndex.get(item.groupLabel)
            if (idx === undefined) {
              groupIndex.set(item.groupLabel, groupedCandidates.length)
              groupedCandidates.push({ groupLabel: item.groupLabel, items: [item] })
            } else {
              groupedCandidates[idx].items.push(item)
            }
          }

          const currentProvider = codexSelected ? "codex_siwc" : slotItem.provider_id
          const currentVal = currentProvider ? `${currentProvider}::${slotItem.model_id}` : ""
          const unavailableMemory = slotKey === "memory" && Boolean(currentProvider || slotItem.model_id || slotItem.config?.unavailable)
            && !candidates.some(c => c.value === currentVal)
          const emptyLabel =
            slotKey === "chat_backup"
              ? "未设置（不启用自动切换）"
              : slotKey === "embedding"
                ? "本机离线 BGE（免费默认）"
                : slotKey === "vision"
                  ? "未指定视觉模型"
                  : slotKey === "tts"
                    ? supports("forge") ? "Edge 在线语音（需联网）" : "未设置（请选择 API 语音模型）"
                    : slotKey === "critic"
                      ? "复用当前命题模型（默认）"
                      : slotKey === "reasoning" || slotKey === "memory"
                        ? "跟随主模型（推荐）"
                        : "自动选择（未指定）"

          const slotOptions: SelectDropdownOption<string>[] = [
            { value: "", label: emptyLabel },
            ...(unavailableMemory
              ? [
                  {
                    value: "unavailable",
                    label: `原选择不可用，已暂停整理（${slotItem.model_id || "请重选"}）`,
                    disabled: true,
                  },
                ]
              : []),
            ...groupedCandidates.flatMap((group) =>
              group.items.map((c) => {
                const provider = allProviders.find((item) => item.id === c.providerId)
                const m = provider?.models.find((item) => item.id === c.modelId)
                return {
                  value: c.value,
                  label: c.label,
                  group: group.groupLabel,
                  icon: (
                    <ModelOption
                      model={m}
                      presetId={provider?.preset_id ?? "codex_siwc"}
                      modelId={c.modelId}
                      size={16}
                    />
                  ),
                }
              }),
            ),
          ]

          return (
            <div key={slotKey} className="sn-v2-slot-row" data-slot={slotKey}>
              <div className="sn-v2-slot-info">
                <strong>{meta.label}</strong>
                <span>{slotKey === "memory"
                  ? "自动与手动整理会发送本课问答片段、错题和盲区。留空跟随默认主模型，接收方不可用时暂停。"
                  : meta.description}</span>
              </div>
              <SelectDropdown<string>
                ariaLabel={meta.label}
                triggerTestId={`slot-select-${slotKey}`}
                width="wide"
                disabled={savingSlots}
                options={slotOptions}
                value={unavailableMemory ? "unavailable" : candidates.some((c) => c.value === currentVal) ? currentVal : ""}
                onChange={(nextVal) => {
                  const candidate = candidates.find((item) => item.value === nextVal)
                  void handleSlotChange(
                    slotKey,
                    candidate?.providerId ?? null,
                    candidate?.modelId ?? "",
                    candidate?.providerKind,
                  )
                }}
              />
            </div>
          )
        }

        return (
          <section className="sn-v2-section" data-testid="settings-default-slots">
            <div className="sn-v2-slot-group">
              <div className="sn-v2-slot-group-head">
                <h4>核心对话默认</h4>
                {!remote && guided && codex?.available && <button className="sn-v2-btn" disabled={loadingCodexCatalog}
                  onClick={() => void loadCodexCatalog(true)}>联网刷新订阅模型目录</button>}
                <p>指定主力模型与常用思考档位。没有可选模型时，请先添加连接并启用模型。</p>
              </div>
              <div className="sn-v2-slots">
                {coreSlotsOrder.map(renderSlotRow)}

                <div className="sn-v2-slot-row" data-slot="default_reasoning_effort">
                  <div className="sn-v2-slot-info">
                    <strong>{effortTitle(owner?.preset_id,chat?.model_id,tiers)}</strong>
                    <span>新对话默认采用的推理档位；支持原厂多档的模型保留细粒度档位。</span>
                  </div>
                  {(() => {
                    const effortOpts = ["auto", ...tiers.filter((e) => e !== "auto" && e !== "default")].map((id) => ({
                      value: id,
                      label: formatReasoningEffortLabel(id),
                    }))
                    if (effortOpts.length >= 2) {
                      return (
                        <div className="sn-v2-effort-slider">
                          <NotchSlider<string>
                            compact
                            mode="track"
                            ariaLabel="默认思考档位"
                            testId="default-reasoning-effort-slider"
                            disabled={savingGenDefaults || !globalPrefs}
                            value={currentDefaultEffort ?? "auto"}
                            options={effortOpts}
                            onChange={(next) => void persistGenDefaults({ default_reasoning_effort: next })}
                          />
                        </div>
                      )
                    }
                    return (
                      <span className="sn-v2-pill" role="status" aria-label="默认思考档位">
                        {formatReasoningEffortLabel(currentDefaultEffort ?? "auto")}
                      </span>
                    )
                  })()}
                </div>

                <details className="sn-v2-gen-advanced" data-testid="settings-generation-params">
                  <summary>
                    <span>高级生成参数（温度 / Top-P / Top-K / 输出上限）</span>
                    <span className="sn-v2-gen-badge">
                      {currentGenParams.preset === "balanced"
                        ? "跟随推荐"
                        : currentGenParams.preset === "precise"
                          ? "严谨刷题"
                          : currentGenParams.preset === "creative"
                            ? "发散启发"
                            : "自定义"}
                    </span>
                  </summary>
                  <div className="sn-v2-gen-body">
                    <div className="sn-v2-seg-group" role="radiogroup" aria-label="生成参数预设">
                      {(
                        [
                          { id: "balanced", label: "均衡推荐" },
                          { id: "precise", label: "严谨刷题 (0.2)" },
                          { id: "creative", label: "发散启发 (0.8)" },
                          { id: "custom", label: "自定义" },
                        ] as Array<{ id: GenerationPreset; label: string }>
                      ).map((opt) => (
                        <button
                          key={opt.id}
                          type="button"
                          role="radio"
                          aria-checked={currentGenParams.preset === opt.id}
                          disabled={savingGenDefaults || !globalPrefs}
                          className={`sn-v2-seg-btn${currentGenParams.preset === opt.id ? " is-active" : ""}`}
                          onClick={() =>
                            void persistGenDefaults({
                              generation_params: {
                                ...currentGenParams,
                                preset: opt.id,
                                ...(opt.id === "precise"
                                  ? { temperature: 0.2, top_p: 0.9 }
                                  : opt.id === "creative"
                                    ? { temperature: 0.8, top_p: 0.95 }
                                    : opt.id === "balanced"
                                      ? { temperature: null, top_p: null, top_k: null }
                                      : {}),
                              },
                            })
                          }
                        >
                          {opt.label}
                        </button>
                      ))}
                    </div>

                    <div className="sn-v2-gen-grid">
                      <label className="sn-v2-gen-field">
                        <span>温度 (Temperature, 0–2)</span>
                        <input
                          type="number"
                          min={0}
                          max={2}
                          step={0.1}
                          placeholder="默认"
                          disabled={savingGenDefaults || !globalPrefs}
                          value={currentGenParams.temperature ?? ""}
                          onChange={(e) => {
                            const val = e.target.value === "" ? null : Math.max(0, Math.min(2, Number(e.target.value)))
                            void persistGenDefaults({
                              generation_params: { ...currentGenParams, preset: "custom", temperature: val },
                            })
                          }}
                        />
                      </label>
                      <label className="sn-v2-gen-field">
                        <span>核采样 (Top-P, 0–1)</span>
                        <input
                          type="number"
                          min={0.05}
                          max={1}
                          step={0.05}
                          placeholder="默认"
                          disabled={savingGenDefaults || !globalPrefs}
                          value={currentGenParams.top_p ?? ""}
                          onChange={(e) => {
                            const val = e.target.value === "" ? null : Math.max(0.05, Math.min(1, Number(e.target.value)))
                            void persistGenDefaults({
                              generation_params: { ...currentGenParams, preset: "custom", top_p: val },
                            })
                          }}
                        />
                      </label>
                      <label className="sn-v2-gen-field">
                        <span>Top-K（仅支持的厂商生效）</span>
                        <input
                          type="number"
                          min={1}
                          max={200}
                          step={1}
                          placeholder="默认"
                          disabled={savingGenDefaults || !globalPrefs}
                          value={currentGenParams.top_k ?? ""}
                          onChange={(e) => {
                            const val = e.target.value === "" ? null : Math.max(1, Math.min(200, Math.round(Number(e.target.value))))
                            void persistGenDefaults({
                              generation_params: { ...currentGenParams, preset: "custom", top_k: val },
                            })
                          }}
                        />
                      </label>
                      <label className="sn-v2-gen-field">
                        <span>单次最大输出 (Max Tokens)</span>
                        <input
                          type="number"
                          min={256}
                          max={65536}
                          step={256}
                          placeholder="默认"
                          disabled={savingGenDefaults || !globalPrefs}
                          value={currentGenParams.max_tokens ?? ""}
                          onChange={(e) => {
                            const val = e.target.value === "" ? null : Math.max(256, Math.min(65536, Math.round(Number(e.target.value))))
                            void persistGenDefaults({
                              generation_params: { ...currentGenParams, max_tokens: val },
                            })
                          }}
                        />
                      </label>
                    </div>
                    <p className="sn-v2-gen-note">
                      开启深度推理时，不支持自定义温度的接口会自动忽略温度参数，避免触发 400 报错。
                    </p>
                  </div>
                </details>
              </div>
            </div>

            {personalMode ? (
              <div className="sn-v2-slot-group" data-slot="web_search" data-testid="personal-web-search-readonly">
                <div className="sn-v2-slot-group-head">
                  <h4>联网搜索</h4>
                  <p>个人联网模式下外部搜索端点与密钥为只读，如需修改或测试请切回电脑单机模式。</p>
                </div>
              </div>
            ) : (
              <SearchSettings
                saved={slotByKey.get("web_search")?.config as unknown as SearchConfig}
                onSaved={config => {
                  lastSearchWrite.current = { config }
                  setOverview(prev => prev && { ...prev, slots: withSearchConfig(prev.slots, config) })
                }}
              />
            )}

            <div className="sn-v2-slot-group is-secondary">
              <div className="sn-v2-slot-group-head">
                <h4>专项辅助模型（按需选配）</h4>
                <p>绑定向量槽后，还需在解析与检索中选择云端向量。视觉和语音服务可能发送图片或讲稿并计费。</p>
              </div>
              <div className="sn-v2-slots">
                {helperSlotsOrder.map(renderSlotRow)}
                <details className="sn-code-advanced">
                  <summary>高级模型分工 · 备用、记忆、推理与审题</summary>
                  {(["chat_backup","memory","reasoning","critic"] as CapabilitySlot[]).map(renderSlotRow)}
                </details>
              </div>
            </div>
          </section>
        )
      })()}
    </div>
  )
}
