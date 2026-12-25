import { isPersonalCloud, remote, apiFetch as fetch, storageKey, storage as scopedStorage } from "../../cloud/client"
export type ProviderProtocol = "openai_compat" | "anthropic" | "gemini" | "codex_siwc" | "local_cli"

export type CapabilitySlot =
  | "chat"
  | "chat_backup"
  | "memory"
  | "reasoning"
  | "critic"
  | "vision"
  | "embedding"
  | "tts"
  | "stt"
  | "image_gen"
  | "web_search"

export type InputModality = "text" | "image" | "audio" | "video" | "pdf"
export type OutputModality = "text" | "image" | "audio" | "video" | "unknown"
export type WebSearchMode = "none" | "optional" | "native"

export interface ProviderModelEntry {
  id: string
  display_name: string
  enabled?: boolean
  vendor?: string
  input_modalities?: InputModality[]
  output_modalities?: OutputModality[]
  catalog_api?: "models" | "images" | null
  supports_vision: boolean
  supports_reasoning: boolean
  supports_tools?: boolean
  supports_web_search?: boolean
  web_search_mode?: WebSearchMode
  is_free?: boolean
  reasoning_efforts: string[]
  default_reasoning_effort?: string | null
  supports_structured_outputs: boolean
  context_window?: number | null
  slots: CapabilitySlot[]
}

export const VENDOR_DISPLAY_LABELS: Record<string, string> = {
  anthropic: "Anthropic · Claude",
  google: "Google · Gemini / Gemma",
  openai: "OpenAI · GPT / o 系列",
  deepseek: "DeepSeek 深度求索",
  qwen: "通义千问 Qwen",
  zhipu: "智谱 GLM",
  moonshot: "Moonshot / Kimi",
  minimax: "MiniMax",
  xai: "xAI Grok",
  mistral: "Mistral",
  meta: "Meta Llama",
  volcengine: "字节豆包 / 火山方舟",
  perplexity: "Perplexity",
  antigravity: "Google Antigravity",
  baichuan: "百川",
  yi: "零一万物 Yi",
  embedding: "向量模型",
}

const IMAGE_ONLY_RE =
  /(?:nano[-_\s]?banana|dall-?e|flux|imagen|stable-diffusion|sdxl|midjourney|recraft|seedream|kolors|cogview|wanx|gpt-image|gemini-[0-9.a-z-]*image|image-preview|image-generation)/i
const AUDIO_ONLY_RE =
  /(?:lyria|whisper|tts-|gpt-4o-.*tts|audio-preview|speech|cosyvoice|fish-speech|musicgen|suno|eleven)/i
const EMBED_ONLY_RE = /(?:embed|bge-|gte-|e5-|rerank|text-embedding)/i

export function isModelEnabled(m: ProviderModelEntry): boolean {
  return m.enabled !== false
}

export function isTextChatModel(m: ProviderModelEntry): boolean {
  if (!isModelEnabled(m)) return false
  const probe = `${m.id} ${m.display_name}`
  if (EMBED_ONLY_RE.test(probe) || IMAGE_ONLY_RE.test(probe) || AUDIO_ONLY_RE.test(probe)) {
    return false
  }
  return hasTextChatCapability(m)
}

export function hasTextChatCapability(m: ProviderModelEntry): boolean {
  if (!isModelEnabled(m)) return false
  const outputs = m.output_modalities && m.output_modalities.length > 0 ? m.output_modalities : ["text"]
  if (!outputs.includes("text")) return false
  if (m.slots && m.slots.length > 0 && !m.slots.some((s) => s === "chat" || s === "reasoning")) {
    return false
  }
  return true
}

export function getModelOutputKind(
  m: ProviderModelEntry,
): "text" | "text_and_image" | "image" | "audio" | "embedding" | "video" | "unknown" {
  const probe = `${m.id} ${m.display_name}`
  if (EMBED_ONLY_RE.test(probe) || (m.slots.length === 1 && m.slots[0] === "embedding")) {
    return "embedding"
  }
  const outputs = m.output_modalities && m.output_modalities.length > 0 ? m.output_modalities : ["text"]
  const hasImg = outputs.includes("image") || IMAGE_ONLY_RE.test(probe)
  const hasAudio = outputs.includes("audio") || (AUDIO_ONLY_RE.test(probe) && !m.slots.includes("stt"))
  const hasText = outputs.includes("text") && !IMAGE_ONLY_RE.test(probe) && !AUDIO_ONLY_RE.test(probe)
  if (hasImg && hasText) return "text_and_image"
  if (hasImg) return "image"
  if (hasAudio) return "audio"
  if (outputs.includes("video")) return "video"
  return hasText ? "text" : "unknown"
}

