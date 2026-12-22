import { mkdir, readFile, readdir, writeFile } from "node:fs/promises"
import { join } from "node:path"
import { testWithMockChat } from "./mock-openai-sse"
import { citationButton, citationForEvidence } from "./citation-test-utils"
import { expect, test, type Browser, type Page } from "@playwright/test"

async function buildSyntheticPdf(
  browser: Browser,
  title: string,
  pages: string[],
): Promise<Buffer> {
  const fixture = await browser.newPage({ viewport: { width: 520, height: 360 } })
  const html = pages
    .map((body, index) => {
      const pageBreak = index === 0 ? "" : ' style="break-before: page"'
      return `<section${pageBreak}><h1>${title} - 第 ${index + 1} 页</h1><p>${body}</p></section>`
    })
    .join("")
  await fixture.setContent(html)
  const buffer = await fixture.pdf({ format: "A4" })
  await fixture.close()
  return buffer
}

async function selectCourse(page: Page, title: string): Promise<void> {
  await page.getByRole("button", { name: "切换课程", exact: true }).click()
  await page.getByRole("button", { name: new RegExp(title) }).click()
}

const testWithProvider = testWithMockChat("合成资料引用模型", [], (_attempt, body) => {
  const citation = citationForEvidence(body, "降价会提高总收益")
  return { chunks: [citation ? `降价会提高总收益。[${citation}]` : "没有找出包含总收益的引用。"] }
})

