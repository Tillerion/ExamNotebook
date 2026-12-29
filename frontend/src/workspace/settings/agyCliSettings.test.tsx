// @vitest-environment jsdom
import { act } from "react"
import { createRoot, type Root } from "react-dom/client"
import { afterEach, describe, expect, test, vi } from "vitest"
import type { LocalCliStatus, ProviderPreset } from "./providerHubApi"

const roots: Root[] = []
;(globalThis as Record<string, unknown>).IS_REACT_ACT_ENVIRONMENT = true

afterEach(() => {
  while (roots.length) {
    const r = roots.pop()
    act(() => r?.unmount())
  }
  document.body.innerHTML = ""
  vi.resetModules()
  vi.restoreAllMocks()
})

function mount(node: React.ReactNode): HTMLDivElement {
  const host = document.createElement("div")
  document.body.appendChild(host)
  const root = createRoot(host)
  roots.push(root)
  act(() => {
    root.render(node)
  })
  return host
}

async function flushPromises() {
  for (let i = 0; i < 6; i++) {
    await act(async () => {
      await Promise.resolve()
    })
  }
}

const samplePresets: ProviderPreset[] = [
  {
    id: "agy_cli",
    name: "Antigravity CLI (agy)",
    protocol: "local_cli",
    default_base_url: "",
    requires_api_key: false,
    supported_slots: ["chat", "reasoning"],
    default_models: [],
    category: "local_cli",
    description: "仅限电脑单机纯文本对话与 Forge 编排，已强制隔离目录并拦截本地工具调用；看图或手机个人联网请使用 Google Gemini API 等 API 服务商。",
  },
  {
    id: "openrouter",
    name: "OpenRouter",
    protocol: "openai_compat",
    default_base_url: "https://openrouter.ai/api/v1",
    requires_api_key: true,
    supported_slots: ["chat", "reasoning", "vision"],
    default_models: [],
    category: "aggregator",
    description: "聚合平台",
  },
  {
    id: "gemini",
    name: "Google Gemini",
    protocol: "gemini",
    default_base_url: "https://generativelanguage.googleapis.com/v1beta",
    requires_api_key: true,
    supported_slots: ["chat", "reasoning", "vision", "embedding", "web_search"],
    default_models: [],
    category: "global",
    description:
      "支持 Google AI Studio 免费层及 Google AI Pro 每月赠送的 $10 API Credits；支持流式对话、视觉看图、联网搜索、Forge 全工具及个人联网跨端同步。",
  },
  {
    id: "zhipu_coding",
    name: "智谱 GLM Coding Plan",
    protocol: "openai_compat",
    default_base_url: "https://open.bigmodel.cn/api/coding/paas/v4",
    requires_api_key: true,
    supported_slots: ["chat", "reasoning"],
    default_models: [],
    category: "coding_plan",
    description: "智谱官方包月 Coding Plan",
  },
]

function setupLocalMocks(localClis: LocalCliStatus[]) {
  vi.doMock("../../cloud/client", () => ({
    remote: false,
    gateway: false,
    isPersonalCloud: () => false,
    supports: () => true,
    canSearch: () => true,
    subscribe: () => () => {},
    account: () => null,
    apiFetch: vi.fn(),
  }))
  vi.doMock("./CodexLogin", () => ({
    CodexLogin: () => <div data-testid="mock-codex-login">Codex 订阅</div>,
  }))
  vi.doMock("./providerHubApi", async (importOriginal) => {
    const actual = await importOriginal<typeof import("./providerHubApi")>()
    return {
      ...actual,
      fetchProviderPresets: vi.fn(async () => samplePresets),
      fetchProvidersOverview: vi.fn(async () => ({
        providers: [],
        codex_siwc: { enabled: false, authorized: false, available: false },
        local_clis: localClis,
        slots: [],
        slot_metadata: {},
      })),
    }
  })
  vi.doMock("./learningPersonalizationApi", () => ({
    DEFAULT_GENERATION_PARAMS: {
      preset: "balanced",
      temperature: null,
      top_p: null,
      top_k: null,
      max_tokens: null,
    },
    fetchGlobalLearningSettings: vi.fn(async () => ({
      default_reasoning_effort: "auto",
      generation_params: {
        preset: "balanced",
        temperature: null,
        top_p: null,
        top_k: null,
        max_tokens: null,
      },
    })),
    updateGlobalLearningSettings: vi.fn(),
  }))
  vi.doMock("../forge/forgeModelCatalog", () => ({
    getSharedForgeModels: vi.fn(async () => null),
  }))
}