export interface ProviderPreset {
  id: string
  name: string
  protocol: ProviderProtocol
  default_base_url: string
  requires_api_key: boolean
  supported_slots: CapabilitySlot[]
  default_models: ProviderModelEntry[]
  category: "local_cli" | "coding_plan" | "global" | "china" | "aggregator" | "local" | "custom"
  description: string
}

export interface LocalCliUsageBucket {
  group: string
  window: string
  remaining_percent: number
  reset_time?: string | null
}

export interface LocalCliUsageSummary {
  summary_text: string
  buckets: LocalCliUsageBucket[]
}

export interface LocalCliStatus {
  launchable?: boolean
  status_message?: string
  model_source?: string
  usage_summary?: LocalCliUsageSummary | null
  preset_id: string
  name: string
  binary: string
  detected: boolean
  binary_path: string
  description: string
  primary: boolean
  configured_provider_id: string | null
  configured_enabled: boolean
}

export interface ProviderConfig {
  recipient_revision?: string
  id: string
  preset_id: string
  name: string
  protocol: ProviderProtocol
  base_url: string
  has_api_key: boolean
  api_key_masked: string
  enabled: boolean
  models: ProviderModelEntry[]
  extra: Record<string, unknown>
  created_at: string
  updated_at: string
}

export function isSubscriptionOrCliProvider(
  provider: Pick<ProviderConfig, "protocol" | "preset_id">,
  presetById?: ReadonlyMap<string, ProviderPreset>,
): boolean {
  if (provider.protocol === "local_cli" || provider.protocol === "codex_siwc") return true
  const preset = presetById?.get(provider.preset_id)
  if (preset?.category === "coding_plan" || preset?.category === "local_cli") return true
  const pid = (provider.preset_id || "").toLowerCase()
  return pid.endsWith("_coding") || pid.endsWith("_cli")
}

export function isProviderChatModel(provider: ProviderConfig, model: ProviderModelEntry): boolean {
  if (provider.protocol === "codex_siwc") return false
  if (isSubscriptionOrCliProvider(provider)) {
    return hasTextChatCapability(model)
  }
  return isTextChatModel(model)
}

export interface SearchConfig {
  preset: "tavily" | "brave" | "searxng"
  endpoint: string
  count: number
  allow: string[]
  deny: string[]
  revision: string
  has_key: boolean
  invalid?: boolean
}

type SearchInput = Omit<SearchConfig, "revision" | "has_key"> & { api_key?: string }

export async function updateSearch(...[action, revision, data]:
  [action: "save", revision: string, data: SearchInput] | [action: "test" | "clear", revision: string]
): Promise<SearchConfig | undefined> {
  const resource = action === "test" ? "test" : "config"
  const query = action === "save" ? "" : '?revision=' + encodeURIComponent(revision)
  const resp = await fetch(API_BASE + "/providers/web-search/" + resource + query, {
    method: action === "save" ? "PUT" : action === "clear" ? "DELETE" : "POST",
    credentials: "same-origin",
    headers: { "X-ExamNotebook-Action": WORKSPACE_ACTION_HEADER, "Content-Type": "application/json" },
    body: action === "save" ? JSON.stringify({ ...data, revision }) : undefined,
  })
  if (!resp.ok) throw new Error(await readErrorMessage(resp, "搜索配置操作失败。"))
  if (action !== "test") notifyProviderHubChanged()
  if (action === "save") return await resp.json() as SearchConfig
}

export interface SlotBinding {
  slot: CapabilitySlot
  provider_kind?: "codex_siwc" | null
  provider_id: string | null
  provider_name: string | null
  model_id: string
  config: Record<string, unknown>
  updated_at: string | null
}

export interface CodexStatusSummary {
  enabled: boolean
  authorized: boolean
  available: boolean
}