testWithProvider.describe("Phase 2 第二轮：来源自动索引、删除同步与历史引用保留", () => {
  testWithProvider("导入自动索引无需手动触发、检索引用、删除同步阅读器与选源并保留历史摘录、同文件可重导", async ({
    baseURL,
    page,
    request,
    browser,
    upstream,
  }, testInfo) => {
    if (!baseURL) throw new Error("Playwright workspace server URL is required")
    const origin = new URL(baseURL).origin
    const headers = { Origin: origin, "X-ExamNotebook-Action": "workspace" }
    const consoleErrors: string[] = []
    const pageErrors: string[] = []
    page.on("console", (msg) => {
      if (msg.type() === "error" && !/net::ERR_FAILED/i.test(msg.text())) {
        consoleErrors.push(msg.text())
      }
    })
    page.on("pageerror", (err) => pageErrors.push(err.message))

    await page.route("**/*", (route) => {
      const url = new URL(route.request().url())
      return url.origin === origin ||
        url.protocol === "data:" ||
        url.protocol === "blob:"
        ? route.continue()
        : route.abort()
    })

    // Create course and conversation via real API
    const nbRes = await request.post(`${origin}/api/v1/notebooks`, {
      headers,
      data: { title: "来源生命周期实测" },
    })
    expect(nbRes.status()).toBe(201)
    const { id: notebookId } = await nbRes.json()

    const convRes = await request.post(
      `${origin}/api/v1/notebooks/${notebookId}/conversations`,
      { headers, data: { title: "自动索引与删除问答" } },
    )
    expect(convRes.status()).toBe(201)
    const { id: conversationId } = await convRes.json()

    const pdfBuffer = await buildSyntheticPdf(browser, "弹性分析", [
      "需求价格弹性衡量需求量对价格变动的敏感程度。",
      "当需求价格弹性绝对值大于 1 时，降价会提高总收益。",
    ])
    const mdBuffer = Buffer.from(
      "# 回归诊断\r\n\r\n多重共线性会放大回归系数的标准误，可通过方差膨胀因子 VIF 检查。\r\n",
      "utf-8",
    )

    await page.setViewportSize({ width: 1440, height: 900 })
    await page.goto(origin)
    await selectCourse(page, "来源生命周期实测")

    // 1. Upload PDF and Markdown through the real browser file input — DO NOT click manual index!
    const fileInput = page.getByLabel("选择要导入的资料文件")
    await fileInput.setInputFiles([
      { name: "弹性分析.pdf", mimeType: "application/pdf", buffer: pdfBuffer },
      { name: "回归诊断.md", mimeType: "text/markdown", buffer: mdBuffer },
    ])

    const sourceList = page.getByRole("list", { name: "来源文件列表" })
    // Both rows appear and automatically settle to 可检索 without clicking any index button!
    await expect(
      sourceList.getByRole("button", { name: /弹性分析\.pdf/ }),
    ).toContainText("可检索", { timeout: 10000 })
    await expect(
      sourceList.getByRole("button", { name: /回归诊断\.md/ }),
    ).toContainText("可检索", { timeout: 10000 })

    const sourcePath = `/api/v1/notebooks/${notebookId}/sources`
    const imported = await request.get(sourcePath)
    expect(imported.ok()).toBeTruthy()
    const originalPdf = (await imported.json()).find((source: { filename: string }) => source.filename === "弹性分析.pdf")
    expect(originalPdf?.id).toBeTruthy()

    // Open 弹性分析.pdf in reader so we verify open reader tab closes on deletion
    await sourceList.getByRole("button", { name: /弹性分析\.pdf/ }).click()
    await expect(page.getByLabel("阅读：弹性分析.pdf", { exact: true })).toBeVisible()

    // 2. Open conversation -> both auto-indexed sources are immediately available in picker
    await page.getByRole("tab", { name: /^对话/ }).click()
    await page.locator(`[data-conversation-row-id="${conversationId}"]`).click()

    const thread = page.locator(`[data-conversation-id="${conversationId}"]`)
    const sourceMenu = thread.getByTestId("composer-sources-trigger")
    await sourceMenu.click()
    const picker = thread.getByRole("region", { name: "课程资料与回答依据" })
    await picker.getByRole("radio", { name: "仅限资料" }).click()
    await picker.getByLabel(/弹性分析\.pdf/).check()
    await picker.getByLabel(/回归诊断\.md/).check()
    await picker.getByRole("button", { name: "关闭资料选择菜单" }).click()

    // Ask question targeting 弹性分析.pdf page 2
    await thread.getByLabel("输入课程问题").fill("需求价格弹性绝对值大于1时降价会怎样？")
    await thread.getByRole("button", { name: "发送", exact: true }).click()
    await expect.poll(() => upstream.requests.length).toBe(1)
    expect(JSON.stringify(upstream.requests[0].body).normalize("NFKC").replace(/\s/g, "")).toContain("降价会提高总收益")
    const citationBtn = await citationButton(thread, /定位引用 S\d：弹性分析\.pdf 第 2 页/)
    await expect(citationBtn).toBeVisible()

    // Jump to citation so 弹性分析.pdf is open with active citation nav, then pin it
    await citationBtn.click()
    await expect(page.getByLabel("弹性分析.pdf 第 2 页", { exact: true })).toBeVisible()

    await page.getByRole("tab", { name: /^来源/ }).click()

    // Capture desktop screenshot showing auto-indexed sources + delete buttons + reader
    await page.screenshot({
      path: testInfo.outputPath("source-lifecycle-desktop.png"),
      animations: "disabled",
    })

    // 3. Test keyboard Escape cancellation on delete confirmation dialog first
    const deletePdfBtn = page.getByRole("button", { name: "删除 弹性分析.pdf", exact: true })
    await deletePdfBtn.focus()
    await deletePdfBtn.click()
    const confirmDialog = page.getByRole("alertdialog", { name: "删除资料" })
    await expect(confirmDialog).toBeVisible()
    await expect(confirmDialog.getByRole("button", { name: "取消", exact: true })).toBeFocused()
    await page.keyboard.press("Escape")
    await expect(confirmDialog).toBeHidden()
    await expect(deletePdfBtn).toBeFocused()

    // 4. Now confirm deletion of 弹性分析.pdf
    await deletePdfBtn.click()
    await expect(confirmDialog).toBeVisible()
    await page.screenshot({
      path: testInfo.outputPath("source-delete-confirm.png"),
      animations: "disabled",
    })
    await confirmDialog.getByRole("button", { name: "确认删除", exact: true }).click()
    await expect(confirmDialog).toBeHidden()

    // Disappears from source list AND open reader tab closes!
    await expect(sourceList.getByRole("button", { name: /弹性分析\.pdf/ })).toHaveCount(0)
    await expect(page.getByRole("tab", { name: /弹性分析\.pdf/ })).toHaveCount(0)

    // Back in conversation: deleted source is gone from selection and picker,
    // while historical message and citation remain visible!
    await page.getByRole("tab", { name: "自动索引与删除问答" }).click()
    await expect(thread).toContainText("已移除状态或版本失效的资料：弹性分析.pdf")
    await expect(thread.getByLabel("本次选中的资料")).not.toContainText("弹性分析.pdf")
    await expect(thread.getByLabel("本次选中的资料")).toContainText("回归诊断.md")
    await sourceMenu.click()
    await expect(picker).not.toContainText("弹性分析.pdf")
    await expect(picker).toContainText("回归诊断.md")
    await picker.getByRole("button", { name: "关闭资料选择菜单" }).click()

    // Clicking the deleted source's historical citation opens unavailable banner with saved excerpt visible!
    await citationBtn.click()
    const unavailableBanner = page.getByTestId("reader-citation-unavailable")
    await expect(unavailableBanner).toBeVisible()
    await expect(unavailableBanner).toContainText("原文位置不可用")
    await expect(unavailableBanner).toContainText("弹性分析.pdf")
    await expect(unavailableBanner).toContainText("未找到该资料")
    await expect(unavailableBanner).toContainText("总收益")

    // 5. Reimport the EXACT same PDF file -> succeeds with new identity and auto-indexes to 可检索!
    await fileInput.setInputFiles({
      name: "弹性分析.pdf",
      mimeType: "application/pdf",
      buffer: pdfBuffer,
    })
    await expect(
      sourceList.getByRole("button", { name: /弹性分析\.pdf/ }),
    ).toContainText("可检索", { timeout: 10000 })

    const reimported = await request.get(sourcePath)
    expect(reimported.ok()).toBeTruthy()
    const newPdf = (await reimported.json()).find((source: { filename: string }) => source.filename === "弹性分析.pdf")
    expect(newPdf?.id).toBeTruthy()
    expect(newPdf.id).not.toBe(originalPdf.id)
    expect((await request.get(`${sourcePath}/${originalPdf.id}/file`)).status()).toBe(404)

    // Verify narrow mobile viewport renders compact source list actions cleanly without overflow
    await page.setViewportSize({ width: 390, height: 844 })
    await page.locator(".sn-mobile-nav").getByRole("button", { name: "来源", exact: true }).click()
    await page.getByRole("tab", { name: /^来源/ }).click()
    await expect(sourceList.getByRole("button", { name: /弹性分析\.pdf/ })).toBeVisible()
    const hasOverflow = await page.evaluate(
      () => document.documentElement.scrollWidth > window.innerWidth,
    )
    expect(hasOverflow).toBe(false)
    await page.screenshot({
      path: testInfo.outputPath("source-lifecycle-mobile.png"),
      animations: "disabled",
    })

    expect(pageErrors).toEqual([])
    expect(consoleErrors).toEqual([])
  })
})


