import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import {
  MAX_OFFLINE_ITEM_BYTES,
  cacheCourse,
  type CacheProgress,
} from "./cacheDownload"
import * as client from "../cloud/client"
import * as readerSessionMod from "./readerSession"
import * as readerStore from "./readerStore"
import * as androidKeystore from "./androidKeystore"

const OWNER = "owner.test-session"
const WORKSPACE = "a".repeat(64)
const COURSE = "course-1"
const ETAG_A = '"0000000000000000000000000000000000000000000000000000000000000001"'
const ETAG_B = '"0000000000000000000000000000000000000000000000000000000000000002"'
const PDF_BYTES = new TextEncoder().encode("%PDF-1.4\n1 0 obj\n<<>>\nendobj\n%%EOF\n")

function makeMemoryStorage() {
  const map = new Map<string, string>()
  return {
    getItem: (k: string) => map.get(k) ?? null,
    setItem: (k: string, v: string) => { map.set(k, String(v)) },
    removeItem: (k: string) => { map.delete(k) },
    clear: () => { map.clear() },
    get length() { return map.size },
    key: (i: number) => Array.from(map.keys())[i] ?? null,
  }
}

function makeMemoryCaches() {
  const stores = new Map<string, Map<string, Response>>()
  const getStore = (name: string) => {
    let s = stores.get(name)
    if (!s) { s = new Map(); stores.set(name, s) }
    return s
  }
  return {
    stores,
    open: async (name: string) => {
      const store = getStore(name)
      return {
        put: async (req: Request | string, res: Response) => {
          const url = typeof req === "string" ? req : req.url
          const buf = await res.clone().arrayBuffer()
          store.set(url, new Response(buf, { status: res.status, headers: res.headers }))
        },
        match: async (req: Request | string) => {
          const url = typeof req === "string" ? req : req.url
          const hit = store.get(url)
          return hit ? hit.clone() : undefined
        },
        keys: async () => Array.from(store.keys()).map(u => new Request(u)),
        delete: async (req: Request | string) => store.delete(typeof req === "string" ? req : req.url),
      }
    },
    match: async (req: Request | string, opts?: { cacheName?: string }) => {
      const url = typeof req === "string" ? req : req.url
      const s = opts?.cacheName ? stores.get(opts.cacheName) : undefined
      const hit = s?.get(url)
      return hit ? hit.clone() : undefined
    },
    keys: async () => Array.from(stores.keys()),
    has: async (name: string) => stores.has(name),
    delete: async (name: string) => stores.delete(name),
  }
}

function makeMemoryIdb() {
  const table = new Map<string, unknown>()
  const makeReq = <T>(result: T) => ({ result } as IDBRequest<T>)
  return {
    table,
    open: () => {
      const req: Record<string, unknown> = {}
      const db = {
        createObjectStore: () => ({}),
        transaction: () => {
          const tx: Record<string, unknown> = {}
          const store = {
            getAll: () => {
              queueMicrotask(() => (tx.oncomplete as (() => void) | undefined)?.())
              return makeReq(Array.from(table.values()))
            },
            get: (k: string) => {
              queueMicrotask(() => (tx.oncomplete as (() => void) | undefined)?.())
              return makeReq(table.get(k))
            },
            put: (v: unknown, k: string) => {
              table.set(k, v)
              queueMicrotask(() => (tx.oncomplete as (() => void) | undefined)?.())
              return makeReq(k)
            },
            delete: (k: string) => {
              table.delete(k)
              queueMicrotask(() => (tx.oncomplete as (() => void) | undefined)?.())
              return makeReq(undefined)
            },
            clear: () => {
              table.clear()
              queueMicrotask(() => (tx.oncomplete as (() => void) | undefined)?.())
              return makeReq(undefined)
            },
          }
          tx.objectStore = () => store
          return tx
        },
        close: () => {},
      }
      queueMicrotask(() => {
        req.result = db
        ;(req.onsuccess as (() => void) | undefined)?.()
      })
      return req
    },
  }
}

