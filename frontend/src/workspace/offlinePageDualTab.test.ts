// @vitest-environment jsdom
import { afterEach, describe, expect, it, vi } from "vitest"
import { ownerKey, packKey, unlockPack } from "./vault.js"
import vaultRaw from "./vault.js?raw"
import offlinePageSource from "./offlinePage.js?raw"

const vaultSource = vaultRaw.replace(/^export /gm, "")

type LockTask = () => Promise<void>

class SharedLocks {
  private tail = Promise.resolve()
  private holdRelease: (() => void) | null = null

  holdNext() {
    let release!: () => void
    const gate = new Promise<void>(r => { release = r })
    this.holdRelease = release
    const prev = this.tail
    this.tail = prev.then(() => gate)
    return () => { this.holdRelease?.(); this.holdRelease = null }
  }

  request(_name: string, fn: LockTask): Promise<void> {
    const next = this.tail.then(fn)
    this.tail = next.catch(() => {})
    return next
  }
}

type OfflineTab = {
  main: HTMLElement
  listeners: Map<string, ((e: Event) => void)[]>
  dispatchStorage: (key: string | null, newValue: string | null, oldValue?: string | null) => void
  unlock: (password: string) => Promise<void>
  textarea: () => HTMLTextAreaElement | null
  button: (text: string) => HTMLButtonElement | undefined
  typeIntoNote: (value: string) => void
}

function createOfflineTab(locks: SharedLocks, storageMap: Map<string, string>, allTabs: OfflineTab[]): OfflineTab {
  const doc = document.implementation.createHTMLDocument("ExamNotebook · 离线")
  const main = doc.createElement("main")
  doc.body.append(main)

  const listeners = new Map<string, ((e: Event) => void)[]>()
  const tab: OfflineTab = {
    main,
    listeners,
    dispatchStorage(key, newValue, oldValue = null) {
      const event = { key, newValue, oldValue } as unknown as Event
      for (const fn of listeners.get("storage") ?? []) fn(event)
    },
    async unlock(password: string) {
      const input = main.querySelector("input") as HTMLInputElement
      expect(input).not.toBeNull()
      input.value = password
      const btn = Array.from(main.querySelectorAll("button")).find(b => b.textContent === "解锁暂存包")!
      btn.click()
      await vi.waitFor(() => {
        expect(main.querySelector("h1")?.textContent).toBe("离线复习")
      }, { timeout: 5000 })
    },
    textarea() {
      return main.querySelector('textarea[aria-label="离线笔记正文"]')
    },
    button(text: string) {
      return Array.from(main.querySelectorAll("button")).find(b => b.textContent?.includes(text))
    },
    typeIntoNote(value: string) {
      const area = this.textarea()!
      expect(area).not.toBeNull()
      area.value = value
      area.dispatchEvent(new Event("input"))
    },
  }
  allTabs.push(tab)

  const localStorageProxy = {
    getItem(key: string) { return storageMap.has(key) ? storageMap.get(key)! : null },
    setItem(key: string, value: string) {
      const prev = storageMap.has(key) ? storageMap.get(key)! : null
      storageMap.set(key, String(value))
      for (const peer of allTabs) {
        if (peer !== tab) peer.dispatchStorage(key, String(value), prev)
      }
    },
    removeItem(key: string) {
      const prev = storageMap.has(key) ? storageMap.get(key)! : null
      storageMap.delete(key)
      for (const peer of allTabs) {
        if (peer !== tab) peer.dispatchStorage(key, null, prev)
      }
    },
  }

  const win = {
    addEventListener(type: string, fn: (e: Event) => void) {
      const list = listeners.get(type) ?? []
      list.push(fn)
      listeners.set(type, list)
    },
  }

  const runner = new Function(
    "window", "document", "localStorage", "location", "navigator", "crypto",
    vaultSource + "\n" + offlinePageSource,
  )
  runner(
    win,
    doc,
    localStorageProxy,
    { origin: "http://127.0.0.1:18938", reload: vi.fn() },
    { locks },
    globalThis.crypto,
  )
  return tab
}

async function seedPack(
  storageMap: Map<string, string>,
  password: string,
  binding = "owner-hash/v2-seed",
) {
  storageMap.set(ownerKey, binding)
  vi.stubGlobal("localStorage", {
    getItem: (k: string) => storageMap.has(k) ? storageMap.get(k)! : null,
    setItem: (k: string, v: string) => { storageMap.set(k, String(v)) },
    removeItem: (k: string) => { storageMap.delete(k) },
  })
  vi.stubGlobal("location", { origin: "http://127.0.0.1:18938" })
  const vault = await unlockPack(password, binding, "course-1")
  vault.data.cards = [
    { id: "c1", front: "第一题", back: "答案一", updated_at: "2026-12-29T00:00:00Z" },
    { id: "c2", front: "第二题", back: "答案二", updated_at: "2026-12-29T00:00:00Z" },
  ]
  vault.data.note = {
    id: "n1", title: "课程笔记", markdown: "原始正文", updated_at: "2026-12-29T00:00:00Z",
  }
  await vault.save()
}