test("从文件行、右键和属性选择重索引方式", async ({ page, request, baseURL }, testInfo) => {
  if (!baseURL) throw new Error("Playwright workspace server URL is required")
  const headers = { Origin: baseURL, "X-ExamNotebook-Action": "workspace" }
  const course = await request.post("/api/v1/notebooks", {
    headers,
    data: { title: "重索引引擎验收" },
  })
  expect(course.status()).toBe(201)
  const { id } = await course.json()

  await page.setViewportSize({ width: 390, height: 844 })
  await page.goto(baseURL)
  await selectCourse(page, "重索引引擎验收")
  await page.getByLabel("选择要导入的资料文件").setInputFiles({
    name: "索引样例.md",
    mimeType: "text/markdown",
    buffer: Buffer.from("# 索引示例\n\n选择新的解析方式。"),
  })
  await expect(page.getByRole("tab", { name: "索引样例.md" })).toBeVisible()
  await page.locator(".sn-mobile-nav").getByRole("button", { name: "来源", exact: true }).click()
  await page.getByRole("tab", { name: /^来源/ }).click()

  const source = page.getByRole("list", { name: "来源文件列表" })
    .getByRole("button", { name: /索引样例\.md/ })
  await expect(source).toContainText("可检索")
  const dialog = page.getByRole("dialog", { name: "重新索引" })
  await page.getByRole("button", { name: "重索引", exact: true }).click()
  await expect(dialog).toBeVisible()
  await expect(dialog).toContainText("上次使用")
  await expect(dialog.getByRole("radio", { name: /内置/ })).toBeEnabled()
  await expect(dialog.getByText(/MinerU|视觉大模型|Windows 本机 OCR/)).toHaveCount(0)
  await page.screenshot({ path: testInfo.outputPath("reindex-390.png") })
  await page.keyboard.press("Escape")
  await expect(dialog).toBeHidden()

  await page.setViewportSize({ width: 1440, height: 900 })
  await source.click({ button: "right" })
  await page.getByRole("menuitem", { name: "重新索引" }).click()
  await expect(dialog).toBeVisible()
  await dialog.getByRole("button", { name: "取消" }).click()

  await source.click({ button: "right" })
  await page.getByRole("menuitem", { name: "属性" }).click()
  const properties = page.getByTestId("source-properties-dialog")
  await properties.getByRole("button", { name: "重新索引" }).click()
  await dialog.getByRole("radio", { name: /内置/ }).check()
  const response = page.waitForResponse((result) =>
    result.request().method() === "POST" &&
    result.url().includes(`/notebooks/${id}/sources/`) &&
    new URL(result.url()).searchParams.get("parser_id") === "builtin",
  )
  await page.screenshot({ path: testInfo.outputPath("reindex-1440.png") })
  await dialog.getByRole("button", { name: "开始索引" }).click()
  expect((await response).status()).toBe(200)
  await expect(dialog).toBeHidden()
  await expect(properties).toBeVisible()
  await expect(source).toContainText("可检索")
})