export interface ProviderListResponse {
  providers: ProviderConfig[]
  codex_siwc: CodexStatusSummary
  local_clis?: LocalCliStatus[]
  allow_personal_agy_cli?: boolean
  slots: SlotBinding[]
  slot_metadata: Record<string, { label: string; emoji: string; description: string }>
}

export interface LocalCliUsageResponse {
  preset_id: string
  available: boolean
  usage_summary: LocalCliUsageSummary | null
}

export interface ProviderTestResponse {
  ok: boolean
  latency_ms: number
  model_count: number
  message: string
  models: ProviderModelEntry[]
}

export type PdfParserChoice = "builtin" | "mineru" | "markitdown" | "docling"
export type OfficeParserChoice = "builtin" | "mineru" | "markitdown" | "docling"
export type ImageParserChoice = "vision_or_ocr" | "mineru" | "local_ocr"
export type MinerUMode = "cloud_api" | "local_cli"
export type RetrievalStrategyChoice = "auto" | "hybrid" | "pageindex"
export type EmbeddingBackendChoice = "local_onnx" | "provider_slot"

export interface ParserAvailability {
  id: string
  display_name: string
  description: string
  supported_kinds: string[]
  available: boolean
  mode: "builtin" | "cloud_api" | "local_cli" | "python_pkg" | "http_service"
  status_message: string
  requires_config: boolean
}

export interface ParserRetrievalSettings {
  pdf_parser: PdfParserChoice
  office_parser: OfficeParserChoice
  image_parser: ImageParserChoice
  image_vision_enabled: boolean
  fallback_to_builtin: boolean
  mineru_mode: MinerUMode
  mineru_api_base: string
  has_mineru_token: boolean
  mineru_token_masked: string
  docling_serve_url: string
  retrieval_strategy: RetrievalStrategyChoice
  embedding_backend: EmbeddingBackendChoice
}

export interface EmbeddingStatusSummary {
  active_backend: string
  local_model: string
  local_enabled: boolean
  cloud_slot_ready: boolean
  cloud_provider_name: string | null
  cloud_model_id: string | null
}

export interface ImageMethodAvailability {
  id: "vision_llm" | "windows_ocr"
  display_name: string
  available: boolean
  status_message: string
}

export interface ParserHubOverview {
  image_methods?: ImageMethodAvailability[]
  settings: ParserRetrievalSettings
  parsers: ParserAvailability[]
  embedding: EmbeddingStatusSummary
}

export const PROVIDER_HUB_CHANGED_EVENT = "examnotebook:provider-hub-changed"

const API_BASE = "/api/v1"
const WORKSPACE_ACTION_HEADER = "workspace"

async function readErrorMessage(resp: Response, fallback: string): Promise<string> {
  try {
    const body = (await resp.json()) as {
      detail?: { message?: string } | string
    }
    if (typeof body?.detail === "string" && body.detail) return body.detail
    if (body?.detail && typeof body.detail === "object" && body.detail.message) {
      return body.detail.message
    }
  } catch {
    // ignore parse failure
  }
  return fallback
}

export function notifyProviderHubChanged(): void {
  if (typeof window === "undefined") return
  window.dispatchEvent(new CustomEvent(PROVIDER_HUB_CHANGED_EVENT))
  // Other same-origin windows need only an invalidation signal, never the configuration.
  try {
    scopedStorage("localStorage").setItem(PROVIDER_HUB_CHANGED_EVENT, "changed")
    scopedStorage("localStorage").removeItem(PROVIDER_HUB_CHANGED_EVENT)
  } catch {
    // Storage may be unavailable. The current window still received the change.
  }
}

export function listenForProviderChanges(): () => void {
  const onStorage = (event: StorageEvent) => {
    if (event.key === storageKey(PROVIDER_HUB_CHANGED_EVENT) && event.newValue === "changed") {
      window.dispatchEvent(new CustomEvent(PROVIDER_HUB_CHANGED_EVENT))
    }
  }
  window.addEventListener("storage", onStorage)
  return () => window.removeEventListener("storage", onStorage)
}

export async function fetchProviderPresets(): Promise<ProviderPreset[]> {
  const resp = await fetch(`${API_BASE}/providers/presets`, {
    cache: "no-store",
    credentials: "same-origin",
  })
  if (!resp.ok) throw new Error(await readErrorMessage(resp, "读取厂商模板列表失败。"))
  const data = (await resp.json()) as { presets: ProviderPreset[] }
  return data.presets
}