describe("offline dual-tab flashcard review vs unsaved note protection", () => {
  afterEach(() => {
    vi.unstubAllGlobals()
  })

  it("preserves Tab B unsaved note when Tab A reviews flashcards across repeated writes without overwriting Tab A", async () => {
    const storageMap = new Map<string, string>()
    const password = "dual-tab-passphrase-123"
    await seedPack(storageMap, password)

    const locks = new SharedLocks()
    const tabs: OfflineTab[] = []
    const tabA = createOfflineTab(locks, storageMap, tabs)
    const tabB = createOfflineTab(locks, storageMap, tabs)
    await tabA.unlock(password)
    await tabB.unlock(password)

    // Tab B edits note without clicking save
    tabB.typeIntoNote("原始正文\n第二页正在写的未保存笔记")
    expect(tabB.textarea()?.value).toBe("原始正文\n第二页正在写的未保存笔记")

    // Tab A flips and rates first card, then second card
    tabA.button("翻面查看答案")!.click()
    tabA.button("完全掌握")!.click()
    await vi.waitFor(() => {
      expect(tabA.main.textContent).toContain("待同步 1 项")
    })

    // Tab B must keep unsaved note read-only for copying, never wiped
    expect(tabB.textarea()?.value).toBe("原始正文\n第二页正在写的未保存笔记")
    expect(tabB.textarea()?.readOnly).toBe(true)
    expect(tabB.main.textContent).toContain("请先复制下方正文")

    // Tab A rates second card -> Tab B STILL keeps unsaved note
    tabA.button("翻面查看答案")!.click()
    tabA.button("不熟悉")!.click()
    await vi.waitFor(() => {
      expect(tabA.main.textContent).toContain("待同步 2 项")
    })
    expect(tabB.textarea()?.value).toBe("原始正文\n第二页正在写的未保存笔记")
    expect(tabB.textarea()?.readOnly).toBe(true)

    // Verify encrypted pack retained both flashcard ratings intact
    const verified = await unlockPack(password, storageMap.get(ownerKey)!, "course-1")
    expect(verified.data.cards.filter(c => c.rating)).toHaveLength(2)
    expect(verified.data.note?.markdown).toBe("原始正文")
  })

  it("preserves Tab B unsaved note when Tab B tries to save while Tab A already holds lock and writes a card rating", async () => {
    const storageMap = new Map<string, string>()
    const password = "dual-tab-lock-passphrase"
    await seedPack(storageMap, password)

    const locks = new SharedLocks()
    const tabs: OfflineTab[] = []
    const tabA = createOfflineTab(locks, storageMap, tabs)
    const tabB = createOfflineTab(locks, storageMap, tabs)
    await tabA.unlock(password)
    await tabB.unlock(password)

    tabB.typeIntoNote("并发竞争时的未保存笔记")
    tabA.button("翻面查看答案")!.click()

    const release = locks.holdNext()
    tabA.button("完全掌握")!.click()
    tabB.button("保存离线笔记")!.click()
    release()

    await vi.waitFor(() => {
      expect(tabA.main.textContent).toContain("待同步 1 项")
    })
    await vi.waitFor(() => {
      expect(tabB.textarea()?.readOnly).toBe(true)
    })
    expect(tabB.textarea()?.value).toBe("并发竞争时的未保存笔记")
    expect(tabB.main.textContent).toContain("请先复制下方正文")

    // Tab A's rating must NOT be overwritten by Tab B's stale snapshot
    const verified = await unlockPack(password, storageMap.get(ownerKey)!, "course-1")
    expect(verified.data.cards.filter(c => c.rating)).toHaveLength(1)
    expect(verified.data.note?.markdown).toBe("原始正文")
  })

  it("preserves Tab B unsaved note when online workbench unparks the same legacy ownerKey, but hides on foreign/locked owner", async () => {
    const storageMap = new Map<string, string>()
    const password = "legacy-unpark-passphrase"
    const legacyOwner = "owner-hash/v1-legacy"
    await seedPack(storageMap, password, "locked:" + legacyOwner)

    const locks = new SharedLocks()
    const tabs: OfflineTab[] = []
    const tabB = createOfflineTab(locks, storageMap, tabs)
    await tabB.unlock(password)

    tabB.typeIntoNote("旧包解锁后的未保存笔记")

    // Another tab (online workbench bindPack) unparks the exact same owner
    storageMap.set(ownerKey, legacyOwner)
    tabB.dispatchStorage(ownerKey, legacyOwner, "locked:" + legacyOwner)

    expect(tabB.textarea()?.value).toBe("旧包解锁后的未保存笔记")
    expect(tabB.textarea()?.readOnly).toBe(true)
    expect(tabB.main.textContent).toContain("请先复制下方正文")

    // Switching to a different owner or re-locking MUST hide the draft
    storageMap.set(ownerKey, "locked:" + legacyOwner)
    tabB.dispatchStorage(ownerKey, "locked:" + legacyOwner, legacyOwner)
    expect(tabB.textarea()).toBeNull()
  })

  it("preserves text typed while a flashcard rating or note save commit is awaiting the pack lock", async () => {
    const storageMap = new Map<string, string>()
    const password = "inflight-typing-passphrase"
    await seedPack(storageMap, password)

    const locks = new SharedLocks()
    const tabs: OfflineTab[] = []
    const tab = createOfflineTab(locks, storageMap, tabs)
    await tab.unlock(password)

    // Case 1: User rates a card while lock is held, then starts typing into note before commit finishes
    tab.button("翻面查看答案")!.click()
    const releaseCard = locks.holdNext()
    tab.button("完全掌握")!.click()
    tab.typeIntoNote("原始正文\n刷卡写入期间刚打的新笔记")
    releaseCard()

    await vi.waitFor(() => {
      expect(tab.main.textContent).toContain("待同步 1 项")
    })
    expect(tab.textarea()?.value).toBe("原始正文\n刷卡写入期间刚打的新笔记")
    expect(tab.textarea()?.hasAttribute("data-unsaved")).toBe(true)

    // Case 2: User clicks save note while lock is held, then keeps typing more text before save finishes
    const releaseNote = locks.holdNext()
    tab.button("保存离线笔记")!.click()
    tab.typeIntoNote("原始正文\n刷卡写入期间刚打的新笔记\n保存中继续追加的第二段")
    releaseNote()

    await vi.waitFor(() => {
      expect(tab.main.textContent).toContain("待同步 2 项")
    })
    expect(tab.textarea()?.value).toBe("原始正文\n刷卡写入期间刚打的新笔记\n保存中继续追加的第二段")
    expect(tab.textarea()?.hasAttribute("data-unsaved")).toBe(true)
  })

  it("re-enables flashcard and lock buttons when unsaved edits are reverted back to saved text", async () => {
    const storageMap = new Map<string, string>()
    const password = "revert-buttons-passphrase"
    await seedPack(storageMap, password)

    const locks = new SharedLocks()
    const tabs: OfflineTab[] = []
    const tab = createOfflineTab(locks, storageMap, tabs)
    await tab.unlock(password)

    tab.typeIntoNote("临时输入")
    expect(tab.button("锁定")?.disabled).toBe(true)
    expect(tab.button("翻面查看答案")?.disabled).toBe(true)

    tab.typeIntoNote("原始正文")
    expect(tab.textarea()?.hasAttribute("data-unsaved")).toBe(false)
    expect(tab.button("锁定")?.disabled).toBe(false)
    expect(tab.button("翻面查看答案")?.disabled).toBe(false)
  })

  it("keeps unsaved note text copyable and leaves stored pack untouched when localStorage quota is exceeded during save", async () => {
    const storageMap = new Map<string, string>()
    const password = "quota-exceeded-passphrase"
    await seedPack(storageMap, password)
    const beforeCipher = storageMap.get(packKey)!

    const locks = new SharedLocks()
    const tabs: OfflineTab[] = []
    const tab = createOfflineTab(locks, storageMap, tabs)
    await tab.unlock(password)

    // Inject quota failure on packKey write
    const origSet = storageMap.set.bind(storageMap)
    storageMap.set = (key: string, value: string) => {
      if (key === packKey) throw new DOMException("QuotaExceededError", "QuotaExceededError")
      return origSet(key, value)
    }

    tab.typeIntoNote("满额时未写入的离线笔记")
    tab.button("保存离线笔记")!.click()

    await vi.waitFor(() => {
      expect(tab.main.textContent).toContain("未写入")
    })
    expect(tab.textarea()?.value).toBe("满额时未写入的离线笔记")
    expect(tab.textarea()?.readOnly).toBe(true)
    expect(tab.main.textContent).toContain("请先复制下方正文")
    expect(storageMap.get(packKey)).toBe(beforeCipher)
  })
})