for (const mounted of [false, true]) {
  test(`Obsidian 预览换库再关闭不改${mounted ? "现有挂载" : "未绑定课程"}，确认后才同步`, async ({
    baseURL, page, request,
  }, testInfo) => {
    const origin = new URL(baseURL!).origin
    const headers = { Origin: origin, "X-ExamNotebook-Action": "workspace" }
    await page.route("**/*", (route) => new URL(route.request().url()).origin === origin
      ? route.continue() : route.abort())
    const title = mounted ? "预览保留挂载" : "预览不建立绑定"
    const created = await request.post("/api/v1/notebooks", { headers, data: { title } })
    expect(created.status()).toBe(201)
    const base = `/api/v1/notebooks/${(await created.json()).id}`
    const binding = async () => (await (await request.get(base + "/obsidian/binding")).json()).binding
    async function addVault(name: string) {
      const path = testInfo.outputPath(name)
      await mkdir(join(path, ".obsidian"), { recursive: true })
      await writeFile(join(path, "fixture.md"), "# " + name, "utf8")
      const response = await request.post("/api/v1/obsidian/vaults", {
        headers, data: { name: title + name, root_path: path },
      })
      expect(response.status()).toBe(200)
      return { id: (await response.json()).id, path }
    }
    const a = await addVault("vault-a")
    const b = await addVault("vault-b")
    if (mounted) {
      const saved = await request.put(base + "/obsidian/binding", {
        headers, data: { vault_id: a.id, mount_enabled: true, scan_now: true },
      })
      expect(saved.status()).toBe(200)
    }
    const before = await binding()
    if (mounted) expect(before).toMatchObject({ vault_id: a.id, mounted_count: 1 })
    else expect(before).toBeNull()
    await page.goto("/")
    await selectCourse(page, title)
    const open = page.getByTestId("studio-obsidian-sync-btn")
    await open.click()
    const dialog = page.getByTestId("obsidian-sync-dialog")
    const select = dialog.getByTestId("obsidian-sync-vault-select")
    await select.selectOption(b.id)
    const target = dialog.getByTestId("obsidian-sync-subdir-input")
    await target.fill("preview-only")
    await dialog.getByTestId("obsidian-auto-sync-checkbox").check()
    await dialog.getByTestId("obsidian-copy-originals-checkbox").check()
    const preview = dialog.getByTestId("obsidian-sync-preview-box")
    await dialog.getByTestId("obsidian-sync-preview-btn").click()
    await expect(preview).toContainText("preview-only/_课程总览.md")
    if (mounted) {
      await expect(dialog.getByText(/确认同步会将课程改绑/)).toBeVisible()
      await page.screenshot({ path: testInfo.outputPath("obs-preview.png"), animations: "disabled" })
    }
    await page.keyboard.press("Escape")
    await expect(dialog).toHaveCount(0)
    expect(await binding()).toEqual(before)
    for (const vault of [a, b]) {
      expect((await readdir(vault.path)).sort()).toEqual([".obsidian", "fixture.md"])
      expect(await readFile(join(vault.path, "fixture.md"), "utf8")).toBe("# " + vault.path.split(/[\\/]/).pop())
    }
    await open.click()
    if (mounted) await expect(select).toHaveValue(a.id)
    const actual = mounted ? a : b
    await select.selectOption(actual.id)
    await target.fill("confirmed")
    await dialog.getByTestId("obsidian-sync-preview-btn").click()
    await expect(preview).toContainText("confirmed/_课程总览.md")
    await target.fill("confirmed-final")
    await expect(preview).toHaveCount(0)
    await dialog.getByTestId("obsidian-sync-run-btn").click()
    await expect(dialog.getByTestId("obsidian-sync-success")).toContainText("confirmed-final")
    const after = await binding()
    expect(after).toMatchObject({ vault_id: actual.id, sync_target_subdir: "confirmed-final",
      auto_sync: false, copy_originals: false, mounted_count: mounted ? 1 : 0 })
    expect(after.mounted_notes).toEqual(before?.mounted_notes ?? [])
    expect(await readFile(join(actual.path, "confirmed-final", "_课程总览.md"), "utf8")).toContain(title)
    expect(await readdir(actual.path)).not.toContain("confirmed")

    // A second window updates the binding after the first one opened its dialog.
    await target.fill("old-dialog")
    const updated = await request.put(base + "/obsidian/binding", {
      headers,
      data: { vault_id: actual.id, mount_enabled: mounted, sync_target_subdir: "new-window" },
    })
    expect(updated.status()).toBe(200)
    await dialog.getByTestId("obsidian-sync-run-btn").click()
    await expect(dialog.getByText(/课程绑定已变更/)).toBeVisible()
    expect((await binding()).sync_target_subdir).toBe("new-window")
    expect(await readdir(actual.path)).not.toContain("old-dialog")
  })
}

