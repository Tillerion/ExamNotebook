// @vitest-environment jsdom
import { act } from "react"
import { createRoot } from "react-dom/client"
import { afterEach, expect, it, vi } from "vitest"
import { matchesSavedMarkdown } from "./offlineNoteReceipt"
import { OfflinePack } from "./OfflinePack"
import { getNote, updateNote } from "./journal/api"
import { fetchFlashcardDeck, syncQueuedReview } from "./forge/forgeApi"
import { unlockPack } from "./vault.js"

vi.mock("./ReaderBar", () => ({ useTouchWorkspace: () => false }))
vi.mock("./readerSession", () => ({ readerSession: () => null }))
vi.mock("./journal/ChatSheet", () => ({ ChatSheet: vi.fn() }))
vi.mock("./journal/api", () => ({ getNote: vi.fn(), updateNote: vi.fn() }))
vi.mock("./forge/forgeApi", () => ({ fetchFlashcardDeck: vi.fn(), syncQueuedReview: vi.fn() }))
vi.mock("../cloud/client", () => ({ remote: false, packScope: () => "owner" }))
vi.mock("./offlineKeys", () => ({
  offlineSignal: () => new AbortController().signal, remember: vi.fn(), recall: vi.fn(),
}))
vi.mock("./vault.js", () => ({
  bindPack: async () => "binding", packKey: "pack", ownerKey: "owner", unlockPack: vi.fn(),
}))

const course = "11111111-1111-4111-8111-111111111111"
const asset = (n: number) => "/api/v1/notebooks/" + course + "/note-assets/22222222-2222-4222-8222-22222222222" + n + "/content"
const from = asset(1), to = asset(2)
const draft = (url: string) => [
  "正文 " + from, "![图](" + url + ' "图注")', "![重复][A]", "",
  "[a]: <" + url + ">", "", "~~~", "![示例](" + from + ")", "~~~",
].join("\n")
const original = { id: "target", title: "笔记", markdown: draft(from), updated_at: "v1", dirty: true, request_id: "request" }
const receipt = {
  id: original.id, title: original.title, notebook_id: course, created_at: "v0",
  markdown: draft(to), updated_at: "v2", attachment_rewrites: [{ from, to }],
}

afterEach(() => {
  vi.useRealTimers()
  vi.unstubAllGlobals()
  vi.clearAllMocks()
  localStorage.clear()
})

function browser(active: unknown = compatible, controller: unknown = null) {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true)
  vi.stubGlobal("isSecureContext", true)
  vi.stubGlobal("MessageChannel", class {
    port1 = { close() {}, onmessage: (_: unknown) => {} }
    port2 = { close() {}, postMessage: (data: string) => this.port1.onmessage({ data }) }
  })
  const request = vi.fn((_: string, opts: unknown, fn: () => Promise<void>) => fn())
  vi.stubGlobal("navigator", {
    locks: { request },
    serviceWorker: { controller, getRegistration: async () => ({ active, waiting: compatible }) },
  })
  localStorage.setItem("pack", "ciphertext")
  return request
}
const compatible = {
  postMessage: (query: string, [port]: MessagePort[]) => {
    if (query === "exam:offline-editor") port.postMessage("copy-unsaved-v1")
  },
}

const old = { postMessage() {} }
it.each([
  { action: "同步回电脑", active: old, controller: old },
  { action: "保存这篇笔记", active: old, controller: old },
  { action: "解锁暂存包", active: old, controller: old },
  { action: "清除本机暂存包并重设", active: old, controller: old },
  { action: "同步回电脑", active: compatible, controller: old },
  { action: "同步回电脑", active: null, controller: null },
  { action: "同步回电脑", active: { postMessage: (_: string, [port]: MessagePort[]) => port.postMessage("unknown") }, controller: null },
])(
  "blocks $action before taking the lock without a verified active editor %#", async ({action,active,controller}) => {
    vi.useFakeTimers()
    const request = browser(active, controller)
    const container = document.createElement("div")
    const root = createRoot(container)
    try {
      await act(async () => root.render(<OfflinePack course={course} note={receipt} embedded />))
      await act(async () => {
        Array.from(container.querySelectorAll("button")).find(b => b.textContent === action)!.click()
        await vi.advanceTimersByTimeAsync(5000)
      })
      expect(request).not.toHaveBeenCalled()
      expect(container.textContent).toMatch(/请先复制.*关闭.*重新打开/)
      expect(localStorage.getItem("pack")).toBe("ciphertext")
    } finally {
      act(() => root.unmount())
    }
  },
)

it("keeps unnumbered operations with changed versions without sending them, and syncs an independent rating", async () => {
  browser()
  const card = { id: "first", front: "", back: "", updated_at: "v1", rating: 2 as const }
  const other = { ...card, id: "second" }
  const data = { course, cards: [card, other], note: { ...original, request_id: undefined } }
  const save = vi.fn(async () => {})
  vi.mocked(unlockPack).mockResolvedValue({ data, key: {} as CryptoKey, save, check() {} })
  vi.mocked(getNote).mockResolvedValue(receipt)
  const current = {
    ...card, notebook_id: course, card_type: "qa" as const, source_citation: "", source_id: null, tags: [],
    difficulty: "L1" as const, due_at: "", reps: 1, lapses: 0, state: 1, is_due: false, next_intervals: {}, created_at: "",
  }
  vi.mocked(fetchFlashcardDeck).mockResolvedValue({
    due_queue: [], daily_new_limit: 0, reviewed_today: 0, due_count: 0, new_count: 0,
    cards: [{ ...current, updated_at: "v2" }, { ...current, id: other.id }],
  })
  const container = document.createElement("div")
  const root = createRoot(container)
  try {
    await act(async () => root.render(<OfflinePack course={course} note={receipt} embedded />))
    await act(async () => Array.from(container.querySelectorAll("button")).find(b => b.textContent === "同步回电脑")!.click())
    expect(syncQueuedReview).toHaveBeenCalledTimes(1)
    expect(vi.mocked(syncQueuedReview).mock.calls[0][1]).toBe("second")
    expect(updateNote).not.toHaveBeenCalled()
    expect(data.cards).toEqual([card])
    expect(card).not.toHaveProperty("request_id")
    expect(data.note).toEqual({ ...original, request_id: undefined })
    expect(container.textContent).toMatch(/已同步 1 项.*2 项.*核对/)
  } finally {
    act(() => root.unmount())
  }
})