describe("cacheDownload resilience (P0-1 & P0-2)", () => {
  let ls: ReturnType<typeof makeMemoryStorage>
  let memCaches: ReturnType<typeof makeMemoryCaches>
  let memIdb: ReturnType<typeof makeMemoryIdb>
  let sessionCtrl: AbortController
  let revokeSpy: ReturnType<typeof vi.spyOn>
  let destroySpy: ReturnType<typeof vi.spyOn>
  let aesKey: CryptoKey
  let engineHash: string

  beforeEach(async () => {
    ls = makeMemoryStorage()
    ls.setItem(readerStore.readerBinding, OWNER)
    ls.setItem("exam.offline.pack.v1", '{"encrypted":"keep-me-intact"}')
    memCaches = makeMemoryCaches()
    memIdb = makeMemoryIdb()
    sessionCtrl = new AbortController()

    vi.stubGlobal("location", { origin: "https://personal.test:8443" })
    vi.stubGlobal("localStorage", ls)
    vi.stubGlobal("caches", memCaches)
    vi.stubGlobal("indexedDB", memIdb)
    vi.stubGlobal("navigator", {
      locks: {
        request: async (_name: string, optsOrFn: unknown, maybeFn?: unknown) => {
          const fn = typeof optsOrFn === "function" ? optsOrFn : maybeFn
          return (fn as () => Promise<unknown>)()
        },
      },
      serviceWorker: {
        getRegistration: async () => ({ active: { state: "activated" } }),
      },
    })

    const enginePayload = new TextEncoder().encode('{"engine":"ok"}').buffer
    engineHash = await readerStore.readerHash(enginePayload)
    vi.stubGlobal("__READER_ENGINE__", engineHash)
    vi.stubGlobal("fetch", vi.fn(async (url: string) => {
      if (url.includes("/assets/reader-")) {
        return new Response(enginePayload, { status: 200 })
      }
      throw new Error("unexpected fetch " + url)
    }))

    vi.spyOn(readerSessionMod, "readerSession").mockReturnValue({
      owner: OWNER,
      workspace: WORKSPACE,
      controller: sessionCtrl,
    })
    revokeSpy = vi.spyOn(readerSessionMod, "revokeReader").mockResolvedValue(undefined)
    destroySpy = vi.spyOn(androidKeystore, "destroyAndroidKeystore").mockImplementation(() => {})
    aesKey = await crypto.subtle.generateKey({ name: "AES-GCM", length: 256 }, false, ["encrypt", "decrypt"])
  })

  afterEach(() => {
    vi.restoreAllMocks()
    vi.unstubAllGlobals()
  })

  it("exports exact 80 MB single-file limit and keeps seal/unseal wire format compatible", async () => {
    expect(MAX_OFFLINE_ITEM_BYTES).toBe(80 * 1024 * 1024)
    const plain = new TextEncoder().encode("offline-reader-contract")
    const sealed = await readerStore.seal(aesKey, "owner/course/url/tag", plain)
    expect(sealed.byteLength).toBe(12 + plain.byteLength + 16)
    const decrypted = await readerStore.unseal(aesKey, "owner/course/url/tag", sealed)
    expect(new Uint8Array(decrypted)).toEqual(plain)
  })

  it("streams PDF with real-time filename + MB progress, skips >80MB via all 3 guards, and never revokes on Office 403/503", async () => {
    const requestedUrls: string[] = []
    vi.spyOn(client, "apiFetch").mockImplementation(async (path: string) => {
      requestedUrls.push(path)
      if (path.endsWith("/sources")) {
        return new Response(JSON.stringify([
          { id: "pdf-ok", notebook_id: COURSE, title: "Normal", kind: "pdf", filename: "lecture-1.pdf", size: PDF_BYTES.byteLength },
          { id: "pdf-meta-big", notebook_id: COURSE, title: "MetaBig", kind: "pdf", filename: "huge-meta.pdf", size: 2048 },
          { id: "pdf-hdr-big", notebook_id: COURSE, title: "HdrBig", kind: "pdf", filename: "huge-header.pdf", size: 100 },
          { id: "pdf-stream-big", notebook_id: COURSE, title: "StreamBig", kind: "pdf", filename: "huge-stream.pdf", size: 100 },
          { id: "doc-403", notebook_id: COURSE, title: "Office403", kind: "document", filename: "slides-403.docx", size: 100 },
          { id: "ppt-503", notebook_id: COURSE, title: "Office503", kind: "presentation", filename: "deck-503.pptx", size: 100 },
        ]), { status: 200, headers: { "content-type": "application/json", etag: ETAG_A } })
      }
      if (path.endsWith("/conversations")) {
        return new Response("[]", { status: 200, headers: { "content-type": "application/json", etag: ETAG_A } })
      }
      if (path.endsWith("/sources/pdf-ok/file")) {
        const half = Math.floor(PDF_BYTES.byteLength / 2)
        const stream = new ReadableStream<Uint8Array>({
          start(controller) {
            controller.enqueue(PDF_BYTES.slice(0, half))
            controller.enqueue(PDF_BYTES.slice(half))
            controller.close()
          },
        })
        return new Response(stream, {
          status: 200,
          headers: {
            "content-type": "application/vnd.examnotebook.canvas-stream",
            "content-length": String(PDF_BYTES.byteLength),
            etag: ETAG_B,
          },
        })
      }
      if (path.endsWith("/sources/pdf-hdr-big/file")) {
        return new Response(PDF_BYTES, {
          status: 200,
          headers: {
            "content-type": "application/vnd.examnotebook.canvas-stream",
            "content-length": "4096",
            etag: ETAG_B,
          },
        })
      }
      if (path.endsWith("/sources/pdf-stream-big/file")) {
        // No Content-Length header, but streams more than maxItemBytes (1024).
        const stream = new ReadableStream<Uint8Array>({
          start(controller) {
            controller.enqueue(new Uint8Array(700))
            controller.enqueue(new Uint8Array(700))
            controller.close()
          },
        })
        return new Response(stream, {
          status: 200,
          headers: {
            "content-type": "application/vnd.examnotebook.canvas-stream",
            etag: ETAG_B,
          },
        })
      }
      if (path.endsWith("/sources/doc-403/preview")) {
        return new Response(JSON.stringify({ detail: { code: "cloud_forbidden" } }), { status: 403 })
      }
      if (path.endsWith("/sources/ppt-503/preview")) {
        return new Response(JSON.stringify({ detail: { code: "converter_unavailable" } }), { status: 503 })
      }
      // All JSON study categories
      const empty = path.includes("flashcards") ? '{"cards":[]}' : path.includes("notes")
        ? JSON.stringify([{ id: "n1", notebook_id: COURSE, title: "笔记一", markdown: "正文" }])
        : "[]"
      return new Response(empty, { status: 200, headers: { "content-type": "application/json", etag: ETAG_A } })
    })

    const progressEvents: CacheProgress[] = []
    const res = await cacheCourse(
      COURSE,
      "Biology",
      aesKey,
      new AbortController().signal,
      (_done, _total, detail) => {
        if (detail) progressEvents.push(detail)
      },
      undefined,
      "keystore",
      { maxItemBytes: 1024, idleTimeoutMs: 5000 },
    )

    // Layer 1 prevented fetching huge-meta.pdf entirely!
    expect(requestedUrls.some(u => u.includes("pdf-meta-big"))).toBe(false)

    // P0-2: 403 and 503 MUST NEVER call revokeReader or destroyAndroidKeystore or wipe vault.js!
    expect(revokeSpy).not.toHaveBeenCalled()
    expect(destroySpy).not.toHaveBeenCalled()
    expect(ls.getItem("exam.offline.pack.v1")).toBe('{"encrypted":"keep-me-intact"}')

    // Progress events reported filename + streaming byte progress for lecture-1.pdf!
    expect(progressEvents.some(p => p.currentTitle === "lecture-1.pdf" && p.loadedBytes === PDF_BYTES.byteLength && p.totalBytes === PDF_BYTES.byteLength)).toBe(true)

    // Skipped list contains all 3 oversized PDFs + both unavailable Office previews!
    expect(res?.skipped.map(s => [s.title, s.reason])).toEqual([
      ["huge-meta.pdf", "too_large"],
      ["huge-header.pdf", "too_large"],
      ["huge-stream.pdf", "too_large"],
      ["slides-403.docx", "unavailable"],
      ["deck-503.pptx", "unavailable"],
    ])

    // Saved course index is intact & decryptable with normal PDF + notes!
    const savedRow = memIdb.table.get(COURSE) as readerStore.CourseIndex
    expect(savedRow).toBeTruthy()
    const catalog = await readerStore.readCatalog(savedRow, aesKey)
    expect(catalog.items.map(i => i.title)).toContain("lecture-1.pdf")
    expect(catalog.items.map(i => i.title)).toContain("已保存笔记")
    const pdfRes = savedRow.resources.find(r => r.url === "sources/pdf-ok/file")!
    const decryptedPdf = await readerStore.readBody(savedRow, pdfRes, aesKey)
    expect(new Uint8Array(decryptedPdf)).toEqual(PDF_BYTES)
  })

  it("skips a stalled file on per-item idle timeout without blocking remaining files", async () => {
    vi.spyOn(client, "apiFetch").mockImplementation(async (path: string) => {
      if (path.endsWith("/sources")) {
        return new Response(JSON.stringify([
          { id: "pdf-stall", notebook_id: COURSE, title: "Stall", kind: "pdf", filename: "stalled.pdf", size: 100 },
          { id: "pdf-ok", notebook_id: COURSE, title: "OK", kind: "pdf", filename: "good.pdf", size: PDF_BYTES.byteLength },
        ]), { status: 200, headers: { "content-type": "application/json", etag: ETAG_A } })
      }
      if (path.endsWith("/conversations")) {
        return new Response("[]", { status: 200, headers: { "content-type": "application/json", etag: ETAG_A } })
      }
      if (path.endsWith("/sources/pdf-stall/file")) {
        // Emits 1 small chunk then hangs forever!
        const stream = new ReadableStream<Uint8Array>({
          start(controller) {
            controller.enqueue(new Uint8Array([37, 80, 68, 70]))
          },
        })
        return new Response(stream, {
          status: 200,
          headers: {
            "content-type": "application/vnd.examnotebook.canvas-stream",
            "content-length": "500",
            etag: ETAG_B,
          },
        })
      }
      if (path.endsWith("/sources/pdf-ok/file")) {
        return new Response(PDF_BYTES, {
          status: 200,
          headers: {
            "content-type": "application/vnd.examnotebook.canvas-stream",
            "content-length": String(PDF_BYTES.byteLength),
            etag: ETAG_B,
          },
        })
      }
      return new Response(path.includes("flashcards") ? '{"cards":[]}' : "[]", {
        status: 200,
        headers: { "content-type": "application/json", etag: ETAG_A },
      })
    })

    const res = await cacheCourse(
      COURSE,
      "Biology",
      aesKey,
      new AbortController().signal,
      () => {},
      undefined,
      "keystore",
      { idleTimeoutMs: 120 },
    )
    expect(revokeSpy).not.toHaveBeenCalled()
    expect(res?.skipped).toHaveLength(1)
    expect(res?.skipped[0]).toMatchObject({ title: "stalled.pdf", reason: "idle_timeout" })
    const savedRow = memIdb.table.get(COURSE) as readerStore.CourseIndex
    expect(savedRow.resources.some(r => r.url === "sources/pdf-ok/file")).toBe(true)
  })

  it("still calls revokeReader on true 401 session failure", async () => {
    vi.spyOn(client, "apiFetch").mockResolvedValue(new Response(null, { status: 401 }))
    await expect(
      cacheCourse(COURSE, "Biology", aesKey, new AbortController().signal, () => {}, undefined, "keystore"),
    ).rejects.toThrow(/登录已失效/)
    expect(revokeSpy).toHaveBeenCalledWith(OWNER)
  })
})