for (const entry of ["挂载", "同步"] as const) {
  test(`Obsidian ${entry}切库不沿用旧库授权，两窗口及时移除旧镜像`, async ({
    baseURL, page, request,
  }, testInfo) => {
    const origin = new URL(baseURL!).origin
    const headers = { Origin: origin, "X-ExamNotebook-Action": "workspace" }
    const title = entry + "切换笔记库"
    const created = await request.post("/api/v1/notebooks", { headers, data: { title } })
    expect(created.status()).toBe(201)
    const base = `/api/v1/notebooks/${(await created.json()).id}`
    async function createVault(name: string) {
      const path = testInfo.outputPath(name)
      await mkdir(join(path, ".obsidian"), { recursive: true })
      await writeFile(join(path, name + ".md"), "# " + name, "utf8")
      const res = await request.post("/api/v1/obsidian/vaults", {
        headers, data: { name: title + name, root_path: path },
      })
      expect(res.status()).toBe(200)
      return { id: (await res.json()).id, path }
    }
    const a = await createVault("old-vault")
    const b = await createVault("new-vault")
    const seed = {
      vault_id: a.id, mount_enabled: true, scan_now: true, sync_target_subdir: "old-custom",
      auto_sync: true, copy_originals: true, sync_modules: { conversations: true },
    }
    const saved = await request.put(base + "/obsidian/binding", { headers, data: seed })
    expect(saved.status()).toBe(200)
    const other = await page.context().newPage()
    const heading = (view: Page) => view.getByRole("heading", { name: "old-vault", exact: true })
    const tile = (view: Page) => view.getByRole("button", { name: /Markdown文件.*old-vault\.md/ })
    for (const view of [page, other]) {
      await view.route("**/*", (route) => new URL(route.request().url()).origin === origin
        ? route.continue() : route.abort())
      await view.goto("/")
      await selectCourse(view, title)
      await tile(view).click()
      await expect(heading(view)).toBeVisible()
    }
    let failedLists = 0
    await other.route("**" + base + "/sources", async route => {
      if (route.request().method() !== "GET") return route.fallback()
      failedLists++
      await route.fulfill({ status: 503, json: { detail: "模拟列表请求失败" } })
    })
    const openMount = page.getByTestId("sources-obsidian-mount-btn")
    const mount = page.getByTestId("obsidian-mount-dialog")
    if (entry === "挂载") {
      await openMount.click()
      await page.getByTestId("obsidian-mount-vault-select").selectOption(b.id)
      await expect(mount.getByText(/切换笔记库会移除/)).toBeVisible()
      await page.screenshot({ path: testInfo.outputPath("obs-mount.png"), animations: "disabled" })
      await page.getByTestId("obsidian-mount-save-btn").click()
      await expect(mount.getByText(/挂载完成/)).toBeVisible()
    } else {
      await page.getByTestId("studio-obsidian-sync-btn").click()
      await page.getByTestId("obsidian-sync-vault-select").selectOption(b.id)
      await expect.soft(page.getByTestId("obsidian-auto-sync-checkbox")).not.toBeChecked()
      await expect.soft(page.getByTestId("obsidian-copy-originals-checkbox")).not.toBeChecked()
      await page.getByTestId("obsidian-sync-run-btn").click()
      await expect(page.getByTestId("obsidian-sync-success")).toBeVisible()
    }
    await page.keyboard.press("Escape")
    const current = (await (await request.get(base + "/obsidian/binding")).json()).binding
    expect.soft(current).toMatchObject({
      vault_id: b.id, sync_target_subdir: "", auto_sync: false, copy_originals: false,
      mount_enabled: entry === "挂载", mounted_count: entry === "挂载" ? 1 : 0,
      sync_modules: { conversations: false },
    })
    expect(await readFile(join(a.path, "old-vault.md"), "utf8")).toBe("# old-vault")
    expect(await readFile(join(b.path, "new-vault.md"), "utf8")).toBe("# new-vault")
    for (const view of [page, other]) {
      await expect.soft(tile(view)).toHaveCount(0, { timeout: 2000 })
      await expect.soft(heading(view)).toHaveCount(0, { timeout: 2000 })
    }
    await expect.poll(() => failedLists).toBeGreaterThan(0)
    if (entry === "挂载") {
      await openMount.click()
      await expect(page.getByTestId("obsidian-mount-vault-select")).toHaveValue(b.id)
      const changed = await request.put(base + "/obsidian/binding", {
        headers, data: { vault_id: b.id, mount_enabled: true, sync_target_subdir: "other-window" },
      })
      expect(changed.status()).toBe(200)
      await page.getByTestId("obsidian-mount-save-btn").click()
      await expect(mount.getByText(/课程绑定已变更/)).toBeVisible()
      expect((await (await request.get(base + "/obsidian/binding")).json()).binding.sync_target_subdir).toBe("other-window")
    }
    if (entry === "同步") {
      await page.getByRole("button", { name: "课程检查", exact: true }).click()
      const check = page.getByRole("article", { name: "课程检查" })
      await expect(check).toContainText("还没有课程来源")
      await openMount.click()
      await page.getByTestId("obsidian-mount-enabled-checkbox").check()
      await page.getByTestId("obsidian-mount-save-btn").click()
      await expect(mount.getByText(/挂载完成/)).toBeVisible()
      await page.keyboard.press("Escape")
      await expect(check).toContainText("1 项来源可引用")
    }
    await other.close()
  })
}

