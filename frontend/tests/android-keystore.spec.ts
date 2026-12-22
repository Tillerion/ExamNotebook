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

test("私人安卓锁屏 Keystore 托管、390px 三态明暗截图、离线冷启与异常清理", async ({ page, context }, info) => {
  test.setTimeout(180000)
  page.setDefaultTimeout(9000)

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

  const out = process.env.KEYSTORE_EVIDENCE || info.outputDir
  const shot = (tab: Page, name: string) => tab.screenshot({ path: join(out, name + ".png"), animations: "disabled" })

  try {
    const [origin, pw] = JSON.parse(await read("ready "))
    const errors: string[] = []
    page.on("pageerror", e => errors.push(e.message))
    context.on("page", p => p.on("pageerror", e => errors.push(e.message)))

    let offline = false
    await context.route("**/*", async route => {
      const url = new URL(route.request().url())
      if (url.origin === origin && url.pathname === "/" && url.search === "?offline=android-reader") {
        // Simulates MainActivity.shouldInterceptRequest serving immutable APK asset.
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
      return route.continue()
    })

    // 1. Login on personal gateway.
    await page.goto(origin + "/")
    await page.getByLabel("密码", { exact: true }).fill(pw)
    await button(page, "登录").click()
    await expect(button(page, "切换课程")).toBeVisible()
    await page.waitForFunction(async () => (await navigator.serviceWorker.ready).active?.state === "activated")

    // Save an independent vault.js scratchpad note first so we can verify it is NEVER lost.
    const pack = page.locator(".sn-offline-pack:visible").first()
    await page.getByRole("tab", { name: "笔记列表" }).first().click()
    await page.locator(".sn-notes-panel .sn-journal-item-btn").first().click()
    await pack.locator(":scope > summary").click()
    await pack.getByLabel("独立离线口令").fill("separate pack passphrase")
    await pack.getByRole("button", { name: "保存这篇笔记" }).click()
    await expect(pack.getByRole("status")).toContainText("已加密保存")
    const savedPackBefore = await page.evaluate(() => localStorage.getItem("exam.offline.pack.v1"))
    expect(savedPackBefore).toBeTruthy()

    // Switch to 390px touch mobile viewport for all Android APK / fallback / browser UI & E2E checks.
    const cdp = await context.newCDPSession(page)
    await cdp.send("Emulation.setTouchEmulationEnabled", { enabled: true })
    await page.setViewportSize({ width: 390, height: 844 })
    await expect(page.locator(".sn-workspace")).toHaveAttribute("data-fusion", "phone")

    const openCacheDialog = async () => {
      const menu = page.getByRole("dialog", { name: "课程列表" })
      if (!(await menu.isVisible())) await button(page, "切换课程").click()
      await menu.getByRole("button", { name: "离线下载" }).click()
      const modal = page.getByRole("dialog", { name: "离线下载" })
      await expect(modal).toBeVisible()
      return modal
    }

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

    // 2. State C: Ordinary browser (passphrase flow) 390px light & dark screenshots.
    let modal = await openCacheDialog()
    await expect(modal.getByLabel("课程缓存口令")).toBeVisible()
    await expect(modal.locator(".sn-ks-banner")).toHaveCount(0)
    expect(await modal.evaluate(el => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(1)
    await setTheme("light")
    await shot(page, "390-browser-light")
    await setTheme("dark")
    await shot(page, "390-browser-dark")
    await modal.getByRole("button", { name: "关闭", exact: true }).click()

    // 3. Attach real Android export.js bridge and host harness wired to REAL /auth/android-bind/verify!
    let boundDek: Buffer | null = null
    let boundOwner: string | null = null
    let pendingChallenge: string | null = null
    let deviceSecure = false
    let authCount = 0
    let destroyCount = 0
    let simulateInvalidated = false

    await page.exposeFunction("setTestDeviceSecure", (v: boolean) => { deviceSecure = v })
    await page.exposeFunction("nativeHandleMessage", async (msg: string) => {
      if (msg === "!workspace") return "!bound"
      if (msg === "!ready") {
        return "!ks-state:" + JSON.stringify({
          available: deviceSecure,
          bound: deviceSecure && !!boundDek,
          reason: deviceSecure ? "ok" : "no-lockscreen",
          owner: deviceSecure ? boundOwner : null,
        })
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
        if (!ch) return "!ks-err:" + JSON.stringify({ id, code: "CHALLENGE_EXPIRED" })
        // Direct native HTTP call to real personal gateway (NO cookies, NO Bearer, NO Origin).
        const res = await fetch(origin + "/auth/android-bind/verify", {
          method: "POST",
          headers: { "Content-Type": "application/json", Accept: "application/json" },
          body: JSON.stringify({ code, challenge: ch }),
          redirect: "manual",
        })
        if (res.status !== 200) return "!ks-err:" + JSON.stringify({ id, code: res.status === 403 ? "FORBIDDEN" : "VERIFY_FAILED" })
        const verified = await res.json()
        const prefix = createHash("sha256")
          .update(JSON.stringify([verified.origin, verified.account_id, verified.workspace_id]))
          .digest("hex")
        if (!owner.startsWith(prefix + ".")) return "!ks-err:" + JSON.stringify({ id, code: "OWNER_MISMATCH" })
        authCount++
        if (simulateInvalidated) {
          boundDek = null
          boundOwner = null
          return "!ks-err:" + JSON.stringify({ id, code: "KEY_INVALIDATED" })
        }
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
      Reflect.set(window, "__testNativePort", port1)
      window.postMessage("android-ks-token", location.origin, [port2])
    })

    // 4. State B: Android APK without system lockscreen -> fail-closed fallback to 12-char passphrase.
    await expect.poll(() => page.evaluate(() => document.documentElement.getAttribute("data-android-keystore"))).toBe("no-lockscreen")
    modal = await openCacheDialog()
    await expect(modal.locator(".sn-ks-banner.is-fallback")).toContainText("未设置系统锁屏")
    await expect(modal.getByLabel("课程缓存口令")).toBeVisible()
    expect(await modal.evaluate(el => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(1)
    await setTheme("light")
    await shot(page, "390-apk-nolockscreen-light")
    await setTheme("dark")
    await shot(page, "390-apk-nolockscreen-dark")

    // 5. State A: Android APK with system lockscreen -> clean Keystore one-tap download (no 12-char password box!).
    deviceSecure = true
    await page.evaluate(() => {
      Reflect.get(window, "__testNativePort").postMessage(
        "!ks-state:" + JSON.stringify({ available: true, bound: false, reason: "ok", owner: null }),
      )
    })
    await expect(modal.locator(".sn-ks-banner.is-ready")).toContainText("无需手编 12 位口令")
    await expect(modal.getByLabel("课程缓存口令")).toHaveCount(0)
    await expect(modal.getByRole("button", { name: "锁屏一键下载" })).toBeVisible()
    await expect(modal.locator(".sn-offline-pack")).toContainText("离线刷卡与记笔记")
    expect(await modal.evaluate(el => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(1)
    await setTheme("light")
    await shot(page, "390-apk-keystore-light")
    await setTheme("dark")
    await shot(page, "390-apk-keystore-dark")

    // 6. Execute real one-tap Keystore download via real personal gateway binding!
    await modal.getByRole("button", { name: "锁屏一键下载" }).click()
    await expect(modal.getByRole("status")).toContainText("已通过手机锁屏保护保存", { timeout: 15000 })
    expect(authCount).toBe(1)
    expect(boundDek).not.toBeNull()

    // Verify zero DEK leakage in localStorage, sessionStorage, or DOM.
    const dekB64 = boundDek!.toString("base64")
    const leaked = await page.evaluate(secret => {
      const ls = Object.values(localStorage).join("\n")
      const ss = Object.values(sessionStorage).join("\n")
      return ls.includes(secret) || ss.includes(secret) || document.documentElement.innerHTML.includes(secret)
    }, dekB64)
    expect(leaked).toBe(false)

    // Same-session reuse: QuickRead does NOT prompt lockscreen again!
    await modal.getByRole("button", { name: "快速阅读" }).click()
    await expect(modal.getByRole("button", { name: "已保存笔记" })).toBeVisible()
    expect(authCount).toBe(1)
    await modal.getByText("锁定").click()
    await expect(modal.getByRole("button", { name: "锁屏更新缓存" })).toBeVisible()

    // 7. Offline cold start using REAL mobile-web/src/main/assets/offline-reader.html!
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
        authCount++
        return "!ks-key:" + JSON.stringify({ id, owner: boundOwner, dek: boundDek!.toString("base64") })
      }
      return null
    })
    await cold.evaluate(() => {
      expect_bind: {
        const bind = Reflect.get(window, "__examBindOfflineHost")
        if (!bind("offline-tok")) break expect_bind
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
    await expect(cold.getByRole("button", { name: "已保存笔记" })).toBeVisible()
    await cold.getByRole("button", { name: "已保存笔记" }).click()
    await expect(cold.locator("main")).toContainText("光合作用")
    expect(authCount).toBe(2)
    await cold.close()

    // 8. Reconnect and test KeyPermanentlyInvalidatedException graceful cleanup while preserving vault.js!
    offline = false
    await context.setOffline(false)
    await expect.poll(() => page.evaluate(() => document.documentElement.getAttribute("data-android-keystore"))).toBe("ready")
    simulateInvalidated = true
    await modal.getByRole("button", { name: "快速阅读" }).click()
    await expect(modal.getByRole("status")).toContainText("手机锁屏凭据已变更")
    expect(await page.evaluate(() => localStorage.getItem("exam.offline.pack.v1"))).toBe(savedPackBefore)

    // 9. Re-download, then clear all -> verifies !ks-destroy called and vault.js STILL preserved!
    simulateInvalidated = false
    await modal.getByRole("button", { name: "锁屏一键下载" }).click()
    await expect(modal.getByRole("status")).toContainText("已通过手机锁屏保护保存", { timeout: 15000 })
    page.on("dialog", d => d.accept())
    const beforeDestroy = destroyCount
    await modal.getByRole("button", { name: "清空本机全部离线缓存并重设密钥" }).click()
    await expect(modal.getByRole("status")).toContainText("已清除")
    expect(destroyCount).toBeGreaterThan(beforeDestroy)
    expect(await page.evaluate(() => localStorage.getItem("exam.offline.pack.v1"))).toBe(savedPackBefore)

    // 10. Re-download, then logout -> verifies !ks-destroy called and vault.js STILL preserved (parked)!
    await modal.getByRole("button", { name: "锁屏一键下载" }).click()
    await expect(modal.getByRole("status")).toContainText("已通过手机锁屏保护保存", { timeout: 15000 })
    await modal.getByRole("button", { name: "关闭", exact: true }).click()
    const beforeLogoutDestroy = destroyCount
    await button(page, "设置").click()
    await page.getByText("工作区与账号", { exact: true }).first().click()
    await button(page, "退出登录并撤销会话").click()
    await expect(button(page, "登录")).toBeVisible()
    expect(destroyCount).toBeGreaterThan(beforeLogoutDestroy)
    expect(await page.evaluate(() => localStorage.getItem("exam.offline.pack.v1"))).toBe(savedPackBefore)
    expect(errors).toEqual([])
  } finally {
    if (server.exitCode === null) {
      const exited = once(server, "exit")
      server.stdin.end("stop\n")
      await exited
    }
  }
})
