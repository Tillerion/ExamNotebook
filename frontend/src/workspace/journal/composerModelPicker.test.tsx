// @vitest-environment jsdom
import { act, createElement } from "react"
import { createRoot, type Root } from "react-dom/client"
import { afterEach, describe, expect, test, vi } from "vitest"
import { apiFetch } from "../../cloud/client"
import { ConversationThreadView } from "./ConversationThreadView"

vi.mock("../../cloud/client", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../cloud/client")>()),
  remote: false,
  supports: () => true,
  apiFetch: vi.fn(),
}))

const roots: Root[] = []
;(globalThis as Record<string, unknown>).IS_REACT_ACT_ENVIRONMENT = true

// JSDOM does not implement HTMLDialogElement.showModal / close natively.
if (typeof HTMLDialogElement !== "undefined") {
  if (!HTMLDialogElement.prototype.showModal) {
    HTMLDialogElement.prototype.showModal = function showModal() {
      this.setAttribute("open", "")
    }
  }
  if (!HTMLDialogElement.prototype.close) {
    HTMLDialogElement.prototype.close = function close() {
      this.removeAttribute("open")
    }
  }
}

afterEach(() => {
  while (roots.length) {
    const r = roots.pop()
    act(() => r?.unmount())
  }
  document.body.innerHTML = ""
  localStorage.clear()
  sessionStorage.clear()
  vi.resetAllMocks()
})

async function flush() {
  for (let i = 0; i < 8; i += 1) {
    await act(async () => {
      await Promise.resolve()
    })
  }
}

const AGY_PROVIDER = {
  id: "prov-agy",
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
      vendor: "google",
      input_modalities: ["text"],
      output_modalities: ["text"],
      supports_vision: false,
      supports_reasoning: true,
      supports_tools: false,
      reasoning_efforts: ["low", "medium", "high", "xhigh"],
      default_reasoning_effort: "medium",
      supports_structured_outputs: true,
      slots: ["chat", "reasoning"],
    },
    {
      id: "gemini-4-carbon",
      display_name: "Gemini 4 Carbon",
      enabled: true,
      vendor: "google",
      input_modalities: ["text"],
      output_modalities: ["text"],
      supports_vision: false,
      supports_reasoning: true,
      supports_tools: false,
      reasoning_efforts: ["low", "medium", "high"],
      default_reasoning_effort: "medium",
      supports_structured_outputs: true,
      slots: ["chat", "reasoning"],
    },
    {
      id: "gemini-pro-orchestrator-neon",
      display_name: "Orchestrator (Neon)",
      enabled: true,
      vendor: "google",
      input_modalities: ["text"],
      output_modalities: ["text"],
      supports_vision: false,
      supports_reasoning: false,
      supports_tools: false,
      reasoning_efforts: [],
      default_reasoning_effort: null,
      supports_structured_outputs: true,
      slots: ["chat"],
    },
  ],
  extra: {},
  created_at: "2026-12-25T00:00:00Z",
  updated_at: "2026-12-25T00:00:00Z",
}

const ZHIPU_CODING_PROVIDER = {
  id: "prov-zhipu-plan",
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
      vendor: "zhipu",
      input_modalities: ["text"],
      output_modalities: ["text"],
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
}

const GEMINI_API_PROVIDER = {
  id: "prov-gemini-api",
  preset_id: "gemini",
  name: "Google Gemini",
  protocol: "gemini",
  base_url: "https://generativelanguage.googleapis.com/v1beta",
  has_api_key: true,
  api_key_masked: "AIza****",
  enabled: true,
  models: [
    {
      id: "gemini-3.8-flash",
      display_name: "Gemini 3.8 Flash",
      enabled: true,
      vendor: "google",
      input_modalities: ["text", "image"],
      output_modalities: ["text"],
      supports_vision: true,
      supports_reasoning: true,
      reasoning_efforts: ["low", "medium", "high"],
      default_reasoning_effort: "medium",
      supports_structured_outputs: true,
      slots: ["chat", "reasoning", "vision"],
    },
  ],
  extra: {},
  created_at: "2026-12-25T00:00:00Z",
  updated_at: "2026-12-25T00:00:00Z",
}