test("停用 Obsidian 库后移除已打开的资料，再启用时恢复同一版本", async ({
  baseURL,
  page,
  request,
}, testInfo) => {
  if (!baseURL) throw new Error("Playwright workspace server URL is required")
  const origin = new URL(baseURL).origin
  const headers = { Origin: origin, "X-ExamNotebook-Action": "workspace" }
  await page.route("**/*", (route) => new URL(route.request().url()).origin === origin
    ? route.continue()
    : route.abort())

  const vaultPath = testInfo.outputPath("synthetic-vault")
  await mkdir(join(vaultPath, ".obsidian"), { recursive: true })
  const fixture = join(vaultPath, "isolated-mirror.md")
  const original = "# 隔离挂载资料"
  await writeFile(fixture, original, "utf8")

  const notebookTitle = "Obsidian 库停用回归"
  const notebookResponse = await request.post("/api/v1/notebooks", {
    headers,
    data: { title: notebookTitle },
  })
  expect(notebookResponse.status()).toBe(201)
  const { id: notebookId } = await notebookResponse.json()
  const base = `/api/v1/notebooks/${notebookId}`
  const vaultResponse = await request.post("/api/v1/obsidian/vaults", {
    headers,
    data: { name: "合成笔记库", root_path: vaultPath },
  })
  expect(vaultResponse.status()).toBe(200)
  const { id: vaultId } = await vaultResponse.json()
  const binding = await request.put(`${base}/obsidian/binding`, {
    headers,
    data: { vault_id: vaultId, mount_mode: "folder", mount_value: "", mount_enabled: true, scan_now: true },
  })
  expect(binding.status()).toBe(200)

  async function readSources() {
    const response = await request.get(`${base}/sources`)
    expect(response.status()).toBe(200)
    return response.json()
  }
  const [source] = await readSources()
  expect(source).toMatchObject({ obsidian_link: { vault_id: vaultId } })

  await page.goto("/")
  await selectCourse(page, notebookTitle)
  const tile = page.getByRole("button", { name: /Markdown文件.*isolated-mirror\.md/ })
  const heading = page.getByRole("heading", { name: "隔离挂载资料", exact: true })
  await tile.click()
  await expect(heading).toBeVisible()

  const other = await page.context().newPage()
  await other.route("**/*", (route) => new URL(route.request().url()).origin === origin
    ? route.continue()
    : route.abort())
  await other.goto("/")
  await selectCourse(other, notebookTitle)
  const otherTile = other.getByRole("button", { name: /Markdown文件.*isolated-mirror\.md/ })
  const otherHeading = other.getByRole("heading", { name: "隔离挂载资料", exact: true })
  await otherTile.click()
  await expect(otherHeading).toBeVisible()
  await expect(other.locator('[data-index-status="indexing"]')).toHaveCount(0)

  async function openVaultSettings() {
    await page.getByRole("button", { name: "设置", exact: true }).click()
    await page.getByRole("tab", { name: "Obsidian", exact: true }).click()
    return page.getByTestId(`obsidian-vault-row-${vaultId}`)
  }
  let failedRefreshes = 0
  await other.route(`**${base}/sources`, async (route) => {
    if (route.request().method() !== "GET") return route.fallback()
    failedRefreshes++
    await route.fulfill({ status: 503, json: { detail: "合成列表读取失败" } })
  })
  const vaultRow = await openVaultSettings()
  await vaultRow.getByRole("button", { name: "停用", exact: true }).click()
  await expect(vaultRow.getByText("已停用", { exact: true })).toBeVisible()
  expect(await readSources()).toEqual([])
  expect((await request.get(`${base}/sources/${source.id}/file`)).status()).toBe(404)
  await page.getByRole("button", { name: "关闭设置", exact: true }).click()
  await expect(tile).toHaveCount(0)
  await expect(heading).toHaveCount(0)

  await expect.soft(otherTile).toHaveCount(0, { timeout: 3500 })
  await expect.soft(otherHeading).toHaveCount(0, { timeout: 3500 })

  await expect.poll(() => failedRefreshes).toBeGreaterThan(0)
  await other.unroute(`**${base}/sources`)
  const restoredRow = await openVaultSettings()
  await restoredRow.getByRole("button", { name: "启用", exact: true }).click()
  await expect(restoredRow.getByRole("button", { name: "停用", exact: true })).toBeVisible()
  await page.getByRole("button", { name: "关闭设置", exact: true }).click()
  expect(await readSources()).toMatchObject([{ id: source.id, version: source.version }])
  await tile.click()
  await expect(heading).toBeVisible()
  expect(await readFile(fixture, "utf8")).toBe(original)
  await otherTile.click()
  await expect(otherHeading).toBeVisible()

  const activeRow = await openVaultSettings()
  page.once("dialog", (dialog) => dialog.accept())
  await activeRow.getByRole("button", { name: "解绑笔记库" }).click()
  await expect(activeRow).toHaveCount(0)
  expect(await readSources()).toEqual([])
  await page.getByRole("button", { name: "关闭设置", exact: true }).click()
  await expect(tile).toHaveCount(0)
  await expect(heading).toHaveCount(0)
  await expect(otherTile).toHaveCount(0)
  await expect(otherHeading).toHaveCount(0)
  expect(await readFile(fixture, "utf8")).toBe(original)
  await other.close()
})

