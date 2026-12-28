// @vitest-environment jsdom
import { act, createElement } from "react"
import { createRoot } from "react-dom/client"
import { afterEach, expect, it, vi } from "vitest"
import { apiFetch } from "../../cloud/client"
import { loadConversationComposerState, saveConversationComposerState, saveGlobalComposerLocalPref } from "../settings/learningPersonalizationApi"
import { loadDraftRecipient, saveDraftRecipient, useDraftAttachments } from "./useConversationDraft"
import { ConversationThreadView } from "./ConversationThreadView"

vi.mock("../../cloud/client", async importOriginal => ({
  ...await importOriginal<typeof import("../../cloud/client")>(),
  remote: true,
  supports: (feature: string) => feature === "desktop_preferences" || feature === "models",
  apiFetch: vi.fn(),
}))

afterEach(() => {
  localStorage.clear()
  sessionStorage.clear()
  vi.resetAllMocks()
  vi.unstubAllGlobals()
})

it("requires a new choice after an old tab submitted without disclosing its backup", () => {
  sessionStorage.setItem("sn.draft:nb:chat", "旧提问")
  saveDraftRecipient("nb", "chat", {provider: "responses", model: "first"})
  sessionStorage.setItem("sn.turn:nb:chat", JSON.stringify({
    signature: JSON.stringify({question: "旧提问", provider: "responses", model: "first"}),
  }))
  expect(loadDraftRecipient("nb", "chat")).toEqual({provider: "responses"})
})

it("offers a legacy tab's pending image for confirmation without overwriting another draft", async () => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true)
  const root = createRoot(document.createElement("div"))
  const id = "ccd6f15f-3261-4e36-bc3f-35c1a1dc4380"
  const receipt = JSON.stringify({signature: JSON.stringify({question: "旧提问", attachment_ids: [id]})})
  sessionStorage.setItem("sn.turn:nb:chat", receipt)
  sessionStorage.setItem("sn.draft:nb:chat", "旧提问")
  sessionStorage.setItem("sn.turn:nb:other", receipt)
  sessionStorage.setItem("sn.draft:nb:other", "已修改")
  vi.mocked(apiFetch).mockResolvedValue(Response.json([{ id }]))
  let state: ReturnType<typeof useDraftAttachments>
  function Probe({ chat }: { chat: string }) {
    state = useDraftAttachments("nb", chat)
    return null
  }
  try {
    await act(async () => root.render(createElement(Probe, { chat: "chat" })))
    expect(state!).toMatchObject({recovery: "confirm", items: [{id}]})
    expect(sessionStorage.getItem("sn.turn:nb:chat")).toBe(receipt)
    await act(async () => root.render(createElement(Probe, { chat: "other" })))
    expect(state!).toMatchObject({recovery: "ready", items: []})
    expect(apiFetch).toHaveBeenCalledTimes(1)
  } finally {
    await act(async () => root.unmount())
  }
})

