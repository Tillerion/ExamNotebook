// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import {
  androidKeystoreState,
  destroyAndroidKeystore,
  unlockAndroidCourseKey,
} from "./androidKeystore"
import { lockOffline, offlineSignal, recall } from "./offlineKeys"

describe("androidKeystore bridge", () => {
  beforeEach(() => {
    document.documentElement.removeAttribute("data-android-keystore")
    Reflect.deleteProperty(window, "__examAndroidKeystore")
    lockOffline()
  })

  afterEach(() => {
    document.documentElement.removeAttribute("data-android-keystore")
    Reflect.deleteProperty(window, "__examAndroidKeystore")
    lockOffline()
  })

  it("defaults to mode none outside Android APK", () => {
    const st = androidKeystoreState()
    expect(st).toEqual({
      mode: "none",
      available: false,
      bound: false,
      reason: "none",
      owner: null,
    })
  })

  it("reflects no-lockscreen fallback and ready states accurately", () => {
    document.documentElement.setAttribute("data-android-keystore", "no-lockscreen")
    expect(androidKeystoreState().mode).toBe("no-lockscreen")
    expect(androidKeystoreState().available).toBe(false)

    document.documentElement.setAttribute("data-android-keystore", "ready")
    Object.defineProperty(window, "__examAndroidKeystore", {
      configurable: true,
      value: {
        state: () => ({ available: true, bound: true, reason: "ok", owner: "owner-1" }),
        requestChallenge: vi.fn(),
        unlockWithCode: vi.fn(),
        destroy: vi.fn(),
        openOfflineReader: vi.fn(() => true),
      },
    })
    const st = androidKeystoreState()
    expect(st.mode).toBe("ready")
    expect(st.available).toBe(true)
    expect(st.bound).toBe(true)
    expect(st.owner).toBe("owner-1")
  })

  it("completes challenge -> bind code -> non-extractable key and remembers in memory only", async () => {
    const owner = "a".repeat(64) + ".12345678-1234-4123-8123-1234567890ab"
    const raw = crypto.getRandomValues(new Uint8Array(32))
    const nonExtractable = await crypto.subtle.importKey(
      "raw",
      raw,
      { name: "AES-GCM", length: 256 },
      false,
      ["encrypt", "decrypt"],
    )
    const destroy = vi.fn()
    Object.defineProperty(window, "__examAndroidKeystore", {
      configurable: true,
      value: {
        state: () => ({ available: true, bound: false, reason: "ok", owner: null }),
        requestChallenge: vi.fn(async () => "challenge-token-12345678901234567890123456"),
        unlockWithCode: vi.fn(async (code: string, reqOwner: string, mode: string) => {
          expect(code).toBe("one-time-code-xyz")
          expect(reqOwner).toBe(owner)
          expect(mode).toBe("ensure")
          return { key: nonExtractable, owner }
        }),
        destroy,
        openOfflineReader: vi.fn(() => true),
      },
    })

    const signal = offlineSignal("course")
    const key = await unlockAndroidCourseKey(owner, "ensure", signal, async (ch) => {
      expect(ch).toBe("challenge-token-12345678901234567890123456")
      return { code: "one-time-code-xyz", expires_in: 45 }
    })
    expect(key).toBe(nonExtractable)
    expect(key.extractable).toBe(false)
    expect(recall("course", owner)).toBe(nonExtractable)

    lockOffline("course")
    expect(recall("course", owner)).toBeUndefined()

    destroyAndroidKeystore()
    expect(destroy).toHaveBeenCalledTimes(1)
  })

  it("rejects extractable key or mismatched owner from bridge", async () => {
    const owner = "a".repeat(64) + ".12345678-1234-4123-8123-1234567890ab"
    const extractable = await crypto.subtle.importKey(
      "raw",
      crypto.getRandomValues(new Uint8Array(32)),
      { name: "AES-GCM", length: 256 },
      true,
      ["encrypt", "decrypt"],
    )
    Object.defineProperty(window, "__examAndroidKeystore", {
      configurable: true,
      value: {
        state: () => ({ available: true, bound: false, reason: "ok", owner: null }),
        requestChallenge: vi.fn(async () => "c".repeat(43)),
        unlockWithCode: vi.fn(async () => ({ key: extractable, owner })),
        destroy: vi.fn(),
        openOfflineReader: vi.fn(() => false),
      },
    })
    await expect(
      unlockAndroidCourseKey(owner, "ensure", offlineSignal("course"), async () => ({
        code: "code-1",
        expires_in: 45,
      })),
    ).rejects.toThrow("OWNER_MISMATCH")
    expect(recall("course", owner)).toBeUndefined()
  })

  it("keeps offline-reader.html PINNED_PDF synchronized with pdfjs-dist bundle hash", async () => {
    const load = (spec: string) => import(/* @vite-ignore */ spec)
    const { createHash } = (await load("node:crypto")) as {
      createHash: (alg: string) => { update: (data: string) => { digest: (enc: string) => string } }
    }
    const { readdirSync, readFileSync } = (await load("node:fs")) as {
      readdirSync: (path: string) => string[]
      readFileSync: {
        (path: string | URL): { toString: (enc: string) => string }
        (path: string | URL, enc: string): string
      }
    }
    const { createRequire } = (await load("node:module")) as {
      createRequire: (url: string) => { resolve: (id: string) => string }
    }
    const { dirname, resolve } = (await load("node:path")) as {
      dirname: (p: string) => string
      resolve: (...parts: string[]) => string
    }

    const req = createRequire(import.meta.url)
    const pdfPackage = dirname(req.resolve("pdfjs-dist/package.json"))
    const files: Record<string, string> = {}
    for (const dir of ["cmaps", "standard_fonts", "wasm", "build"]) {
      for (const name of readdirSync(resolve(pdfPackage, dir))) {
        if (dir === "build" && !["pdf.min.mjs", "pdf.worker.min.mjs"].includes(name)) continue
        if (dir === "wasm" && !name.endsWith(".wasm")) continue
        files[name] = readFileSync(resolve(pdfPackage, dir, name)).toString("base64")
      }
    }
    const expectedHash = createHash("sha256").update(JSON.stringify(files)).digest("hex")
    const cwd = (globalThis as unknown as { process: { cwd: () => string } }).process.cwd()
    const offlineHtml = readFileSync(
      resolve(cwd, "../mobile-web/src/main/assets/offline-reader.html"),
      "utf8",
    )
    const match = offlineHtml.match(/const PINNED_PDF = "([0-9a-f]{64})"/)
    expect(match?.[1]).toBe(expectedHash)
  })
})
