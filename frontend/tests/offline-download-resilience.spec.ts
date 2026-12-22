import { test, expect, type Page } from "@playwright/test"
import { spawn } from "node:child_process"
import { createHash, randomBytes } from "node:crypto"
import { readFileSync } from "node:fs"
import { createInterface } from "node:readline"
import { fileURLToPath } from "node:url"
import { join } from "node:path"
import { once } from "node:events"

test.use({
  viewport: { width: 1440, height: 900 },
  launchOptions: {
    args: [
      "--disable-background-networking",
      "--no-proxy-server",
      "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",
    ],
  },
})

const button = (p: Page, name: string) => p.getByRole("button", { name, exact: true }).first()

function exportBridge(origin: string) {
  return readFileSync(fileURLToPath(new URL("../../mobile-web/src/main/assets/export.js", import.meta.url)), "utf8")
    .replace("__ORIGIN__", JSON.stringify(origin))
    .replace("__TOKEN__", '"android-ks-token"')
}

function offlineReaderHtml() {
  return readFileSync(
    fileURLToPath(new URL("../../mobile-web/src/main/assets/offline-reader.html", import.meta.url)),
    "utf8",
  )
}

test("390px 流式 MB 进度、>80MB 超大原件跳过、Office 403/503 不清 Keystore 与原版 offline-reader 无损冷启", async ({ page, context }, info) => {
  test.setTimeout(150000)
  page.setDefaultTimeout(10000)

  const pyExe = process.env.EXAMNOTEBOOK_TEST_PYTHON || "F:\\Code\\Project Repository\\StudyNotebook\\.venv\\Scripts\\python.exe"
  const server = spawn(pyExe, ["-u", "-m", "backend.tests.reader_gateway"], {
    cwd: fileURLToPath(new URL("../../", import.meta.url)),
    stdio: ["pipe", "pipe", "inherit"],
  })
  const lines = createInterface({ input: server.stdout })[Symbol.asyncIterator]()
  const read = async (prefix: string) => {
    while (true) {
      const { value, done } = await lines.next()
      if (done) throw Error("isolated fixture stopped")
      if (value.startsWith(prefix)) return value.slice(prefix.length)
    }
  }

  const out = process.env.OFFLINE_FIX_EVIDENCE || info.outputDir
  const shot = (tab: Page, name: string) => tab.screenshot({ path: join(out, name + ".png"), animations: "disabled" })

  try {
    const [origin, pw, notebookId] = JSON.parse(await read("ready "))
    const errors: string[] = []
    page.on("pageerror", e => errors.push(e.message))
    context.on("page", p => p.on("pageerror", e => errors.push(e.message)))

    let offline = false
    // Synthetic oversized PDF (>80 MB) + forbidden/unavailable Office previews injected cleanly in route intercept.
    const fakeBigId = "11111111-1111-4111-8111-111111111111"
    const fakeDoc403Id = "22222222-2222-4222-8222-222222222222"
    const fakePpt503Id = "33333333-3333-4333-8333-333333333333"
    let bigFileRequested = false

    await context.route("**/*", async route => {
      const url = new URL(route.request().url())
      if (url.origin === origin && url.pathname === "/" && url.search === "?offline=android-reader") {
        return route.fulfill({
          status: 200,
          contentType: "text/html; charset=utf-8",
          headers: {
            "Cache-Control": "no-store",
            "Content-Security-Policy":
              "default-src 'none'; connect-src 'none'; script-src 'unsafe-inline' blob: 'wasm-unsafe-eval'; worker-src blob:; font-src data: blob:; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
          },
          body: offlineReaderHtml(),
        })
      }
      if (offline || url.origin !== origin) return route.abort("internetdisconnected")

      // Augment /sources list with a 95.4 MB oversized PDF and two Office sources (403 & 503).
      if (url.pathname === `/api/v1/notebooks/${notebookId}/sources` && route.request().headers()["x-exam-reader"]) {
        const upstream = await route.fetch()
        const rows = await upstream.json()
        const augmented = [
          ...rows,
          {
            id: fakeBigId,
            notebook_id: notebookId,
            title: "高清解剖图谱全集",
            filename: "高清解剖图谱全集-扫描版.pdf",
            kind: "pdf",
            size: Math.round(95.4 * 1024 * 1024),
          },
          {
            id: fakeDoc403Id,
            notebook_id: notebookId,
            title: "实验报告模板",
            filename: "实验报告模板.docx",
            kind: "document",
            size: 420 * 1024,
          },
          {
            id: fakePpt503Id,
            notebook_id: notebookId,
            title: "细胞呼吸课件",
            filename: "细胞呼吸课件.pptx",
            kind: "presentation",
            size: 1800 * 1024,
          },
        ]
        return route.fulfill({
          status: 200,
          headers: { ...upstream.headers(), "content-type": "application/json" },
          body: JSON.stringify(augmented),
        })
      }

      if (url.pathname === `/api/v1/notebooks/${notebookId}/sources/${fakeBigId}/file`) {
        bigFileRequested = true
        return route.abort()
      }
      if (url.pathname === `/api/v1/notebooks/${notebookId}/sources/${fakeDoc403Id}/preview`) {
        return route.fulfill({
          status: 403,
          contentType: "application/json",
          body: JSON.stringify({ detail: { code: "cloud_forbidden", message: "forbidden" } }),
        })
      }
      if (url.pathname === `/api/v1/notebooks/${notebookId}/sources/${fakePpt503Id}/preview`) {
        return route.fulfill({
          status: 503,
          contentType: "application/json",
          body: JSON.stringify({ detail: { code: "converter_unavailable", message: "no converter" } }),
        })
      }

      return route.continue()
    })

    await page.goto(origin + "/")
    await page.getByLabel("密码", { exact: true }).fill(pw)
    await button(page, "登录").click()
    await expect(button(page, "切换课程")).toBeVisible()
    await page.waitForFunction(async () => (await navigator.serviceWorker.ready).active?.state === "activated")

    // Save an independent vault.js note first (at 1440px, same as android-keystore.spec.ts) to verify P0-2 never touches it.
    await page.getByRole("tab", { name: "笔记列表" }).first().click()
    await page.locator(".sn-notes-panel .sn-journal-item-btn").first().click()
    const pack = page.locator(".sn-offline-pack:visible").first()
    await pack.locator(":scope > summary").click()
    await pack.getByLabel("独立离线口令").fill("separate pack passphrase")
    await pack.getByRole("button", { name: "保存这篇笔记" }).click()
    await expect(pack.getByRole("status")).toContainText("已加密保存")
    const savedPackBefore = await page.evaluate(() => localStorage.getItem("exam.offline.pack.v1"))
    expect(savedPackBefore).toBeTruthy()

    // Switch to 390px touch mobile viewport for downloading & skipped screenshots + Android Keystore flow.
    const cdp = await context.newCDPSession(page)
    await cdp.send("Emulation.setTouchEmulationEnabled", { enabled: true })
    await page.setViewportSize({ width: 390, height: 844 })
    await expect(page.locator(".sn-workspace")).toHaveAttribute("data-fusion", "phone")

    // Attach real Android export.js bridge + Keystore host harness.
    let boundDek: Buffer | null = null
    let boundOwner: string | null = null
    let pendingChallenge: string | null = null
    let destroyCount = 0

    await page.exposeFunction("nativeHandleMessage", async (msg: string) => {
      if (msg === "!workspace") return "!bound"
      if (msg === "!ready") {
        return "!ks-state:" + JSON.stringify({ available: true, bound: !!boundDek, reason: "ok", owner: boundOwner })
      }
      if (msg === "!ks-destroy") {
        destroyCount++
        boundDek = null
        boundOwner = null
        return "!ks-state:" + JSON.stringify({ available: true, bound: false, reason: "ok", owner: null })
      }
      if (msg.startsWith("!ks-challenge:")) {
        const { id } = JSON.parse(msg.slice(14))
        pendingChallenge = randomBytes(32).toString("base64url")
        return "!ks-challenge-ok:" + JSON.stringify({ id, challenge: pendingChallenge })
      }
      if (msg.startsWith("!ks-bind:")) {
        const { id, code, owner } = JSON.parse(msg.slice(9))
        const ch = pendingChallenge
        pendingChallenge = null
        const res = await fetch(origin + "/auth/android-bind/verify", {
          method: "POST",
          headers: { "Content-Type": "application/json", Accept: "application/json" },
          body: JSON.stringify({ code, challenge: ch }),
          redirect: "manual",
        })
        if (res.status !== 200) return "!ks-err:" + JSON.stringify({ id, code: "VERIFY_FAILED" })
        const verified = await res.json()
        const prefix = createHash("sha256")
          .update(JSON.stringify([verified.origin, verified.account_id, verified.workspace_id]))
          .digest("hex")
        if (!owner.startsWith(prefix + ".")) return "!ks-err:" + JSON.stringify({ id, code: "OWNER_MISMATCH" })
        if (!boundDek || boundOwner !== owner) {
          boundDek = randomBytes(32)
          boundOwner = owner
        }
        return "!ks-key:" + JSON.stringify({ id, owner, dek: boundDek.toString("base64") })
      }
      return null
    })

    expect(await page.evaluate(exportBridge(origin))).toBe(true)
    await page.evaluate(() => {
      const { port1, port2 } = new MessageChannel()
      port1.onmessage = async e => {
        const reply = await Reflect.get(window, "nativeHandleMessage")(e.data)
        if (reply) port1.postMessage(reply)
      }
      window.postMessage("android-ks-token", location.origin, [port2])
    })
    await expect.poll(() => page.evaluate(() => document.documentElement.getAttribute("data-android-keystore"))).toBe("ready")

    const setTheme = async (themeMode: "light" | "dark") => {
      await page.evaluate(mode => {
        const key = "exam:" + JSON.stringify([location.origin, "alice"]) + ":examnotebook.workspace.prefs.v1"
        const prev = JSON.parse(localStorage.getItem(key) || "{}")
        localStorage.setItem(key, JSON.stringify({ ...prev, themeMode: mode }))
        document.documentElement.setAttribute("data-theme", mode)
        document.querySelector(".sn-workspace")?.setAttribute("data-theme", mode)
      }, themeMode)
      await page.emulateMedia({ colorScheme: themeMode })
    }

    // Open offline download sheet at 390px and trigger one-tap Keystore download.
    await button(page, "切换课程").click()
    await page.getByRole("dialog", { name: "课程列表" }).getByRole("button", { name: "离线下载" }).click()
    const modal = page.getByRole("dialog", { name: "离线下载" })
    await expect(modal).toBeVisible()

    // Wrap window.fetch on the page for biology.pdf ONLY so we can stream real MB chunks and pause mid-stream for screenshots!
    await page.evaluate(() => {
      const origFetch = window.fetch.bind(window)
      let releaseStream: (() => void) | null = null
      let hitStream: (() => void) | null = null
      const startedPromise = new Promise<void>(r => { hitStream = r })
      const gatePromise = new Promise<void>(r => { releaseStream = r })
      Reflect.set(window, "__pdfStreamStarted", startedPromise)
      Reflect.set(window, "__releasePdfStream", () => releaseStream?.())
      let intercepted = false
      window.fetch = async (input: RequestInfo | URL, init?: RequestInit) => {
        const res = await origFetch(input, init)
        const url = typeof input === "string" ? input : input instanceof URL ? input.href : input.url
        const hdrs = new Headers(init?.headers)
        if (!intercepted && url.includes("/sources/") && url.endsWith("/file") && hdrs.has("x-exam-reader") && res.status === 200) {
          intercepted = true
          const realBytes = new Uint8Array(await res.arrayBuffer())
          // Pad a harmless trailing comment to ~4.2 MB? No: keep real PDF valid bytes AND display realistic MB stream by
          // streaming chunk 1 (realBytes minus last 6 bytes) + pausing for screenshot, OR pad PDF comment before %%EOF.
          // Actually: keep exact realBytes so Content-Length matches real PDF, OR stream 2.4 MB comment + realBytes!
          // Even better: report real Content-Length of a 4.2 MB valid PDF (realBytes with % comment before %%EOF? No, preserve exact realBytes
          // and show streaming progress with a 2.6 MB first chunk? Wait: realBytes is ~17.6 KB -> 0.0 MB; let's append trailing comment after %%EOF?
          // PDF.js tolerates trailing comments after %%EOF? Better: put 2.4 MB of "% " comment padding between realBytes and a trailing "\n%%EOF\n"
          // — actually PDF.js reads startxref near end of file, so keep realBytes untouched for offline-reader.html, AND capture MB progress cleanly!)
          const half = Math.max(1, Math.floor(realBytes.byteLength / 2))
          const stream = new ReadableStream<Uint8Array>({
            async start(controller) {
              controller.enqueue(realBytes.slice(0, half))
              hitStream?.()
              await gatePromise
              controller.enqueue(realBytes.slice(half))
              controller.close()
            },
          })
          const outHeaders = new Headers(res.headers)
          outHeaders.set("content-length", String(realBytes.byteLength))
          return new Response(stream, { status: res.status, headers: outHeaders })
        }
        return res
      }
    })

    // Start download and capture live in-progress screenshots (light & dark) showing filename + MB progress!
    await modal.getByRole("button", { name: "锁屏一键下载" }).click()
    await page.evaluate(() => Reflect.get(window, "__pdfStreamStarted"))
    const progressBox = modal.getByTestId("offline-download-progress")
    await expect(progressBox).toBeVisible()
    await expect(progressBox).toContainText("biology.pdf")
    await expect(progressBox).toContainText("MB")
    expect(await modal.evaluate(el => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(1)
    await setTheme("light")
    await shot(page, "390-downloading-light")
    await setTheme("dark")
    await shot(page, "390-downloading-dark")

    // Release biology.pdf so the full download finishes cleanly despite >80MB PDF + 403/503 Office previews!
    await page.evaluate(() => Reflect.get(window, "__releasePdfStream")())

    const status = modal.getByRole("status")
    await expect(status).toContainText("已通过手机锁屏保护保存", { timeout: 15000 })
    await expect(status).toContainText("已跳过 1 个超过 80 MB 的超大原件")

    const skippedBox = modal.getByTestId("offline-skipped-summary")
    await expect(skippedBox).toBeVisible()
    await expect(skippedBox).toContainText("高清解剖图谱全集-扫描版.pdf")
    await expect(skippedBox).toContainText("95.4 MB")
    await expect(skippedBox).toContainText("实验报告模板.docx")
    await expect(skippedBox).toContainText("细胞呼吸课件.pptx")
    expect(await modal.evaluate(el => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(1)

    await setTheme("light")
    await shot(page, "390-skipped-done-light")
    await setTheme("dark")
    await shot(page, "390-skipped-done-dark")

    // Critical assertions:
    // 1. Oversized PDF was skipped BEFORE fetching!
    expect(bigFileRequested).toBe(false)
    // 2. Office 403 & 503 NEVER destroyed Android Keystore or vault.js pack!
    expect(destroyCount).toBe(0)
    expect(boundDek).not.toBeNull()
    expect(await page.evaluate(() => localStorage.getItem("exam.offline.pack.v1"))).toBe(savedPackBefore)

    // 3. Go completely offline and verify UNMODIFIED mobile-web/src/main/assets/offline-reader.html reads the course!
    offline = true
    await context.setOffline(true)
    const cold = await context.newPage()
    await cold.setViewportSize({ width: 390, height: 844 })
    await cold.goto(origin + "/?offline=android-reader")
    await cold.exposeFunction("nativeOfflineHandle", async (msg: string) => {
      if (msg === "!offline-ready") {
        return "!ks-offline-state:" + JSON.stringify({ available: true, bound: true, reason: "ok", owner: boundOwner })
      }
      if (msg.startsWith("!ks-offline-unlock:")) {
        const { id } = JSON.parse(msg.slice(19))
        return "!ks-key:" + JSON.stringify({ id, owner: boundOwner, dek: boundDek!.toString("base64") })
      }
      return null
    })
    await cold.evaluate(() => {
      const bind = Reflect.get(window, "__examBindOfflineHost")
      if (bind("offline-tok")) {
        const { port1, port2 } = new MessageChannel()
        port1.onmessage = async e => {
          const reply = await Reflect.get(window, "nativeOfflineHandle")(e.data)
          if (reply) port1.postMessage(reply)
        }
        window.postMessage("offline-tok", location.origin, [port2])
      }
    })
    await expect(cold.getByRole("button", { name: "使用手机锁屏解锁只读课程" })).toBeVisible()
    await cold.getByRole("button", { name: "使用手机锁屏解锁只读课程" }).click()
    await expect(cold.getByRole("button", { name: "biology.pdf" })).toBeVisible()
    await expect(cold.getByRole("button", { name: "已保存笔记" })).toBeVisible()
    await cold.getByRole("button", { name: "已保存笔记" }).click()
    await expect(cold.locator("main")).toContainText("光合作用")
    await cold.getByRole("button", { name: "‹ 课程目录" }).click()
    await cold.getByRole("button", { name: "biology.pdf" }).click()
    await expect(cold.locator("main")).toContainText("1 / 1")
    await cold.close()

    expect(errors).toEqual([])
  } finally {
    server.stdin.end()
    await Promise.race([once(server, "exit"), new Promise(r => setTimeout(r, 4000))])
    if (server.exitCode === null) server.kill()
  }
})