export async function fetchProvidersOverview(): Promise<ProviderListResponse> {
  const resp = await fetch(`${API_BASE}/providers`, {
    cache: "no-store",
    credentials: "same-origin",
  })
  if (!resp.ok) throw new Error(await readErrorMessage(resp, "读取模型厂商配置失败。"))
  return (await resp.json()) as ProviderListResponse
}

export async function enableLocalCliProvider(presetId: string): Promise<ProviderConfig> {
  const resp = await fetch(`${API_BASE}/providers/local-cli/${encodeURIComponent(presetId)}/enable`, {
    method: "POST",
    headers: { "X-ExamNotebook-Action": WORKSPACE_ACTION_HEADER },
    credentials: "same-origin",
  })
  if (!resp.ok) throw new Error(await readErrorMessage(resp, "接入本机 CLI 失败。"))
  const cfg = (await resp.json()) as ProviderConfig
  notifyProviderHubChanged()
  return cfg
}

export async function setPersonalAgyCliSharing(
  enabled: boolean,
): Promise<{ allow_personal_agy_cli: boolean }> {
  const resp = await fetch(`${API_BASE}/providers/local-cli/agy_cli/personal-sharing`, {
    method: "PUT",
    headers: {
      "Content-Type": "application/json",
      "X-ExamNotebook-Action": WORKSPACE_ACTION_HEADER,
    },
    body: JSON.stringify({ enabled }),
    credentials: "same-origin",
  })
  if (!resp.ok) throw new Error(await readErrorMessage(resp, "更新 Antigravity CLI 个人联网共享设置失败。"))
  const data = (await resp.json()) as { allow_personal_agy_cli: boolean }
  notifyProviderHubChanged()
  return data
}

export async function fetchAgyCliUsage(refresh = false): Promise<LocalCliUsageResponse> {
  const resp = await fetch(
    `${API_BASE}/providers/local-cli/agy_cli/usage${refresh ? "?refresh=1" : ""}`,
    { cache: "no-store", credentials: "same-origin" },
  )
  if (!resp.ok) throw new Error(await readErrorMessage(resp, "读取 Antigravity CLI 余额失败。"))
  return (await resp.json()) as LocalCliUsageResponse
}

export async function createProviderConfig(payload: {
  preset_id: string
  name: string
  protocol?: ProviderProtocol
  base_url?: string
  api_key?: string
  enabled?: boolean
  models?: ProviderModelEntry[]
}): Promise<ProviderConfig> {
  const resp = await fetch(`${API_BASE}/providers`, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      "X-ExamNotebook-Action": WORKSPACE_ACTION_HEADER,
    },
    body: JSON.stringify(payload),
    credentials: "same-origin",
  })
  if (!resp.ok) throw new Error(await readErrorMessage(resp, "添加模型厂商失败。"))
  const created = (await resp.json()) as ProviderConfig
  notifyProviderHubChanged()
  return created
}

export async function updateProviderConfig(
  providerId: string,
  payload: {
    name?: string
    protocol?: ProviderProtocol
    base_url?: string
    api_key?: string
    clear_api_key?: boolean
    enabled?: boolean
    models?: ProviderModelEntry[]
  },
): Promise<ProviderConfig> {
  const resp = await fetch(`${API_BASE}/providers/${encodeURIComponent(providerId)}`, {
    method: "PATCH",
    headers: {
      "Content-Type": "application/json",
      "X-ExamNotebook-Action": WORKSPACE_ACTION_HEADER,
    },
    body: JSON.stringify(payload),
    credentials: "same-origin",
  })
  if (!resp.ok) throw new Error(await readErrorMessage(resp, "更新模型厂商失败。"))
  const updated = (await resp.json()) as ProviderConfig
  notifyProviderHubChanged()
  return updated
}

export async function deleteProviderConfig(providerId: string): Promise<void> {
  const resp = await fetch(`${API_BASE}/providers/${encodeURIComponent(providerId)}`, {
    method: "DELETE",
    headers: { "X-ExamNotebook-Action": WORKSPACE_ACTION_HEADER },
    credentials: "same-origin",
  })
  if (!resp.ok) throw new Error(await readErrorMessage(resp, "删除模型厂商失败。"))
  notifyProviderHubChanged()
}

