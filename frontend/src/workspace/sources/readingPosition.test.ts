import { createElement } from "react"
import { renderToStaticMarkup } from "react-dom/server"
import { afterEach, describe, expect, test, vi } from "vitest"
import {
  READING_POSITION_KEY_PREFIX,
  buildReadingPositionKey,
  clampReadingPage,
  loadReadingPosition,
  parseReadingPage,
  resolveInitialReadingPage,
  saveReadingPosition,
} from "./readingPosition"
import { clearAllSourceCache, setCachedSources } from "./sourceCache"
import { SourceReader } from "./SourceReader"
import type { SourceItem } from "./types"

function createMemoryStorage(initial: Record<string, string> = {}): Storage {
  const store = new Map<string, string>(Object.entries(initial))
  return {
    get length() {
      return store.size
    },
    clear() {
      store.clear()
    },
    getItem(key: string) {
      return store.has(key) ? (store.get(key) ?? null) : null
    },
    key(index: number) {
      return [...store.keys()][index] ?? null
    },
    removeItem(key: string) {
      store.delete(key)
    },
    setItem(key: string, value: string) {
      store.set(key, String(value))
    },
  }
}

function makeSource(overrides: Partial<SourceItem> = {}): SourceItem {
  return {
    id: "src-1",
    notebook_id: "nb-1",
    filename: "lecture.pdf",
    mime: "application/pdf",
    size: 4096,
    sha256: "abc123",
    created_at: "2026-11-25T10:00:00Z",
    version: 1,
    index_status: "not_indexed",
    kind: "pdf",
    ...overrides,
  }
}

afterEach(() => {
  clearAllSourceCache()
  vi.unstubAllGlobals()
})

describe("readingPosition key and per-item localStorage persistence", () => {
  test("builds stable collision-free JSON-tuple keys scoped by notebookId, sourceId, and version", () => {
    const keyA = buildReadingPositionKey("nb-1", "src-1", 1)
    const keyB = buildReadingPositionKey("nb-2", "src-1", 1)
    const keyV2 = buildReadingPositionKey("nb-1", "src-1", 2)

    expect(keyA).toBe(`${READING_POSITION_KEY_PREFIX}["nb-1","src-1",1]`)
    expect(new Set([keyA, keyB, keyV2]).size).toBe(3)

    // Special characters / delimiters in IDs never collide
    expect(buildReadingPositionKey("a:b", "c", 1)).not.toBe(
      buildReadingPositionKey("a", "b:c", 1),
    )

    // Rejects invalid scopes
    expect(buildReadingPositionKey("", "src-1", 1)).toBeNull()
    expect(buildReadingPositionKey(" nb-1 ", "src-1", 1)).toBeNull()
    expect(buildReadingPositionKey("nb-1", "", 1)).toBeNull()
    expect(buildReadingPositionKey("nb-1", "src-1", 0)).toBeNull()
    expect(buildReadingPositionKey("nb-1", "src-1", -1)).toBeNull()
    expect(buildReadingPositionKey("nb-1", "src-1", 1.5)).toBeNull()
    expect(buildReadingPositionKey("nb-1", "src-1", undefined)).toBeNull()
  })

  test("saves and loads one positive safe integer per (notebookId, sourceId, version)", () => {
    const storage = createMemoryStorage()

    expect(saveReadingPosition("nb-1", "src-1", 1, 4, storage)).toBe(true)
    expect(saveReadingPosition("nb-1", "src-1", 2, 7, storage)).toBe(true)
    expect(saveReadingPosition("nb-2", "src-1", 1, 2, storage)).toBe(true)

    expect(storage.getItem(buildReadingPositionKey("nb-1", "src-1", 1)!)).toBe("4")
    expect(loadReadingPosition("nb-1", "src-1", 1, storage)).toBe(4)
    expect(loadReadingPosition("nb-1", "src-1", 2, storage)).toBe(7)
    expect(loadReadingPosition("nb-2", "src-1", 1, storage)).toBe(2)

    // Explicitly returning to page 1 persists cleanly
    expect(saveReadingPosition("nb-1", "src-1", 1, 1, storage)).toBe(true)
    expect(loadReadingPosition("nb-1", "src-1", 1, storage)).toBe(1)
    expect(loadReadingPosition("nb-1", "src-1", 2, storage)).toBe(7)
  })

  test("rejects malformed stored values and invalid page writes without overwriting valid data", () => {
    const malformedValues = [
      "",
      " ",
      "0",
      "01",
      "-3",
      "2.5",
      "1e2",
      "3px",
      "NaN",
      "Infinity",
      "9007199254740992",
      '{"page":2}',
      "abc",
    ]
    for (const raw of malformedValues) {
      expect(parseReadingPage(raw)).toBeNull()
    }
    expect(parseReadingPage(null)).toBeNull()
    expect(parseReadingPage("1")).toBe(1)
    expect(parseReadingPage("42")).toBe(42)

    const storage = createMemoryStorage()
    expect(saveReadingPosition("nb-1", "src-1", 1, 5, storage)).toBe(true)
    expect(saveReadingPosition("nb-1", "src-1", 1, 0, storage)).toBe(false)
    expect(saveReadingPosition("nb-1", "src-1", 1, -2, storage)).toBe(false)
    expect(saveReadingPosition("nb-1", "src-1", 1, 2.5, storage)).toBe(false)
    expect(saveReadingPosition("nb-1", "src-1", 1, Number.NaN, storage)).toBe(false)
    expect(loadReadingPosition("nb-1", "src-1", 1, storage)).toBe(5)
  })

  test("handles throwing or unavailable browser storage gracefully", () => {
    const throwingStorage: Pick<Storage, "getItem" | "setItem"> = {
      getItem() {
        throw new Error("storage blocked")
      },
      setItem() {
        throw new Error("quota exceeded")
      },
    }
    expect(loadReadingPosition("nb-1", "src-1", 1, throwingStorage)).toBeNull()
    expect(saveReadingPosition("nb-1", "src-1", 1, 3, throwingStorage)).toBe(false)
    expect(loadReadingPosition("nb-1", "src-1", 1, null)).toBeNull()
    expect(saveReadingPosition("nb-1", "src-1", 1, 3, null)).toBe(false)
  })
})