function mockWorkspaceFetch(opts: {
  providers: unknown[]
  responsesAvailable: boolean
  chatSlot?: { provider_id: string; model_id: string } | null
}) {
  vi.mocked(apiFetch).mockImplementation(async (path) => {
    const url = String(path)
    if (url.endsWith("/providers")) {
      return Response.json({
        providers: opts.providers,
        codex_siwc: {
          enabled: opts.responsesAvailable,
          authorized: opts.responsesAvailable,
          available: opts.responsesAvailable,
        },
        local_clis: [],
        slots: opts.chatSlot
          ? [{ slot: "chat", provider_id: opts.chatSlot.provider_id, model_id: opts.chatSlot.model_id, config: {} }]
          : [],
        slot_metadata: {},
      })
    }
    if (url.endsWith("/knowledge/provider")) {
      return Response.json({ responses_available: opts.responsesAvailable })
    }
    if (url.includes("/knowledge/models")) {
      return Response.json({
        available: opts.responsesAvailable,
        status: opts.responsesAvailable ? "ready" : "disabled",
        default_model: "gpt-5.3-codex",
        models: opts.responsesAvailable
          ? [
              {
                slug: "gpt-5.3-codex",
                display_name: "GPT-5.3 Codex",
                supports_vision: true,
                reasoning_efforts: ["low", "medium", "high"],
                default_reasoning_effort: "medium",
              },
            ]
          : [],
      })
    }
    if (url.endsWith("/composer-defaults")) {
      return Response.json({ source_selection_customized: true, source_ids: [], mode: "free" })
    }
    if (url.endsWith("/context")) return Response.json({ usage_ratio: 0 })
    if (url.endsWith("/settings/learning")) return Response.json({})
    return Response.json([])
  })
}

async function mountConversation() {
  const host = document.createElement("div")
  document.body.appendChild(host)
  const root = createRoot(host)
  roots.push(root)
  await act(async () => {
    root.render(
      createElement(ConversationThreadView, {
        notebookId: "nb-1",
        conversationId: "conv-1",
        conversationTitle: "模型分组测试",
      }),
    )
  })
  await flush()
  return host
}