export async function testProviderConnection(
  providerId: string,
): Promise<ProviderTestResponse> {
  const resp = await fetch(`${API_BASE}/providers/${encodeURIComponent(providerId)}/test`, {
    method: "POST",
    headers: { "X-ExamNotebook-Action": WORKSPACE_ACTION_HEADER },
    credentials: "same-origin",
  })
  if (!resp.ok) throw new Error(await readErrorMessage(resp, "测试连接失败。"))
  return (await resp.json()) as ProviderTestResponse
}

export async function refreshProviderModels(
  providerId: string,
): Promise<ProviderModelEntry[]> {
  const resp = await fetch(
    `${API_BASE}/providers/${encodeURIComponent(providerId)}/models${remote && !isPersonalCloud() ? "" : "?refresh=1"}`,
    { cache: "no-store", credentials: "same-origin" },
  )
  if (!resp.ok) throw new Error(await readErrorMessage(resp, "拉取模型列表失败。"))
  const data = (await resp.json()) as { models: ProviderModelEntry[] }
  notifyProviderHubChanged()
  return data.models
}

export async function autoSelectMainstreamModels(
  providerId: string,
): Promise<ProviderModelEntry[]> {
  const resp = await fetch(
    `${API_BASE}/providers/${encodeURIComponent(providerId)}/models/auto-select`,
    {
      method: "POST",
      headers: { "X-ExamNotebook-Action": WORKSPACE_ACTION_HEADER },
      credentials: "same-origin",
    },
  )
  if (!resp.ok) throw new Error(await readErrorMessage(resp, "智能挑选主流最新模型失败。"))
  const data = (await resp.json()) as { models: ProviderModelEntry[] }
  notifyProviderHubChanged()
  return data.models
}

export async function saveCapabilitySlots(
  slots: Array<{
    slot: CapabilitySlot
    provider_kind?: "codex_siwc"
    provider_id: string | null
    model_id: string
  }>,
): Promise<SlotBinding[]> {
  const resp = await fetch(`${API_BASE}/providers/slots`, {
    method: "PUT",
    headers: {
      "Content-Type": "application/json",
      "X-ExamNotebook-Action": WORKSPACE_ACTION_HEADER,
    },
    body: JSON.stringify({ slots }),
    credentials: "same-origin",
  })
  if (!resp.ok) throw new Error(await readErrorMessage(resp, "保存能力槽位失败。"))
  const data = (await resp.json()) as { slots: SlotBinding[] }
  notifyProviderHubChanged()
  return data.slots
}

export async function fetchParserHubOverview(
  options?: { includeImageMethods?: boolean; signal?: AbortSignal },
): Promise<ParserHubOverview> {
  const query = options?.includeImageMethods ? "?include_image_methods=true" : ""
  const resp = await fetch(`${API_BASE}/knowledge/parsers${query}`, {
    cache: "no-store",
    credentials: "same-origin",
    signal: options?.signal,
  })
  if (!resp.ok) throw new Error(await readErrorMessage(resp, "读取解析与检索配置失败。"))
  return (await resp.json()) as ParserHubOverview
}

export async function updateParserHubSettings(payload: {
  pdf_parser?: PdfParserChoice
  office_parser?: OfficeParserChoice
  image_parser?: ImageParserChoice
  image_vision_enabled?: boolean
  fallback_to_builtin?: boolean
  mineru_mode?: MinerUMode
  mineru_api_base?: string
  mineru_api_token?: string
  clear_mineru_token?: boolean
  docling_serve_url?: string
  retrieval_strategy?: RetrievalStrategyChoice
  embedding_backend?: EmbeddingBackendChoice
}): Promise<ParserHubOverview> {
  const resp = await fetch(`${API_BASE}/knowledge/parsers/settings`, {
    method: "PUT",
    headers: {
      "Content-Type": "application/json",
      "X-ExamNotebook-Action": WORKSPACE_ACTION_HEADER,
    },
    body: JSON.stringify(payload),
    credentials: "same-origin",
  })
  if (!resp.ok) throw new Error(await readErrorMessage(resp, "保存解析与检索配置失败。"))
  const data = (await resp.json()) as ParserHubOverview
  notifyProviderHubChanged()
  return data
}