async function checkProvider(expected: "hub" | "responses", delayed: "providers" | "knowledge/provider", orphan = false) {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true)
  const container = document.createElement("div")
  const root = createRoot(container)
  const initial = loadConversationComposerState("chat")
  const writes: unknown[] = []
  let release!: () => void
  const pending = new Promise<void>(resolve => { release = resolve })
  vi.mocked(apiFetch).mockImplementation(async (path, init) => {
    if (path.endsWith("/" + delayed)) await pending
    if (path.endsWith("/providers")) return Response.json({
      slots: orphan ? [{slot: "chat", provider_id: null, model_id: "deleted"}] : [], providers: [{
        id: "api", name: "Test API", enabled: true, preset_id: "custom_openai",
        protocol: "openai_compat", models: [{id: "fixture", display_name: "Fixture"}],
      }],
    })
    if (path.endsWith("/knowledge/provider")) return Response.json({responses_available: false})
    if (path.endsWith("/composer-defaults")) {
      if (init?.method === "PUT") writes.push(JSON.parse(String(init.body)))
      return Response.json({source_selection_customized: true, source_ids: [], mode: "free"})
    }
    if (path.endsWith("/context")) return Response.json({usage_ratio: 0})
    if (path.endsWith("/settings/learning")) return Response.json({})
    return Response.json([])
  })
  try {
    await act(async () => root.render(createElement(ConversationThreadView, {
      notebookId: "nb", conversationId: "chat", conversationTitle: "Test",
    })))
    const earlyWrites = writes.slice()
    const beforeResolution = loadConversationComposerState("chat")
    await act(async () => release())
    expect(writes.length).toBeGreaterThan(0)
    for (const write of writes) expect(write).toMatchObject({provider: expected, mode: "free"})
    expect(loadConversationComposerState("chat")).toMatchObject({
      provider: expected, providerId: expected === "hub" && !orphan ? "api" : null,
    })
    expect(earlyWrites).toEqual([])
    expect(beforeResolution).toEqual(initial)
    expect(container.querySelector('[data-testid="composer-model-trigger"]')?.textContent)
      .toContain(expected === "hub" && !orphan ? "Fixture" : "模型不可用")
  } finally {
    act(() => root.unmount())
  }
}

it("waits for Hub before persisting the effective remote provider without a model preference", async () => {
  await checkProvider("hub", "providers")
})

it("recovers an implicit legacy responses thread without saving the unresolved channel", async () => {
  saveConversationComposerState("chat", {mode: "free", provider: "responses", sourceIds: []})
  await checkProvider("hub", "knowledge/provider")
})

it("keeps an explicitly selected unavailable subscription even when Hub loads first", async () => {
  saveGlobalComposerLocalPref({provider: "responses", model: null, reasoningEffort: null})
  await checkProvider("responses", "knowledge/provider")
})

it("preserves a concrete subscription model saved on the conversation", async () => {
  saveConversationComposerState("chat", {mode: "free", provider: "responses", model: "fixture-sub", sourceIds: []})
  await checkProvider("responses", "providers")
  expect(loadConversationComposerState("chat")?.model).toBe("fixture-sub")
})

it("never redirects a subscription draft to an available API provider", async () => {
  sessionStorage.setItem("sn.draft:nb:chat", "Unsent")
  saveDraftRecipient("nb", "chat", {provider: "responses"})
  await checkProvider("responses", "knowledge/provider")
})

it("requires reselection after deleting a bound Hub instead of choosing the next provider", async () => {
  await checkProvider("hub", "providers", true)
})

it("pins the visible catalog default for a draft even when the subscription slot was blank", async () => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true)
  sessionStorage.setItem("sn.draft:nb:chat", "Unsent")
  let slot = ""
  vi.mocked(apiFetch).mockImplementation(async path => {
    if (path.endsWith("/providers")) return Response.json({
      slots: [{ slot: "chat", provider_kind: "codex_siwc", model_id: slot }], providers: [],
    })
    if (path.endsWith("/knowledge/provider")) return Response.json({ responses_available: true })
    if (path.endsWith("/knowledge/models")) return Response.json({
      available: true, default_model: "visible", models: [{ slug: "visible" }, { slug: "other" }],
    })
    if (path.endsWith("/composer-defaults")) return Response.json({ source_ids: [], mode: "free" })
    if (path.endsWith("/settings/learning")) return Response.json({})
    if (path.endsWith("/context")) return Response.json({ usage_ratio: 0 })
    return Response.json([])
  })
  for (slot of ["", "other"]) {
    const container = document.createElement("div")
    const root = createRoot(container)
    try {
      await act(async () => root.render(createElement(ConversationThreadView, {
        notebookId: "nb", conversationId: "chat", conversationTitle: "Test",
      })))
      expect(loadDraftRecipient("nb", "chat")).toEqual({ provider: "responses", model: "visible" })
      expect(container.querySelector('[data-testid="composer-model-trigger"]')?.textContent).toContain("visible")
    } finally {
      act(() => root.unmount())
    }
  }
})