async function sync(overrides: Record<string, unknown> = {}, failure?: "save" | "changed") {
  browser()
  const data = { course, cards: [], note: { ...original } }
  let stored = { ...original }
  const save = vi.fn(async () => {
    if (failure === "save") throw Error("quota")
    stored = { ...data.note }
  })
  const check = () => {
    if (failure === "changed" && vi.mocked(updateNote).mock.calls.length) throw Error("暂存包已变化")
  }
  vi.mocked(unlockPack).mockResolvedValue({ data, key: {} as CryptoKey, save, check })
  vi.mocked(updateNote).mockResolvedValue({ ...receipt, ...overrides })
  const container = document.createElement("div")
  const root = createRoot(container)
  try {
    await act(async () => root.render(<OfflinePack course={course} note={receipt} embedded />))
    await act(async () => Array.from(container.querySelectorAll("button")).find(b => b.textContent === "同步回电脑")!.click())
    expect(updateNote).toHaveBeenCalledWith(course, original.id, {
      markdown: original.markdown, request_id: original.request_id, expected_updated_at: "v1",
    }, expect.anything(), undefined)
    return { stored, save, text: container.textContent }
  } finally {
    act(() => root.unmount())
  }
}

it("persists only verified image destinations and the new version together before clearing the operation", async () => {
  const { stored, text } = await sync()
  expect(text).toContain("已同步 1 项")
  expect(stored).toEqual({ id: original.id, title: original.title, markdown: draft(to), updated_at: "v2", dirty: false })
})
it("accepts unchanged legacy Markdown without a mapping", async () => {
  expect((await sync({ markdown: draft(from), attachment_rewrites: undefined })).stored.dirty).toBe(false)
})
it.each([
  { id: "other" }, { notebook_id: "other" }, { updated_at: "" }, { updated_at: 123 }, { updated_at: "v1" },
  { attachment_rewrites: undefined }, { attachment_rewrites: null }, { attachment_rewrites: [null] },
  { attachment_rewrites: [{ from, to }, { from, to: asset(3) }] },
  { attachment_rewrites: [{ from, to }, { from: asset(3), to: asset(4) }] },
  { markdown: draft(from) }, { markdown: draft(to) + " " }, { markdown: draft(to).replace(to, from) },
  { markdown: draft(to).replace(from, to) }, { markdown: draft(to).replaceAll(from, to) },
  { markdown: draft(asset(3)) },
  ...["https://example.invalid" + to, to + "?x", to.replace(course, "33333333-3333-4333-8333-333333333333"), "bad"].map(url =>
    ({ markdown: draft(url), attachment_rewrites: [{ from, to: url }] })),
])("retains the original operation for an inconsistent receipt %#", async result => {
  const { stored, text, save } = await sync(result)
  expect(stored).toEqual(original)
  expect(save).not.toHaveBeenCalled()
  expect(text).toContain("无法核对笔记回执")
})
it.each(["changed", "save"] as const)("keeps the durable draft on %s failure", async failure => {
  const { stored, text, save } = await sync({}, failure)
  expect(stored).toEqual(original)
  expect(save).toHaveBeenCalledTimes(failure === "save" ? 1 : 0)
  expect(text).not.toContain("已同步 1 项")
})

it("requires each distinct copy at every matching image, without swapping or reusing targets", () => {
  const other = asset(3), copy = asset(4)
  const body = (a: string, b: string) => [
    "![one](" + a + ") ![two][] ![one](" + a + ") ![two]", "",
    "[two]: " + b, "[two]: " + other,
  ].join("\n")
  const sent = body(from, other)
  const pairs = [{ from, to }, { from: other, to: copy }]
  expect(matchesSavedMarkdown(course, sent, body(to, copy), pairs)).toBe(true)
  expect(matchesSavedMarkdown(course, sent, body(copy, to), pairs)).toBe(false)
  expect(matchesSavedMarkdown(course, sent, body(to, to), [{ from, to }, { from: other, to }])).toBe(false)
  expect(matchesSavedMarkdown(course, sent, body(other, other), [{ from, to: other }])).toBe(false)
})

it.each(["[link](URL)", "![caption](https://example.invalid/URL)", "![caption](URL?size)",
  "![caption](other \"URL\")", "![URL](other)", "[unused]: URL", "    ![code](URL)",
  "`![code](URL)`", "\\![escaped](URL)"])("rejects replacements outside an image destination in %s", text => {
  expect(matchesSavedMarkdown(course, text.replace("URL", from), text.replace("URL", to), [{ from, to }])).toBe(false)
})