describe("Issue #5 Plan A ProvidersSettingsPanel UI", () => {
  test("renders clean Antigravity CLI card with usage summary and hides unimplemented CLIs", async () => {
    setupLocalMocks([
      {
        preset_id: "agy_cli",
        name: "Antigravity CLI (agy)",
        binary: "agy",
        detected: true,
        launchable: true,
        binary_path: "C:\\Users\\demo\\AppData\\Local\\agy\\bin\\agy.exe",
        description:
          "仅限电脑单机纯文本对话与 Forge 编排，已强制隔离目录并拦截本地工具调用；看图或手机个人联网请使用 Google Gemini API 等 API 服务商。",
        primary: true,
        configured_provider_id: null,
        configured_enabled: false,
        status_message: "已检测到本机 agy，可一键接入并同步模型目录。",
        usage_summary: {
          summary_text: "Gemini 5h 剩 84% · 周剩 96%｜Claude/GPT 5h 剩 100%",
          buckets: [],
        },
      },
    ])

    const { ProvidersSettingsPanel } = await import("./ProvidersSettingsPanel")
    const el = mount(<ProvidersSettingsPanel initialTab="agents" />)
    await flushPromises()

    expect(el.querySelector('[data-testid="local-cli-card-agy_cli"]')).not.toBeNull()
    expect(el.querySelector('[data-testid="cli-usage-agy_cli"]')?.textContent).toContain(
      "Gemini 5h 剩 84% · 周剩 96%",
    )
    expect(el.textContent).toContain("仅限电脑单机纯文本对话与 Forge 编排")
    expect(el.querySelector('[data-testid="enable-cli-btn-agy_cli"]')?.textContent).toContain("一键接入")

    // Unimplemented CLIs and unconfigured claude_cli are completely absent
    for (const hidden of ["gemini_cli", "codex_cli", "qwen_cli", "kimi_cli", "opencode_cli", "claude_cli"]) {
      expect(el.querySelector(`[data-testid="local-cli-card-${hidden}"]`)).toBeNull()
    }
  })

  test("renders friendly gray agy_cli card directly when agy is not installed", async () => {
    setupLocalMocks([
      {
        preset_id: "agy_cli",
        name: "Antigravity CLI (agy)",
        binary: "agy",
        detected: false,
        launchable: false,
        binary_path: "",
        description:
          "仅限电脑单机纯文本对话与 Forge 编排，已强制隔离目录并拦截本地工具调用；看图或手机个人联网请使用 Google Gemini API 等 API 服务商。",
        primary: true,
        configured_provider_id: null,
        configured_enabled: false,
        status_message: "未检测到本机 agy，请先安装 Antigravity CLI 并运行 agy login 登录后接入。",
      },
    ])

    const { ProvidersSettingsPanel } = await import("./ProvidersSettingsPanel")
    const el = mount(<ProvidersSettingsPanel initialTab="agents" />)
    await flushPromises()

    const card = el.querySelector('[data-testid="local-cli-card-agy_cli"]')
    expect(card).not.toBeNull()
    expect(card?.className).toContain("is-unavailable")
    expect(card?.textContent).toContain("未安装")
    expect(card?.textContent).toContain("agy login")
    expect(el.querySelector('[data-testid="enable-cli-btn-agy_cli"]')).toBeNull()
  })

  test("add provider modal omits antigravity_coding and displays Gemini API free tier & $10 credits guidance", async () => {
    setupLocalMocks([])

    const { ProvidersSettingsPanel } = await import("./ProvidersSettingsPanel")
    const el = mount(<ProvidersSettingsPanel initialTab="api" />)
    await flushPromises()

    const addBtn = el.querySelector('[data-testid="add-api-provider-btn"]') as HTMLButtonElement
    act(() => addBtn.click())
    await flushPromises()

    const form = el.querySelector('[data-testid="add-provider-form"]')!
    expect(form).not.toBeNull()
    expect(form.textContent).not.toContain("Google Antigravity")

    const geminiBtn = Array.from(form.querySelectorAll("button")).find((b) =>
      b.textContent?.includes("Google Gemini"),
    ) as HTMLButtonElement
    expect(geminiBtn).toBeDefined()
    act(() => geminiBtn.click())
    await flushPromises()

    expect(form.textContent).toContain("Google AI Studio 免费层")
    expect(form.textContent).toContain("$10 API Credits")
    expect(form.textContent).toContain("个人联网跨端同步")
  })

  test("default model slot optgroups label local CLI and coding plans clearly", async () => {
    vi.doMock("../../cloud/client", () => ({
      remote: false,
      gateway: false,
      isPersonalCloud: () => false,
      supports: () => true,
      canSearch: () => true,
      subscribe: () => () => {},
      account: () => null,
      apiFetch: vi.fn(),
    }))
    vi.doMock("./CodexLogin", () => ({
      CodexLogin: () => <div data-testid="mock-codex-login">Codex 订阅</div>,
    }))
    vi.doMock("./providerHubApi", async (importOriginal) => {
      const actual = await importOriginal<typeof import("./providerHubApi")>()
      return {
        ...actual,
        fetchProviderPresets: vi.fn(async () => samplePresets),
        fetchProvidersOverview: vi.fn(async () => ({
          providers: [
            {
              id: "p-agy",
              preset_id: "agy_cli",
              name: "Antigravity CLI (agy)",
              protocol: "local_cli",
              base_url: "",
              has_api_key: false,
              api_key_masked: "",
              enabled: true,
              models: [
                {
                  id: "gemini-4-neon",
                  display_name: "Gemini 4 Neon",
                  enabled: true,
                  supports_vision: false,
                  supports_reasoning: true,
                  reasoning_efforts: ["low", "medium", "high", "xhigh"],
                  default_reasoning_effort: "medium",
                  supports_structured_outputs: true,
                  slots: ["chat", "reasoning"],
                },
              ],
              extra: {},
              created_at: "2026-12-25T00:00:00Z",
              updated_at: "2026-12-25T00:00:00Z",
            },
            {
              id: "p-zhipu",
              preset_id: "zhipu_coding",
              name: "智谱 GLM Coding Plan",
              protocol: "openai_compat",
              base_url: "https://open.bigmodel.cn/api/coding/paas/v4",
              has_api_key: true,
              api_key_masked: "sk-****",
              enabled: true,
              models: [
                {
                  id: "glm-4.7",
                  display_name: "GLM-4.7",
                  enabled: true,
                  supports_vision: false,
                  supports_reasoning: true,
                  reasoning_efforts: ["off", "on"],
                  default_reasoning_effort: "on",
                  supports_structured_outputs: true,
                  slots: ["chat", "reasoning"],
                },
              ],
              extra: {},
              created_at: "2026-12-25T00:00:00Z",
              updated_at: "2026-12-25T00:00:00Z",
            },
          ],
          codex_siwc: { enabled: false, authorized: false, available: false },
          local_clis: [],
          slots: [{ slot: "chat", provider_id: "p-agy", model_id: "gemini-4-neon", config: {} }],
          slot_metadata: {
            chat: { label: "默认主模型", emoji: "💬", description: "默认对话模型" },
          },
        })),
      }
    })
    vi.doMock("./learningPersonalizationApi", () => ({
      DEFAULT_GENERATION_PARAMS: {
        preset: "balanced",
        temperature: null,
        top_p: null,
        top_k: null,
        max_tokens: null,
      },
      fetchGlobalLearningSettings: vi.fn(async () => ({
        default_reasoning_effort: "auto",
        generation_params: {
          preset: "balanced",
          temperature: null,
          top_p: null,
          top_k: null,
          max_tokens: null,
        },
      })),
      updateGlobalLearningSettings: vi.fn(),
    }))
    vi.doMock("../forge/forgeModelCatalog", () => ({
      getSharedForgeModels: vi.fn(async () => null),
    }))

    const { ProvidersSettingsPanel } = await import("./ProvidersSettingsPanel")
    const el = mount(<ProvidersSettingsPanel initialTab="slots" />)
    await flushPromises()

    const chatSlot = el.querySelector('[data-slot="chat"]')
    expect(chatSlot).not.toBeNull()
    const trigger = chatSlot!.querySelector('[role="combobox"]') as HTMLButtonElement
    expect(trigger).not.toBeNull()
    act(() => trigger.click())
    const groupLabels = Array.from(document.querySelectorAll(".sn-select-group-label")).map(
      (g) => g.textContent,
    )
    expect(groupLabels).toContain("Antigravity CLI (agy) · 本机 CLI")
    expect(groupLabels).toContain("智谱 GLM Coding Plan · 订阅套餐")
  })

  test("desktop agy_cli card renders personal sharing opt-in switch (default OFF) and toggles via API", async () => {
    const toggleSpy = vi.fn(async (enabled: boolean) => ({ allow_personal_agy_cli: enabled }))
    vi.doMock("../../cloud/client", () => ({
      remote: false,
      gateway: false,
      isPersonalCloud: () => false,
      supports: () => true,
      canSearch: () => true,
      subscribe: () => () => {},
      account: () => null,
      apiFetch: vi.fn(),
    }))
    vi.doMock("./CodexLogin", () => ({
      CodexLogin: () => <div data-testid="mock-codex-login">Codex 订阅</div>,
    }))
    vi.doMock("./providerHubApi", async (importOriginal) => {
      const actual = await importOriginal<typeof import("./providerHubApi")>()
      return {
        ...actual,
        fetchProviderPresets: vi.fn(async () => samplePresets),
        fetchProvidersOverview: vi.fn(async () => ({
          providers: [],
          codex_siwc: { enabled: false, authorized: false, available: false },
          allow_personal_agy_cli: false,
          local_clis: [
            {
              preset_id: "agy_cli",
              name: "Antigravity CLI (agy)",
              binary: "agy",
              detected: true,
              launchable: true,
              binary_path: "C:\\Users\\demo\\AppData\\Local\\agy\\bin\\agy.exe",
              description: "仅限电脑单机纯文本对话与 Forge 编排",
              primary: true,
              configured_provider_id: "p-agy",
              configured_enabled: true,
              status_message: "已检测到本机 agy",
              usage_summary: { summary_text: "Gemini 5h 剩 90% · 周剩 98%", buckets: [] },
            },
          ],
          slots: [],
          slot_metadata: {},
        })),
        setPersonalAgyCliSharing: toggleSpy,
      }
    })
    vi.doMock("./learningPersonalizationApi", () => ({
      DEFAULT_GENERATION_PARAMS: { preset: "balanced", temperature: null, top_p: null, top_k: null, max_tokens: null },
      fetchGlobalLearningSettings: vi.fn(async () => ({
        default_reasoning_effort: "auto",
        generation_params: { preset: "balanced", temperature: null, top_p: null, top_k: null, max_tokens: null },
      })),
      updateGlobalLearningSettings: vi.fn(),
    }))
    vi.doMock("../forge/forgeModelCatalog", () => ({
      getSharedForgeModels: vi.fn(async () => null),
    }))

    const { ProvidersSettingsPanel } = await import("./ProvidersSettingsPanel")
    const el = mount(<ProvidersSettingsPanel initialTab="agents" />)
    await flushPromises()

    const switchBtn = el.querySelector('[data-testid="agy-personal-sharing-switch"]') as HTMLButtonElement
    expect(switchBtn).not.toBeNull()
    expect(switchBtn.getAttribute("aria-checked")).toBe("false")
    expect(el.textContent).toContain("允许个人联网（手机端）共享使用")
    expect(el.textContent).toContain("公共云端始终禁用")

    act(() => switchBtn.click())
    await flushPromises()
    expect(toggleSpy).toHaveBeenCalledWith(true)
    expect(switchBtn.getAttribute("aria-checked")).toBe("true")
  })

  test("personal mode readonly view displays opted-in agy_cli with usage refresh and zero local paths or write controls", async () => {
    const fetchUsageSpy = vi.fn(async () => ({
      preset_id: "agy_cli",
      available: true,
      usage_summary: {
        summary_text: "Gemini 5h 剩 92% · 周剩 99%",
        buckets: [{ group: "Gemini", window: "5h", remaining_percent: 92, reset_time: "2026-12-25T20:00:00Z" }],
      },
    }))
    vi.doMock("../../cloud/client", () => ({
      remote: true,
      gateway: true,
      isPersonalCloud: () => true,
      supports: () => true,
      canSearch: () => true,
      subscribe: () => () => {},
      account: () => ({ name: "owner", allow_web_search: 1, profile: "personal" }),
      apiFetch: vi.fn(),
    }))
    vi.doMock("./providerHubApi", async (importOriginal) => {
      const actual = await importOriginal<typeof import("./providerHubApi")>()
      return {
        ...actual,
        fetchProviderPresets: vi.fn(async () => samplePresets),
        fetchProvidersOverview: vi.fn(async () => ({
          providers: [
            {
              id: "p-gemini-first",
              preset_id: "gemini",
              name: "Google Gemini",
              protocol: "gemini" as const,
              base_url: "https://generativelanguage.googleapis.com/v1beta",
              has_api_key: true,
              api_key_masked: "••••",
              enabled: true,
              models: [
                {
                  id: "gemini-2.5-flash",
                  display_name: "Gemini 2.5 Flash",
                  enabled: true,
                  supports_vision: true,
                  supports_reasoning: true,
                  reasoning_efforts: ["low", "medium", "high"],
                  default_reasoning_effort: "medium",
                  supports_structured_outputs: true,
                  slots: ["chat" as const, "vision" as const, "reasoning" as const],
                },
              ],
              extra: {},
              created_at: "2026-12-25T00:00:00Z",
              updated_at: "2026-12-25T00:00:00Z",
            },
            {
              id: "p-agy",
              preset_id: "agy_cli",
              name: "Antigravity CLI (agy)",
              protocol: "local_cli" as const,
              base_url: "",
              has_api_key: false,
              api_key_masked: "",
              enabled: true,
              models: [
                {
                  id: "gemini-4-neon",
                  display_name: "Gemini 4 Neon",
                  enabled: true,
                  supports_vision: false,
                  supports_reasoning: true,
                  reasoning_efforts: ["low", "medium", "high", "xhigh"],
                  default_reasoning_effort: "medium",
                  supports_structured_outputs: true,
                  slots: ["chat" as const, "reasoning" as const],
                },
              ],
              extra: {},
              created_at: "2026-12-25T00:00:00Z",
              updated_at: "2026-12-25T00:00:00Z",
            },
          ],
          codex_siwc: { enabled: false, authorized: false, available: false },
          allow_personal_agy_cli: true,
          local_clis: [
            {
              preset_id: "agy_cli",
              name: "Antigravity CLI (agy)",
              binary: "agy",
              detected: true,
              launchable: true,
              binary_path: "",
              description: "已由电脑主人开启个人联网共享",
              primary: true,
              configured_provider_id: "p-agy",
              configured_enabled: true,
              usage_summary: {
                summary_text: "Gemini 5h 剩 84% · 周剩 96%",
                buckets: [{ group: "Gemini", window: "5h", remaining_percent: 84, reset_time: null }],
              },
            },
          ],
          slots: [],
          slot_metadata: {},
        })),
        fetchAgyCliUsage: fetchUsageSpy,
      }
    })
    vi.doMock("./learningPersonalizationApi", () => ({
      DEFAULT_GENERATION_PARAMS: { preset: "balanced", temperature: null, top_p: null, top_k: null, max_tokens: null },
      fetchGlobalLearningSettings: vi.fn(async () => ({
        default_reasoning_effort: "auto",
        generation_params: { preset: "balanced", temperature: null, top_p: null, top_k: null, max_tokens: null },
      })),
      updateGlobalLearningSettings: vi.fn(),
    }))
    vi.doMock("../forge/forgeModelCatalog", () => ({
      getSharedForgeModels: vi.fn(async () => null),
    }))

    const { ProvidersSettingsPanel } = await import("./ProvidersSettingsPanel")
    const el = mount(<ProvidersSettingsPanel initialTab="api" />)
    await flushPromises()

    // Selecting agy_cli when an API provider is first must NOT snap back to the API provider
    const agyItem = Array.from(el.querySelectorAll(".sn-mhub-side-item")).find((b) =>
      b.textContent?.includes("Antigravity CLI"),
    ) as HTMLButtonElement
    expect(agyItem).toBeDefined()
    act(() => agyItem.click())
    await flushPromises()

    expect(el.querySelector('[data-testid="personal-agy-usage-box"]')).not.toBeNull()
    expect(el.querySelector('[data-testid="personal-agy-usage-text"]')?.textContent).toContain("Gemini 5h 剩 84%")
    expect(el.querySelector('[data-testid="agy-personal-sharing-switch"]')).toBeNull()
    expect(el.textContent).not.toContain("C:\\")
    expect(el.textContent).not.toContain("编辑连接 / 密钥")
    expect(el.textContent).not.toContain("移除")

    const refreshBtn = el.querySelector('[data-testid="refresh-agy-usage-btn"]') as HTMLButtonElement
    act(() => refreshBtn.click())
    await flushPromises()
    expect(fetchUsageSpy).toHaveBeenCalledWith(true)
    expect(el.querySelector('[data-testid="personal-agy-usage-text"]')?.textContent).toContain("Gemini 5h 剩 92%")
  })
})
