// @vitest-environment jsdom
import { act } from "react"
import { createRoot, type Root } from "react-dom/client"
import { afterEach, describe, expect, test, vi } from "vitest"

const roots: Root[] = []
;(globalThis as Record<string, unknown>).IS_REACT_ACT_ENVIRONMENT = true

afterEach(() => {
  while (roots.length) {
    const r = roots.pop()
    act(() => r?.unmount())
  }
  document.body.innerHTML = ""
  delete (window as unknown as Record<string, unknown>).__examHost
  delete (window as unknown as Record<string, unknown>).chrome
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

const sampleProvider = {
  id: "prov-1",
  preset_id: "openai",
  name: "OpenAI Demo",
  protocol: "openai_compat" as const,
  base_url: "https://api.openai.com/v1",
  has_api_key: true,
  api_key_masked: "••••",
  enabled: true,
  models: [
    {
      id: "gpt-4o-mini",
      display_name: "GPT-4o Mini",
      enabled: true,
      vendor: "openai",
      input_modalities: ["text" as const],
      output_modalities: ["text" as const],
      supports_vision: false,
      supports_reasoning: false,
      supports_tools: true,
      supports_web_search: false,
      slots: ["chat" as const],
    },
  ],
  extra: {},
  created_at: "2026-12-24T00:00:00Z",
  updated_at: "2026-12-24T00:00:00Z",
}

const sampleParserOverview = {
  settings: {
    pdf_parser: "builtin" as const,
    office_parser: "builtin" as const,
    image_parser: "vision_or_ocr" as const,
    image_vision_enabled: true,
    fallback_to_builtin: true,
    mineru_mode: "cloud_api" as const,
    mineru_api_base: "",
    has_mineru_token: true,
    mineru_token_masked: "••••",
    docling_serve_url: "",
    retrieval_strategy: "auto" as const,
    embedding_backend: "local_onnx" as const,
  },
  parsers: [
    {
      id: "builtin",
      display_name: "内置解析器",
      description: "内置",
      supported_kinds: ["pdf", "document", "presentation", "image"],
      available: true,
      mode: "builtin" as const,
      status_message: "就绪",
      requires_config: false,
    },
    {
      id: "mineru",
      display_name: "MinerU",
      description: "云端",
      supported_kinds: ["pdf", "document", "presentation", "image"],
      available: true,
      mode: "cloud_api" as const,
      status_message: "云端已配置",
      requires_config: true,
    },
  ],
  embedding: {
    active_backend: "local_onnx",
    local_model: "BAAI/bge-small-zh-v1.5",
    local_enabled: true,
    cloud_slot_ready: false,
    cloud_provider_name: null,
    cloud_model_id: null,
  },
}

const sampleSkill = {
  id: "custom:demo-skill",
  slug: "demo-skill",
  name: "Demo Custom Skill",
  category: "style" as const,
  description: "Custom test skill",
  aliases: [],
  scopes: ["chat" as const],
  source_kind: "custom" as const,
  source_ref: "",
  base_builtin_id: null,
  warnings: [],
  char_count: 20,
  enabled_global: false,
  markdown: "# Demo Custom Skill\n\nBody.",
  created_at: "2026-12-24T00:00:00Z",
  updated_at: "2026-12-24T00:00:00Z",
}

describe("PR 2 frontend personal vs strict permissions", () => {
  test("ProvidersSettingsPanel shows read-only providers + slots + refresh in personal mode, hides credential mutations", async () => {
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
        fetchProviderPresets: vi.fn(async () => []),
        fetchProvidersOverview: vi.fn(async () => ({
          providers: [sampleProvider],
          codex_siwc: { enabled: false, authorized: false, available: false },
          local_clis: [],
          slots: [{ slot: "chat", provider_id: "prov-1", provider_name: "OpenAI Demo", model_id: "gpt-4o-mini", config: {}, updated_at: null }],
          slot_metadata: { chat: { label: "默认对话", emoji: "", description: "主力模型" } },
        })),
        refreshProviderModels: vi.fn(async () => sampleProvider.models),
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
    const el = mount(<ProvidersSettingsPanel initialTab="slots" />)
    await flushPromises()

    expect(el.querySelector('[data-testid="personal-providers-notice"]')?.textContent).toContain("个人联网下可自由切换默认模型与刷新目录")
    expect(el.querySelector('[data-testid="settings-default-slots"]')).not.toBeNull()
    expect(el.querySelector('[data-testid="personal-web-search-readonly"]')).not.toBeNull()
    expect(el.querySelector('[data-testid="settings-tab-agents"]')).toBeNull()

    // Switch to read-only providers overview tab
    const apiTab = el.querySelector('[data-testid="settings-tab-api"]') as HTMLButtonElement
    act(() => {
      apiTab.click()
    })
    await flushPromises()

    expect(el.querySelector('[data-testid="sync-models-btn-prov-1"]')).not.toBeNull()
    expect(el.querySelector('[data-testid="add-api-provider-btn"]')).toBeNull()
    expect(el.textContent).not.toContain("编辑连接 / 密钥")
    expect(el.textContent).not.toContain("测试连接")
  })

  test("SkillsSettingsPanel allows full editing in personal mode and hides editing in strict mode", async () => {
    vi.doMock("./skillsApi", async (importOriginal) => {
      const actual = await importOriginal<typeof import("./skillsApi")>()
      return {
        ...actual,
        listSkills: vi.fn(async () => [sampleSkill]),
      }
    })

    // 1. Personal mode -> create/import/edit/delete visible
    vi.doMock("../../cloud/client", () => ({
      remote: true,
      isPersonalCloud: () => true,
    }))
    const { SkillsSettingsPanel: PersonalSkills } = await import("./SkillsSettingsPanel")
    const elPersonal = mount(<PersonalSkills />)
    await flushPromises()
    const customTab = elPersonal.querySelector('[data-testid="skills-tab-custom"]') as HTMLButtonElement
    act(() => customTab.click())
    await flushPromises()
    expect(elPersonal.querySelector('[data-testid="skills-create-btn"]')).not.toBeNull()
    expect(elPersonal.querySelector('[data-testid="skills-import-open-btn"]')).not.toBeNull()
    expect(elPersonal.textContent).toContain("复制并自定义")
    expect(elPersonal.textContent).toContain("编辑")
    expect(elPersonal.textContent).toContain("删除")

    // 2. Strict mode -> all edit buttons hidden
    vi.resetModules()
    vi.doMock("./skillsApi", async (importOriginal) => {
      const actual = await importOriginal<typeof import("./skillsApi")>()
      return {
        ...actual,
        listSkills: vi.fn(async () => [sampleSkill]),
      }
    })
    vi.doMock("../../cloud/client", () => ({
      remote: true,
      isPersonalCloud: () => false,
    }))
    const { SkillsSettingsPanel: StrictSkills } = await import("./SkillsSettingsPanel")
    const elStrict = mount(<StrictSkills />)
    await flushPromises()
    const strictCustomTab = elStrict.querySelector('[data-testid="skills-tab-custom"]') as HTMLButtonElement
    act(() => strictCustomTab.click())
    await flushPromises()
    expect(elStrict.querySelector('[data-testid="skills-create-btn"]')).toBeNull()
    expect(elStrict.querySelector('[data-testid="skills-import-open-btn"]')).toBeNull()
    expect(elStrict.textContent).not.toContain("复制并自定义")
  })

  test("ParserRetrievalSettingsPanel hides credentials section and strips sensitive fields in personal mode", async () => {
    const updateSpy = vi.fn(async (payload) => ({
      ...sampleParserOverview,
      settings: { ...sampleParserOverview.settings, ...payload },
    }))
    vi.doMock("../../cloud/client", () => ({
      remote: true,
      isPersonalCloud: () => true,
    }))
    vi.doMock("./providerHubApi", async (importOriginal) => {
      const actual = await importOriginal<typeof import("./providerHubApi")>()
      return {
        ...actual,
        fetchParserHubOverview: vi.fn(async () => sampleParserOverview),
        updateParserHubSettings: updateSpy,
      }
    })

    const { ParserRetrievalSettingsPanel } = await import("./ParserRetrievalSettingsPanel")
    const el = mount(<ParserRetrievalSettingsPanel />)
    await flushPromises()

    expect(el.querySelector('[data-testid="personal-parsers-notice"]')).not.toBeNull()
    expect(el.querySelector('[data-testid="parser-credentials-section"]')).toBeNull()
    expect(el.querySelector('[data-testid="mineru-token-input"]')).toBeNull()

    const saveBtn = el.querySelector('[data-testid="save-parser-settings-btn"]') as HTMLButtonElement
    act(() => saveBtn.click())
    await flushPromises()

    expect(updateSpy).toHaveBeenCalledTimes(1)
    const sent = updateSpy.mock.calls[0][0] as Record<string, unknown>
    expect(sent).not.toHaveProperty("mineru_mode")
    expect(sent).not.toHaveProperty("mineru_api_base")
    expect(sent).not.toHaveProperty("mineru_api_token")
    expect(sent).not.toHaveProperty("docling_serve_url")
  })

  test("desktopHost bridges openSourceLocal/syncSourceLocal only for personal desktop shell with valid UUIDs", async () => {
    const { desktopControls, requestDesktopSourceLocal } = await import("../../cloud/desktopHost")
    const posted: string[] = []
    const docId = "a".repeat(32)
    Object.defineProperty(window, "__examHost", {
      configurable: true,
      value: {
        id: docId,
        online: true,
        proxy: false,
        codex: false,
        tray: false,
        url: window.location.origin + "/",
      },
    })
    Object.defineProperty(window, "chrome", {
      configurable: true,
      value: {
        webview: {
          postMessage: (msg: string) => {
            posted.push(msg)
            const parts = msg.split(":")
            if (parts[1] === "syncSourceLocal") {
              window.dispatchEvent(
                new CustomEvent("exam-source-local", {
                  detail: {
                    ticket: parts[2],
                    ok: true,
                    source_id: parts[4],
                    changed: true,
                    version: 2,
                    size: 512,
                    sha256: "deadbeef",
                  },
                }),
              )
            }
          },
        },
      },
    })

    // Strict profile gets null
    expect(desktopControls(window, true, true, "strict")).toBeNull()

    // Personal desktop shell gets bridge
    const controls = desktopControls(window, true, true, "personal")
    expect(controls).not.toBeNull()

    // logs command allowed in personal online desktop shell
    controls!.send("logs")
    expect(posted.at(-1)).toBe(`${docId}:logs`)

    // Invalid UUID rejected before postMessage
    await expect(
      requestDesktopSourceLocal(controls!, "openSourceLocal", "../bad", "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"),
    ).rejects.toThrow("无效的课程或资料标识")

    // Valid UUID succeeds via private bridge
    const res = await requestDesktopSourceLocal(
      controls!,
      "syncSourceLocal",
      "11111111-2222-3333-4444-555555555555",
      "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee",
    )
    expect(res.ok).toBe(true)
    expect(res.changed).toBe(true)
    expect(res.version).toBe(2)
  })
})
