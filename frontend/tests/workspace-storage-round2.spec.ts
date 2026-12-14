import { expect, test } from "@playwright/test"
import {
  existsSync,
  mkdirSync,
  mkdtempSync,
  readFileSync,
  writeFileSync,
} from "node:fs"
import { join } from "node:path"

test.describe("存储设置：目录选择器、预检确认与非空父目录迁移", () => {
  let tempSandbox = ""

  test.beforeAll(({}, testInfo) => {
    // The active root may have moved here while other specs still use the server.
    tempSandbox = mkdtempSync(join(testInfo.config.metadata.storageSandbox, "storage-r2-"))
  })

  test("目录选择器取消与不可用提示保留原路径并允许手填，预览保护防止误迁移", async ({
    page,
    request,
  }) => {
    const storageRes = await request.get("/api/v1/settings/storage")
    expect(storageRes.ok()).toBeTruthy()
    const initialPath = (await storageRes.json()).path as string

    // Prepare an occupied parent whose ExamNotebook child already contains a file.
    const occupiedParent = join(tempSandbox, "occupied-parent")
    const occupiedChild = join(occupiedParent, "ExamNotebook")
    mkdirSync(occupiedChild, { recursive: true })
    const keepFile = join(occupiedChild, "keep.txt")
    writeFileSync(keepFile, "must not be overwritten", "utf-8")

    const directCandidate = join(tempSandbox, "direct-candidate")

    let pickerMode: "cancel" | "unavailable" | "occupied" = "cancel"
    await page.route("**/api/v1/settings/storage/pick-directory", async (route) => {
      if (pickerMode === "cancel") {
        await route.fulfill({
          status: 200,
          contentType: "application/json",
          body: JSON.stringify({ path: null }),
        })
        return
      }
      if (pickerMode === "unavailable") {
        await route.fulfill({
          status: 503,
          contentType: "application/json",
          body: JSON.stringify({
            detail: {
              code: "directory_picker_unavailable",
              message: "当前环境无法打开本机文件夹选择器，请手动输入目标路径。",
            },
          }),
        })
        return
      }
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ path: occupiedParent }),
      })
    })

    await page.goto("/")
    await page.getByRole("button", { name: "设置", exact: true }).click()
    await page.getByRole("tab", { name: "存储", exact: true }).click()
    await expect(page.getByTestId("storage-current-path")).toHaveText(initialPath)

    const targetInput = page.getByLabel("目标数据目录")
    const pickButton = page.getByRole("button", { name: "选择文件夹", exact: true })
    const migrateButton = page.getByRole("button", { name: "迁移数据目录", exact: true })

    // 1) Picker cancel does not alter input or current path.
    await targetInput.fill(directCandidate)
    pickerMode = "cancel"
    await pickButton.click()
    await expect(targetInput).toHaveValue(directCandidate)
    await expect(page.getByTestId("storage-current-path")).toHaveText(initialPath)

    // 2) Picker unavailable surfaces clear message while keeping manual edit usable.
    pickerMode = "unavailable"
    await pickButton.click()
    await expect(
      page.getByText("当前环境无法打开本机文件夹选择器，请手动输入目标路径。"),
    ).toBeVisible()
    await expect(targetInput).toBeEnabled()

    // 3) Picking parent with occupied ExamNotebook subdir is rejected by real backend preview.
    pickerMode = "occupied"
    await pickButton.click()
    await expect(targetInput).toHaveValue(occupiedParent)
    await migrateButton.click()
    await expect(page.getByRole("alert")).toContainText("ExamNotebook")
    await expect(page.getByRole("region", { name: "确认迁移影响" })).toBeHidden()
    expect(readFileSync(keepFile, "utf-8")).toBe("must not be overwritten")

    // 4) Preview pending cancel ignores late response; path edit invalidates confirmed preview.
    let releaseDelayedPreview: (() => void) | null = null
    let interceptOnce = true
    await page.route("**/api/v1/settings/storage/preview", async (route) => {
      if (!interceptOnce) {
        await route.continue()
        return
      }
      interceptOnce = false
      await new Promise<void>((resolve) => {
        releaseDelayedPreview = resolve
      })
      await route.continue()
    })

    await targetInput.fill(directCandidate)
    await migrateButton.click()
    await expect(
      page.getByRole("button", { name: "正在检查目录…", exact: true }),
    ).toBeVisible()
    await page.getByRole("button", { name: "取消", exact: true }).click()
    releaseDelayedPreview?.()
    await expect(page.getByRole("region", { name: "确认迁移影响" })).toBeHidden()

    // Valid preview opens confirmation; editing input immediately invalidates it.
    await migrateButton.click()
    const confirmRegion = page.getByRole("region", { name: "确认迁移影响" })
    await expect(confirmRegion).toBeVisible()
    await expect(page.getByTestId("storage-preview-target")).toHaveText(directCandidate)
    expect(existsSync(directCandidate)).toBe(false)

    await targetInput.fill(join(tempSandbox, "edited-after-preview"))
    await expect(confirmRegion).toBeHidden()
    await expect(page.getByTestId("storage-current-path")).toHaveText(initialPath)
  })

  test("真实后端与 SQLite 完成非空父目录迁移并保留同级文件与原件", async ({
    page,
    request,
  }, testInfo) => {
    const baseOrigin = testInfo.project.use.baseURL!
    const headers = {
      Origin: baseOrigin,
      "X-ExamNotebook-Action": "workspace",
    }

    // Create a synthetic course and upload a real Markdown source before migration.
    const createNotebook = await request.post("/api/v1/notebooks", {
      headers,
      data: { title: "存储迁移专项课程" },
    })
    expect(createNotebook.status()).toBe(201)
    const notebook = await createNotebook.json()

    const sourceBody = Buffer.from("# 迁移核对原件\n\n非空父目录迁移校验内容。\n", "utf-8")
    const upload = await request.post(`/api/v1/notebooks/${notebook.id}/sources`, {
      headers,
      multipart: {
        file: {
          name: "migrate-check.md",
          mimeType: "text/markdown",
          buffer: sourceBody,
        },
      },
    })
    expect(upload.status()).toBe(201)
    const source = await upload.json()

    const beforeStorage = await request.get("/api/v1/settings/storage")
    expect(beforeStorage.ok()).toBeTruthy()
    const oldRoot = (await beforeStorage.json()).path as string

    // Prepare a real non-empty parent directory with sibling content.
    const parentDir = join(tempSandbox, "non-empty-migration-parent")
    mkdirSync(parentDir, { recursive: true })
    const siblingFile = join(parentDir, "sibling-note.txt")
    writeFileSync(siblingFile, "preserve sibling file verbatim\n", "utf-8")
    const expectedFinalRoot = join(parentDir, "ExamNotebook")

    // Mock ONLY the native directory picker to return the real OS Temp parent directory.
    await page.route("**/api/v1/settings/storage/pick-directory", async (route) => {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ path: parentDir }),
      })
    })

    await page.goto("/")
    await page.getByRole("button", { name: "切换课程" }).click()
    await page.getByRole("button", { name: /存储迁移专项课程/ }).click()
    await page
      .locator("#sn-sources-pane")
      .locator("button.sn-sources-row")
      .filter({ hasText: "migrate-check.md" })
      .dblclick()
    const pinnedSource = page
      .locator('.sn-browser-tab[data-pinned="true"]')
      .getByRole("tab", { name: "migrate-check.md", exact: true })
    await expect(pinnedSource).toBeVisible()
    await page.getByRole("button", { name: "设置", exact: true }).click()
    await page.getByRole("tab", { name: "存储", exact: true }).click()
    await expect(page.getByTestId("storage-current-path")).toHaveText(oldRoot)

    await page.getByRole("button", { name: "选择文件夹", exact: true }).click()
    await expect(page.getByLabel("目标数据目录")).toHaveValue(parentDir)

    await page.getByRole("button", { name: "迁移数据目录", exact: true }).click()
    const confirmRegion = page.getByRole("region", { name: "确认迁移影响" })
    await expect(confirmRegion).toBeVisible()
    await expect(page.getByTestId("storage-preview-current")).toHaveText(oldRoot)
    await expect(page.getByTestId("storage-preview-target")).toHaveText(expectedFinalRoot)
    await expect(page.getByTestId("storage-subdir-note")).toContainText("ExamNotebook")

    // Preview must have zero side effects before explicit confirmation.
    expect(existsSync(expectedFinalRoot)).toBe(false)

    await page.getByRole("button", { name: "确认并开始迁移", exact: true }).click()
    await expect(page.getByTestId("storage-current-path")).toHaveText(expectedFinalRoot)
    await expect(page.getByText("数据目录已完成迁移并切换，旧目录文件已保留。")).toBeVisible()

    // Verify sibling file in parent directory is preserved and new workspace exists.
    expect(readFileSync(siblingFile, "utf-8")).toBe("preserve sibling file verbatim\n")
    expect(existsSync(join(expectedFinalRoot, "workspace.sqlite3"))).toBe(true)
    expect(existsSync(join(oldRoot, "workspace.sqlite3"))).toBe(true)

    // Reload browser and verify migrated storage path & original source bytes remain intact.
    await page.reload()
    await expect(pinnedSource).toBeVisible()
    await page.getByRole("button", { name: "设置", exact: true }).click()
    await page.getByRole("tab", { name: "存储", exact: true }).click()
    await expect(page.getByTestId("storage-current-path")).toHaveText(expectedFinalRoot)

    const downloaded = await request.get(
      `/api/v1/notebooks/${notebook.id}/sources/${source.id}/file?download=1`,
    )
    expect(downloaded.status()).toBe(200)
    expect(await downloaded.body()).toEqual(sourceBody)
  })

  test("双窗口迁移竞态：旧确认携带 expected_current_path 被 409 拒绝且不创建过期目标", async ({
    page,
    request,
  }, testInfo) => {
    const baseOrigin = testInfo.project.use.baseURL!
    const headers = {
      Origin: baseOrigin,
      "X-ExamNotebook-Action": "workspace",
    }

    const beforeStorage = await request.get("/api/v1/settings/storage")
    expect(beforeStorage.ok()).toBeTruthy()
    const initialRoot = (await beforeStorage.json()).path as string

    const intermediateRoot = join(tempSandbox, "two-window-intermediate")
    const staleFinalRoot = join(tempSandbox, "two-window-stale-final")

    await page.goto("/")
    await page.getByRole("button", { name: "设置", exact: true }).click()
    await page.getByRole("tab", { name: "存储", exact: true }).click()
    await expect(page.getByTestId("storage-current-path")).toHaveText(initialRoot)

    await page.getByLabel("目标数据目录").fill(staleFinalRoot)
    await page.getByRole("button", { name: "迁移数据目录", exact: true }).click()
    const confirmRegion = page.getByRole("region", { name: "确认迁移影响" })
    await expect(confirmRegion).toBeVisible()
    await expect(page.getByTestId("storage-preview-current")).toHaveText(initialRoot)

    // Another tab/window migrates the workspace to intermediateRoot first.
    const otherWindow = await request.put("/api/v1/settings/storage", {
      headers,
      data: { path: intermediateRoot },
    })
    expect(otherWindow.status()).toBe(200)

    // Confirming the stale preview must be rejected with 409 and never create staleFinalRoot.
    await page.getByRole("button", { name: "确认并开始迁移", exact: true }).click()
    await expect(page.getByRole("alert")).toContainText("当前工作区目录已发生变化")
    await expect(confirmRegion).toBeHidden()
    await expect(page.getByTestId("storage-current-path")).toHaveText(intermediateRoot)
    expect(existsSync(staleFinalRoot)).toBe(false)
  })

  test("从旧目录复制、草稿保护、重启提示和撤销", async ({ page, request, baseURL }, info) => {
    const api = "/api/v1/settings/storage"
    const headers = { Origin: baseURL!, "X-ExamNotebook-Action": "workspace" }
    const old = (await (await request.get(api)).json()).path
    const active = join(tempSandbox, "current")
    const target = join(tempSandbox, "independent")
    expect((await request.put(api, { headers, data: { path: active } })).status()).toBe(200)
    await page.goto("/")
    const button = (name: string) => page.getByRole("button", { name, exact: true })
    await button("设置").click()
    await page.getByRole("tab", { name: "存储", exact: true }).click()
    await button("打开已有工作区").click()
    await button("填入上次目录").click()
    await expect(page.getByLabel("已有工作区目录")).toHaveValue(old)
    await button("检查工作区").click()
    const region = page.getByRole("region", { name: "确认工作区切换" })
    await expect(region).toContainText("写入该目录")
    await region.getByText("取消").click()
    await button("复制为独立副本").click()
    await page.route("**/storage/pick-directory", route => route.fulfill({ json: { path: null } }))
    await button("选择来源").click()
    await expect(page.getByLabel("已有工作区目录")).toHaveValue(old)
    await page.getByLabel("副本保存位置").fill(target)
    await button("检查工作区").click()
    await expect(region).toContainText(target)
    for (const [width, height] of [[1440,900],[390,844]]) {
      await page.setViewportSize({ width, height })
      await region.scrollIntoViewIfNeeded()
      await expect(button("确认复制，重启后启用")).toBeInViewport()
      expect(await region.evaluate(el => el.scrollWidth <= el.clientWidth)).toBe(true)
      await page.screenshot({path:info.outputPath("copy-" + width + ".png")})
    }
    await page.setViewportSize({ width:1440, height:900 })
    await page.getByLabel("副本保存位置").fill(target + "2")
    await expect(region).toBeHidden()
    await page.getByLabel("副本保存位置").fill(target)
    await button("检查工作区").click()
    await page.evaluate(() => sessionStorage.setItem("sn.draft:course:test", "合成草稿"))
    await button("确认复制，重启后启用").click()
    await expect(page.getByRole("alert")).toContainText("草稿")
    expect(existsSync(target)).toBe(false)
    expect(await page.evaluate(() => sessionStorage.getItem("sn.draft:course:test"))).toBe("合成草稿")
    await page.evaluate(() => sessionStorage.removeItem("sn.draft:course:test"))
    await button("确认复制，重启后启用").click()
    await expect(page.getByText("已安排切换 · 重启后启用")).toBeVisible()
    await expect(page.getByTestId("storage-current-path")).toHaveText(active)
    await page.reload()
    await button("设置").click()
    await page.getByRole("tab", { name: "存储", exact: true }).click()
    await button("撤销切换并保留文件").click()
    await expect(page.getByText(/已撤销切换/)).toBeVisible()
    expect(existsSync(join(target, "workspace.sqlite3"))).toBe(true)
    expect((await (await request.get(api)).json()).pending_path).toBeFalsy()
  })
})