describe("page clamping and initial page resolution", () => {
  test("clamps out-of-range pages after page count is known and falls back to 1", () => {
    expect(clampReadingPage(1, 5)).toBe(1)
    expect(clampReadingPage(3, 5)).toBe(3)
    expect(clampReadingPage(99, 5)).toBe(5)
    expect(clampReadingPage(0, 5)).toBe(1)
    expect(clampReadingPage(-4, 5)).toBe(1)
    expect(clampReadingPage(Number.NaN, 5)).toBe(1)
    expect(clampReadingPage(3, 0)).toBe(1)

    expect(resolveInitialReadingPage(null, 5)).toBe(1)
    expect(resolveInitialReadingPage(undefined, 5)).toBe(1)
    expect(resolveInitialReadingPage(0, 5)).toBe(1)
    expect(resolveInitialReadingPage(2.5, 5)).toBe(1)
    expect(resolveInitialReadingPage(4, 5)).toBe(4)
    expect(resolveInitialReadingPage(12, 5)).toBe(5)
    expect(resolveInitialReadingPage(12, 1)).toBe(1)
  })
})

describe("SourceReader versioned PDF & Office viewer wiring smoke", () => {
  test("renders Suspense fallback cleanly for cached pdf and document sources", () => {
    setCachedSources("nb-1", [
      makeSource({ id: "pdf-1", kind: "pdf", filename: "slides.pdf", version: 2 }),
      makeSource({
        id: "doc-1",
        kind: "document",
        filename: "notes.docx",
        mime: "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        version: 1,
      }),
    ])

    const pdfHtml = renderToStaticMarkup(
      createElement(SourceReader, { notebookId: "nb-1", sourceId: "pdf-1" }),
    )
    expect(pdfHtml).toContain("阅读：slides.pdf")
    expect(pdfHtml).toContain("正在初始化 PDF 阅读器")

    const docHtml = renderToStaticMarkup(
      createElement(SourceReader, { notebookId: "nb-1", sourceId: "doc-1" }),
    )
    expect(docHtml).toContain("阅读：notes.docx")
    expect(docHtml).toContain("正在初始化 PDF 阅读器")
  })
})