describe("ConversationThreadView unified Subscription / Local CLI vs API model picker", () => {
  test("groups agy_cli and *_coding with Codex under 订阅 / 本机 CLI, isolates pure API, and syncs effort slider", async () => {
    mockWorkspaceFetch({
      providers: [AGY_PROVIDER, ZHIPU_CODING_PROVIDER, GEMINI_API_PROVIDER],
      responsesAvailable: true,
      chatSlot: { provider_id: "prov-agy", model_id: "gemini-4-neon" },
    })

    const host = await mountConversation()
    const trigger = host.querySelector('[data-testid="composer-model-trigger"]') as HTMLButtonElement
    expect(trigger).not.toBeNull()

    // Open model popover and select Antigravity CLI explicitly
    act(() => trigger.click())
    await flush()

    const subTab = host.querySelector('[data-testid="model-camp-subscription_cli"]') as HTMLButtonElement
    const apiTab = host.querySelector('[data-testid="model-camp-api"]') as HTMLButtonElement
    expect(subTab.textContent).toBe("订阅 / 本机 CLI")
    expect(apiTab.textContent).toBe("API 服务")
    expect(subTab.getAttribute("aria-checked")).toBe("true")
    expect(apiTab.getAttribute("aria-checked")).toBe("false")

    // Subscription/CLI camp includes Codex + agy_cli + zhipu_coding, and excludes pure API Gemini
    expect(host.querySelector('[data-testid="sub-provider-codex"]')).not.toBeNull()
    expect(host.querySelector('[data-testid="hub-provider-opt-prov-agy"]')?.textContent).toContain("本机 CLI")
    expect(host.querySelector('[data-testid="hub-provider-opt-prov-zhipu-plan"]')?.textContent).toContain("订阅套餐")
    expect(host.querySelector('[data-testid="hub-provider-opt-prov-gemini-api"]')).toBeNull()

    // Select Antigravity CLI provider and verify folded Gemini 4 Neon shows 4-tier effort slider + updated ariaLabel
    const agyOpt = host.querySelector('[data-testid="hub-provider-opt-prov-agy"]') as HTMLButtonElement
    act(() => agyOpt.click())
    await flush()

    const slider = host.querySelector('[data-testid="hub-reasoning-effort-group"]')
    expect(slider).not.toBeNull()
    expect(slider?.hasAttribute("data-segments")).toBe(false)
    expect(slider?.querySelector('[aria-label="选择模型推理强度"]')).not.toBeNull()
    expect(slider?.textContent).toContain("极高")

    // Collapsed trigger badge identifies CLI (not API)
    expect(host.querySelector('[data-testid="composer-model-identity"]')?.textContent).toBe("CLI")
    expect(trigger.getAttribute("title")).toContain("本机 CLI")

    // An unavailable tier falls back to auto. A legal tier survives the next model switch.
    const chooseModel = (id: string) => act(() =>
      host.querySelector<HTMLButtonElement>('[data-testid="hub-model-opt-' + id + '"]')!.click())
    const draft = () => host.querySelector<HTMLElement>('[data-testid="hub-reasoning-effort-group"]')!
    act(() => draft().querySelectorAll<HTMLButtonElement>(".sn-notch-label-btn")[4].click())
    expect(draft().dataset.value).toBe("xhigh")
    chooseModel("gemini-4-carbon")
    expect(draft().dataset.value).toBe("auto")
    act(() => draft().querySelectorAll<HTMLButtonElement>(".sn-notch-label-btn")[3].click())
    chooseModel("gemini-4-neon")
    expect(draft().dataset.value).toBe("high")

    // Selecting Orchestrator (Neon) hides the effort slider cleanly
    const orchOpt = host.querySelector('[data-testid="hub-model-opt-gemini-pro-orchestrator-neon"]') as HTMLButtonElement
    act(() => orchOpt.click())
    await flush()

    expect(host.querySelector('[data-testid="hub-reasoning-effort-group"]')).toBeNull()
    act(() => host.querySelector<HTMLButtonElement>('[data-testid="model-confirm"]')!.click())
    // Re-open menu to inspect effort slider absence on Orchestrator
    act(() => trigger.click())
    await flush()
    expect(host.querySelector('[data-testid="hub-reasoning-effort-group"]')).toBeNull()

    // Switch to API 服务 camp: ONLY pure API provider appears, no Codex / agy_cli / zhipu_coding
    const apiTabAfter = host.querySelector('[data-testid="model-camp-api"]') as HTMLButtonElement
    act(() => apiTabAfter.click())
    await flush()
    expect(apiTabAfter.getAttribute("aria-checked")).toBe("true")
    expect(host.querySelector('[data-testid="hub-provider-opt-prov-gemini-api"]')).not.toBeNull()
    expect(host.querySelector('[data-testid="hub-provider-opt-prov-agy"]')).toBeNull()
    expect(host.querySelector('[data-testid="hub-provider-opt-prov-zhipu-plan"]')).toBeNull()
    expect(host.querySelector('[data-testid="sub-provider-codex"]')).toBeNull()
    expect(host.querySelector('[data-testid="composer-model-identity"]')?.textContent).toBe("CLI")
    act(() => host.querySelector<HTMLButtonElement>('[data-testid="model-confirm"]')!.click())
    // Pure API should not show CLI/订阅 badge
    expect(host.querySelector('[data-testid="composer-model-identity"]')).toBeNull()
  })

  test("changing a tier then closing does not persist or change the active recipient", async () => {
    mockWorkspaceFetch({providers: [AGY_PROVIDER], responsesAvailable: false,
      chatSlot: {provider_id: "prov-agy", model_id: "gemini-4-neon"}})
    const host = await mountConversation()
    const trigger = host.querySelector<HTMLButtonElement>('[data-testid="composer-model-trigger"]')!
    const before = trigger.textContent
    act(() => trigger.click())
    const slider = host.querySelector<HTMLInputElement>('input[aria-label="选择模型推理强度"]')!
    expect(slider.getAttribute("aria-valuetext")).toContain("自动")
    vi.mocked(apiFetch).mockClear()
    act(() => host.querySelectorAll<HTMLButtonElement>(".sn-hub-picker-group .sn-notch-label-btn")[1].click())
    expect(trigger.textContent).toBe(before)
    act(() => host.querySelector<HTMLButtonElement>('[aria-label="关闭模型菜单"]')!.click())
    expect(vi.mocked(apiFetch).mock.calls.filter(([,init]) => init?.method === "PUT" || init?.method === "PATCH")).toHaveLength(0)
    act(() => trigger.click())
    expect(host.querySelector('input[aria-label="选择模型推理强度"]')?.getAttribute("aria-valuetext")).toContain("自动")
  })

  test("renders clear empty state when switching to an unconfigured camp without breaking active selection", async () => {
    mockWorkspaceFetch({
      providers: [AGY_PROVIDER],
      responsesAvailable: false,
      chatSlot: { provider_id: "prov-agy", model_id: "gemini-4-neon" },
    })

    const host = await mountConversation()
    const trigger = host.querySelector('[data-testid="composer-model-trigger"]') as HTMLButtonElement
    expect(host.querySelector('[data-testid="composer-model-identity"]')?.textContent).toBe("CLI")

    act(() => trigger.click())
    await flush()

    // Switch to empty API 服务 camp
    const apiTab = host.querySelector('[data-testid="model-camp-api"]') as HTMLButtonElement
    act(() => apiTab.click())
    await flush()

    const emptyBox = host.querySelector('[data-testid="model-camp-empty"]')
    expect(emptyBox).not.toBeNull()
    expect(emptyBox?.textContent).toContain("尚未启用任何 API 服务商")
    // Underlying active model remains intact (CLI badge preserved)
    expect(host.querySelector('[data-testid="composer-model-identity"]')?.textContent).toBe("CLI")
  })

  test("personal cloud mode exposes opted-in Antigravity CLI with folded models and effort slider under 订阅 / 本机 CLI", async () => {
    vi.doMock("../../cloud/client", () => ({
      remote: true,
      gateway: true,
      isPersonalCloud: () => true,
      canSearch: () => true,
      supports: () => true,
      account: () => ({ name: "owner", allow_web_search: 1, profile: "personal" }),
      subscribe: () => () => {},
      apiFetch: (...args: Parameters<typeof fetch>) => fetch(...args),
      storage: () => localStorage,
      storageKey: (k: string) => k,
    }))
    mockWorkspaceFetch({
      providers: [AGY_PROVIDER, GEMINI_API_PROVIDER],
      responsesAvailable: false,
      chatSlot: { provider_id: "prov-agy", model_id: "gemini-4-neon" },
    })

    const host = await mountConversation()
    const trigger = host.querySelector('[data-testid="composer-model-trigger"]') as HTMLButtonElement
    expect(trigger).not.toBeNull()
    act(() => trigger.click())
    await flush()

    const subTab = host.querySelector('[data-testid="model-camp-subscription_cli"]') as HTMLButtonElement
    expect(subTab.getAttribute("aria-checked")).toBe("true")
    expect(host.querySelector('[data-testid="hub-provider-opt-prov-agy"]')?.textContent).toContain("Antigravity CLI")
    expect(host.querySelector('[data-testid="hub-model-opt-gemini-4-neon"]')).not.toBeNull()
    expect(host.querySelector('[data-testid="hub-reasoning-effort-group"]')?.textContent).toContain("极高")
  })
})