const historyExcerpt = "旧版合成讲义只用于复核冻结引用"
const testWithHistoricalCitation = testWithMockChat("合成历史引用模型", [], (_attempt, body) => {
  const id = citationForEvidence(body, historyExcerpt)
  return { chunks: [id ? `${historyExcerpt}。[${id}]` : "当前没有旧版摘录。"] }
})

testWithHistoricalCitation("修改 Markdown 后，旧回答引用仍显示原来的摘录", async ({
  page,
  request,
  baseURL,
  upstream,
}) => {
  if (!baseURL) throw new Error("Playwright workspace server URL is required")
  const origin = new URL(baseURL).origin
  const headers = { Origin: origin, "X-ExamNotebook-Action": "workspace" }
  await page.route("**/*", (route) => {
    const url = new URL(route.request().url())
    return url.origin === origin || url.protocol === "data:" || url.protocol === "blob:"
      ? route.continue()
      : route.abort()
  })
  const notebookTitle = "修改资料历史引用复验"
  const conversationTitle = "保留回答当时的资料"
  const notebook = await request.post("/api/v1/notebooks", { headers, data: { title: notebookTitle } })
  expect(notebook.status()).toBe(201)
  const base = `/api/v1/notebooks/${(await notebook.json()).id}`
  const conversation = await request.post(`${base}/conversations`, {
    headers,
    data: { title: conversationTitle },
  })
  expect(conversation.status()).toBe(201)
  const conversationId = (await conversation.json()).id
  const uploaded = await request.post(`${base}/sources`, {
    headers,
    multipart: { file: {
      name: "版本引用复核.md",
      mimeType: "text/markdown",
      buffer: Buffer.from(`# 复核讲义\n\n${historyExcerpt}。\n`),
    } },
  })
  expect(uploaded.status()).toBe(201)
  const source = await uploaded.json()

  await page.goto("/")
  await selectCourse(page, notebookTitle)
  const sourceRow = page.getByRole("list", { name: "来源文件列表" })
    .getByRole("button", { name: /版本引用复核\.md/ })
  await expect(sourceRow).toContainText("可检索", { timeout: 10000 })
  await page.getByRole("tab", { name: /^对话/ }).click()
  await page.locator(`[data-conversation-row-id="${conversationId}"]`).click()
  const thread = page.locator(`[data-conversation-id="${conversationId}"]`)
  const picker = thread.getByRole("region", { name: "课程资料与回答依据" })
  await thread.getByTestId("composer-sources-trigger").click()
  await picker.getByRole("radio", { name: "仅限资料" }).click()
  await picker.getByLabel(/版本引用复核\.md/).check()
  await picker.getByRole("button", { name: "关闭资料选择菜单" }).click()
  await thread.getByLabel("输入课程问题").fill("复核讲义里的旧版摘录写了什么？")
  await thread.getByRole("button", { name: "发送", exact: true }).click()
  await expect.poll(() => upstream.requests.length).toBe(1)
  expect(citationForEvidence(upstream.requests[0].body, historyExcerpt)).toMatch(/^S\d+$/)
  const historyCitation = () => citationButton(thread, /定位引用 S\d：版本引用复核\.md/)
  await (await historyCitation()).click()
  const reader = page.getByRole("region", { name: "阅读：版本引用复核.md" })
  await expect(reader.getByText(historyExcerpt + "。", { exact: true })).toBeVisible()

  const updatedText = "新版合成讲义的同一段已经替换"
  await page.getByTestId("source-edit-toggle-btn").click()
  const editor = page.getByTestId("source-markdown-editor").locator(".cm-content")
  await editor.fill(`# 复核讲义\n\n${updatedText}。\n`)
  const savedResponse = page.waitForResponse((response) =>
    response.url().endsWith(`/sources/${source.id}/content`) && response.request().method() === "PUT")
  await page.getByTestId("source-edit-save-btn").click()
  const saved = await savedResponse
  expect(saved.status()).toBe(200)
  expect(await saved.json()).toMatchObject({ id: source.id, version: source.version + 1 })

  await page.getByRole("tab", { name: conversationTitle, exact: true }).click()
  await (await historyCitation()).click()
  const historical = page.getByTestId("reader-citation-unavailable")
  await expect(historical).toContainText(historyExcerpt)
  await expect(historical).not.toContainText(updatedText)
  const readBack = await request.get(`${base}/sources/${source.id}/file`)
  expect(readBack.status()).toBe(200)
  expect(await readBack.text()).toContain(updatedText)
  const messages = await request.get(`${base}/conversations/${conversationId}/messages`)
  expect(messages.status()).toBe(200)
  expect(await messages.json()).toEqual(expect.arrayContaining([
    expect.objectContaining({
      role: "assistant",
      content_json: expect.objectContaining({
        citations: [expect.objectContaining({
          source_id: source.id,
          source_version: source.version,
          excerpt: expect.stringContaining(historyExcerpt),
        })],
      }),
    }),
  ]))
})
